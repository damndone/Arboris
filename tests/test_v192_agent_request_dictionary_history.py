"""Local dictionary prompts must stay local on ordinary and compaction requests."""
import asyncio
import json

import httpx
import pytest

from tests.test_v192_agent_prefetch import REMOTE, chain, panel_seed
from workbench.agent.compaction import CutPlan, write_summary
from workbench.agent.context import ContextBuilder
from workbench.artifacts import register_artifact, write_json
from workbench.egress import EgressPolicy, egress_project, save_policy
from workbench.llm import client


@pytest.mark.parametrize("restriction", ["column", "provider"])
def test_local_dictionary_prompt_stays_in_project_history(panel_seed, monkeypatch, restriction):
    provider, run = panel_seed
    private = "quarter"
    diagnostic = run / "diagnostic_summary.json"
    write_json(diagnostic, {"schema_version": "diagnostic_summary.v1", "run_id": run.name,
                            "labels": {"variable_labels": {}, "value_labels": {}}})
    register_artifact(run, "diagnostic_summary", diagnostic, "metadata", "diagnostics", [])
    _, core, _ = chain(panel_seed, monkeypatch)
    requests = []

    def respond(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, text='data: {"choices":[{"delta":{"content":"Recorded."},"finish_reason":"stop"}]}\n\n')

    monkeypatch.setattr(client, "_async_client_factory", lambda config: httpx.AsyncClient(
        transport=httpx.MockTransport(respond)))
    with egress_project(provider.project_root):
        answer = asyncio.run(core.prompt("如果剂量降低 2 毫克，缓解的概率会提高多少？"))
        assert not requests and private in answer
        policy = (EgressPolicy(columns={private: "restricted"}) if restriction == "column" else
                  EgressPolicy(providers={REMOTE.provider_id: frozenset({"workbench_state"})}))
        save_policy(provider.project_root, policy)
        reply = "Please explain sampling uncertainty."
        asyncio.run(core.prompt(reply))
        [body] = requests
        assistant, = [m for m in body["messages"] if m.get("role") == "assistant"]
        assert assistant == {"role": "assistant", "content": "Workbench asked the user to clarify the data definitions locally."}
        assert any(m["role"] == "user" and m["content"] == reply for m in body["messages"])
        entries = core.repository.get_branch(core.session_id)
        original, = [e for e in entries if "early_probability_question" in e.payload]
        assert original.payload["content"] == answer and private in original.payload["early_probability_question"]["columns"]
        snapshot = ContextBuilder(core.repository).build(core.session_id)
        assert snapshot.messages[snapshot.source_entry_ids.index(original.entry_id)] == assistant
        assert {"role": "assistant", "content": "Recorded."} in [
            {k: m[k] for k in ("role", "content")} for m in snapshot.messages
        ]
        plan = CutPlan((original,), None, None, True)
        asyncio.run(write_summary(core.adapter, plan))
        summary_request = json.dumps(requests[1], ensure_ascii=False)
        assert assistant["content"] in summary_request and private not in summary_request
        assert "early_probability_question" not in json.dumps(requests)

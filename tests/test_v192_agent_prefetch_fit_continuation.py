"""A scoped fit remains actionable after ordinary Ask tool round trips."""
import asyncio
import json

import httpx
import pandas as pd
import pytest

from tests.test_agent_initial_plan_facts import panel_seed
from tests.test_v192_agent_prefetch import chain
from tests.test_v192_agent_prefetch_did_intent import QUESTION
from tests.test_v192_agent_prefetch_explicit_fit import fit_contract
from tests.test_v192_agent_prefetch_two_period_address import cross_section
from workbench.artifacts import register_artifact, write_json
from workbench.egress import egress_project
from workbench.llm import client


@pytest.mark.parametrize("boundary", ["method", "target", "focus", "head", "sha", "deny", "egress", "offered", "proposal"])
def test_scoped_fit_after_read_and_rejected_proposal(cross_section, monkeypatch, boundary):
    provider, run = cross_section
    path = run / "processed" / "cleaned_dataset.parquet"
    pd.DataFrame([(g, t, 2 * g + t + g * t + i) for g in (0, 1) for t in (0, 1)
                  for i in range(10)], columns=["site", "quarter", "outcome"]).to_parquet(path)
    index_path = run / "artifacts_index.json"
    index = json.loads(index_path.read_text())
    index["artifacts"] = [r for r in index["artifacts"] if r["artifact_id"] != "cleaned_dataset"]
    write_json(index_path, index)
    register_artifact(run, "cleaned_dataset", path, "processed_data", "cleaning", [])
    orch, core, _ = chain(cross_section, monkeypatch)
    captured = []
    read = ("show_dataset_rows", {"run_id": run.name, "node_id": "stage:cleaned", "limit": 1})
    other = ("update_plan", {"question": "Estimate OLS instead of a 2×2 DID.", "criteria": ["OLS fit"],
             "steps": [{"step_id": "fit", "title": "Fit OLS", "operation_ids": ["model.genesis"],
                        "expected_outputs": ["coefficients"]}],
             "completion": {"scope": "question", "source": {"artifact_id": "cleaned_dataset", "run_id": run.name},
                            "playbooks": []}})
    boundary_call = read
    if boundary == "method":
        boundary_call = other
    if boundary == "target":
        boundary_call = (read[0], {**read[1], "node_id": "model:ols_1"})
    actions = [read, ("run_operation", {"unknown_argument": True}), boundary_call,
               ("calculate", {"calculations": [{"expression": "1 + 1"}]})]

    def reply(request):
        captured.append(json.loads(request.content))
        i = len(captured) - 1
        if boundary == "focus" and i == 2:
            orch.repository.append("session", "custom_message", {"message_type": "agent_focus",
                "name": "workbench_agent_focus", "metadata": {"focus": {"kind": "node", "id": "model:ols_1"}}})
        if i == 2 and boundary == "head":
            monkeypatch.setattr(orch, "_resolve_chain_head", lambda *_: "other-run")
        if i == 2 and boundary == "sha":
            index_path = run / "artifacts_index.json"
            index = json.loads(index_path.read_text())
            for artifact in index["artifacts"]:
                if artifact["artifact_id"] == "cleaned_dataset":
                    artifact["sha256"] = "d" * 64
            index_path.write_text(json.dumps(index))
        if i == 2 and boundary == "deny":
            from workbench.agent.permissions import Rules, Rule, permission_class
            op = "data.feature_recipe"
            orch.permission_rules = Rules(deny=(Rule(permission_class(op), op),))
        if i == 2 and boundary == "egress":
            from workbench.egress import EgressPolicy, save_policy
            save_policy(provider.project_root, EgressPolicy(columns={"site": "restricted"}))
        if i == 2 and boundary == "offered":
            monkeypatch.setattr(core, "tools", [t for t in core.tools if t["tool_id"] != "inspect_operation_contract"])
        if i < len(actions):
            name, args = actions[i]
            if i == 2 and boundary == "proposal":
                name, args = "run_operation", {"fit_ref": fit_contract(captured[-1])["fit_ref"],
                    "playbook": {"id": "two_group_two_period", "outcome": "outcome", "group": "site",
                                 "period": "quarter", "control": 0, "treated": 1, "pre": 0, "post": 1}}
            delta = {"tool_calls": [{"index": 0, "id": f"call-{i}", "type": "function",
                     "function": {"name": name, "arguments": json.dumps(args)}}]}
            reason = "tool_calls"
        else:
            delta, reason = {"content": "Recorded."}, "stop"
        event = {"choices": [{"delta": delta, "finish_reason": reason}]}
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              text="data: " + json.dumps(event) + "\n\ndata: [DONE]\n\n")

    monkeypatch.setattr(client, "_async_client_factory", lambda config: httpx.AsyncClient(
        transport=httpx.MockTransport(reply), event_hooks={"request": [client._agent_request_hook]}))
    with egress_project(provider.project_root):
        asyncio.run(core.prompt(QUESTION, budget={"max_steps": 5, "timeout_s": 300}))
    views = list(map(fit_contract, captured))
    assert views[0] and views[:3] == [views[0]] * 3
    if boundary == "proposal":
        assert not any(views[3:])
        assert len(list(orch.proposal_store.proposals_dir.glob("*.jsonl"))) == 1
        assert orch.operation_store.list_records() == []
    else:
        assert views[3:] == [None, None]
    if boundary == "method":
        assert orch._current_plan("session").question == other[1]["question"]

def test_only_argument_validation_can_bridge_a_run_operation_receipt():
    from workbench.agent.request_projection import continues_two_period_fit

    call = {"role": "assistant", "tool_calls": [{"tool_id": "run_operation", "tool_call_id": "proposal",
                                                 "arguments": {}}]}
    for receipt in ({"ok": True, "output": {"requires_confirmation": True}},
                    {"ok": True, "output": {"status": "completed"}},
                    {"ok": False, "error": "permission_denied"}):
        result = {"role": "tool", "name": "run_operation", "tool_call_id": "proposal",
                  "content": json.dumps(receipt)}
        assert not continues_two_period_fit([call, result], [], {})


def test_invalid_intent_for_another_dataset_does_not_carry_the_previous_fit_reference():
    from workbench.agent.request_projection import continues_two_period_fit

    source = {"run_id": "r", "node_ref": "stage:current"}
    call = {"role": "assistant", "tool_calls": [{"tool_id": "run_operation", "tool_call_id": "c",
            "arguments": {"source": {**source, "node_ref": "stage:other"}, "intent": {}}}]}
    result = {"role": "tool", "name": "run_operation", "tool_call_id": "c",
              "content": json.dumps({"ok": False, "error": "invalid_tool_arguments"})}
    assert not continues_two_period_fit([call, result], [], source)

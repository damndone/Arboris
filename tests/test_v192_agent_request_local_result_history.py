"""A locally delivered answer stays in the journal across provider history projections."""
import asyncio

import pytest

from tests.test_agent_compaction import Scripted, exchange, session
from tests.test_v192_agent_prefetch import chain, panel_seed
from workbench.agent.compaction import CutPlan, model_history_message, write_summary
from workbench.agent.context import ContextBuilder
from workbench.agent.session import EntryRef


@pytest.mark.parametrize("inherited", [False, True])
def test_local_result_is_projected_before_normal_and_compaction_requests(tmp_path, inherited):
    repository = session(tmp_path)
    exchange(repository, "Check the result.", "The read finished.", tool="Permitted tool receipt.")
    payload = {"role": "assistant", "content": "Local output: private group 9537",
               "reasoning_content": "Private commentary", "completion_check": {
                   "approved_result_answer": "Private group 9537", "verified_artifacts": [{"id": "private-id"}]},
               "analysis_completion": {"statistics": [7362]}}
    original = repository.append("s", "message", payload)
    session_id = "s"
    if inherited:
        session_id = "fork"
        repository.create_session(session_id, role="chain", chain_id="fork", inherited_parent_ref=EntryRef("s", original.entry_id))
    snapshot = ContextBuilder(repository).build(session_id)
    message = snapshot.messages[snapshot.source_entry_ids.index(original.entry_id)]
    assert set(message) == {"role", "content"} and message["role"] == "assistant"
    assert "locally" in message["content"] and "permission" in message["content"]
    assert message["content"] == model_history_message({**payload, "content": "Different private text",
        "completion_check": {"approved_result_answer": "another answer"}})["content"]
    transcript = repository.get_branch(session_id)
    adapter = Scripted(["Checkpoint."])
    asyncio.run(write_summary(adapter, CutPlan(tuple(transcript), None, None, True)))
    request = str(adapter.requests[0].messages)
    assert message["content"] in request
    assert all(secret not in str(snapshot.messages) + request for secret in (
        "9537", "Private commentary", "private-id", "7362", "approved_result_answer"))
    assert "Permitted tool receipt." in request
    calls = [item for item in snapshot.messages if item.get("tool_calls")]
    results = [item for item in snapshot.messages if item["role"] == "tool"]
    assert calls[0]["tool_calls"][0]["tool_call_id"] == results[0]["tool_call_id"] == "t1"
    assert repository.get_entry(EntryRef("s", original.entry_id)).payload == payload


@pytest.mark.parametrize("check", [None, [], {}, {"approved_result_answer": ""}])
def test_unmarked_legacy_assistant_messages_preserve_history(check):
    payload = {"role": "assistant", "content": "Historical answer.", "completion_check": check}
    assert model_history_message(payload) == payload


def test_marked_tool_call_keeps_its_protocol_fields_only():
    call = {"tool_call_id": "read", "tool_id": "inspect", "arguments": {}}
    payload = {"role": "assistant", "content": "Local evidence", "tool_calls": [call],
               "completion_check": {"approved_result_answer": "Local evidence"}}
    output = model_history_message(payload)
    assert set(output) == {"role", "content", "tool_calls"} and output["tool_calls"] == [call]
    assert "Local evidence" not in str(output)


def test_model_transport_receives_only_the_local_delivery_notice(panel_seed, monkeypatch):
    import json

    import httpx

    from workbench.egress import egress_project
    from workbench.llm import client

    provider, run = panel_seed
    _, core, _ = chain((provider, run), monkeypatch)
    requests = []

    def respond(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200, text='data: {"choices":[{"delta":{"content":"Recorded."},"finish_reason":"stop"}]}\n\n')

    monkeypatch.setattr(client, "_async_client_factory", lambda config: httpx.AsyncClient(
        transport=httpx.MockTransport(respond)))
    core.repository.append(core.session_id, "message", {
        "role": "assistant", "content": "Local label: SALARY_SECRET",
        "completion_check": {"approved_result_answer": "SALARY_SECRET", "table": [{"id": "PRIVATE_SOURCE"}]}})
    with egress_project(provider.project_root):
        asyncio.run(core.prompt("Explain confidence intervals."))
    body, = requests
    sent, = [msg for msg in body["messages"] if msg["role"] == "assistant"]
    assert "current sharing permissions" in sent["content"]
    assert all(secret not in str(body) for secret in ("SALARY_SECRET", "PRIVATE_SOURCE", "approved_result_answer"))

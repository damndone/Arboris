"""Policy parity for confirmed, executed and reopened workflow evidence."""
import json

import pytest

from workbench.agent.operation_outcome import outcome_text
from workbench.egress import EgressPolicy, egress_project, guard_outgoing_messages, save_policy

STATE = EgressPolicy(providers={"remote": frozenset({"workbench_state"})})
TABLES = EgressPolicy(providers={"remote": frozenset({"workbench_state", "schema", "metadata", "aggregate"})})


def send(root, policy, *, steps=None, read=None, confirmation=False, text=None):
    save_policy(root, policy)
    if confirmation:
        facts = {"status": "completed", "operation_id": "operation.multi_step", "results": steps}
        messages = [{"role": "system", "name": "workbench_operation_result", "content": text or outcome_text(facts)}]
    else:
        tool = "inspect_operation_artifact" if read else "run_operation"
        output = read or {"executed": True, "operation": {"status": "completed"}, "results": steps}
        messages = [{"role": "assistant", "tool_calls": [{"tool_call_id": "call", "tool_id": tool}]},
                    {"role": "tool", "tool_call_id": "call", "content": json.dumps({"ok": True, "output": output})}]
    with egress_project(root):
        return guard_outgoing_messages(messages, base_url="https://model.invalid/v1")[-1]["content"]


@pytest.mark.parametrize("mode", ["confirmation", "execution", "read"])
def test_statistical_attachments_have_the_same_disclosure_rules(tmp_path, mode):
    def view(policy, **changes):
        item = {"operation_id": "test.t_tests", "source_columns": ["band", "weight"],
                "results": [{"statistic": 867.125, "group_sizes": [4, 3]}], **changes}
        if mode == "read":
            return send(tmp_path, policy, read={"artifact_evidence": {"available": True, "result": item},
                        "selection": {"field": "label", "matched": 47, "of": 52, "values": ["PrivateBand"]}})
        return send(tmp_path, policy, steps=[{"status": "completed", "artifacts": [{"result": item}]}],
                    confirmation=mode == "confirmation")

    visible = view(TABLES)
    assert "867.125" in visible
    if mode == "read":
        assert json.loads(visible)["output"]["selection"]["matched"] == 47
    hidden = view(EgressPolicy(columns={"band": "restricted"}))
    assert "867.125" not in hidden and "PrivateBand" not in hidden and '"matched"' not in hidden, (
        "Apply protected source checks to the entire result including any selection counts")
    assert "867.125" not in view(STATE)
    assert "867.125" not in view(TABLES, _truncated_keys={"source_columns": "kept 2 of 6"})
    for condition in ({"group_sizes": [4, 1]}, {"group_sizes": [4, 3], "group_sizes_incomplete": True},
                      {"group_sizes": [4], "_truncated_keys": {"group_sizes": "kept 1 of 2"}},
                      {"_omitted_keys": ["group_sizes"]}):
        assert "867.125" not in view(TABLES, results=[{"statistic": 867.125, **condition}]), (
            "Do not infer safe cell sizes from an incomplete list")
    assert "867.125" in view(EgressPolicy(), _omitted_item_count=2, source_columns_incomplete=False)


@pytest.mark.parametrize("confirmation", [True, False])
def test_results_require_their_reader_permissions_but_state_and_identifiers_remain_visible(tmp_path, confirmation):
    def view(policy, *steps):
        return send(tmp_path, policy, steps=list(steps), confirmation=confirmation)

    artifact = {"artifacts": [{"artifact_id": "units", "result": {"average": 981.37}}]}
    fit = {"model_estimates": {"models": [{"estimate": 821.75}]}}
    ids = {"status": "completed", "artifacts": [{"artifact_id": "label-only", "available": False}]}
    assert "label-only" in view(STATE, ids)
    assert "981.37" in view(TABLES, artifact)
    assert "981.37" not in view(STATE, artifact), "Never send aggregate results under only workbench_state"
    assert "821.75" not in view(TABLES, fit), "Inline model output requires the coefficient reader permission"
    assert "821.75" in view(EgressPolicy(), fit)
    assert "821.75" not in view(TABLES, artifact, fit)
    model_only = EgressPolicy(providers={"remote": frozenset({"workbench_state", "model_result"})})
    assert "981.37" not in view(model_only, fit, artifact)
    assert "821.75" in view(model_only, fit)
    if not confirmation:
        assert json.loads(view(STATE, artifact))["output"]["operation"]["status"] == "completed"


def test_legacy_scoped_confirmation_and_broken_result_do_not_escape_filtering(tmp_path):
    facts = {"status": "completed", "operation_id": "operation.multi_step",
             "results": [{"artifacts": [{"result": {"statistic": 791.31}}]}]}
    scoped = outcome_text(facts).replace("again): [", 'again), all read_with {"operation_record_id":"op"}: [')
    assert "791.31" in send(tmp_path, TABLES, confirmation=True, text=scoped)
    assert "791.31" not in send(tmp_path, STATE, confirmation=True, text=scoped)
    assert "791.31" not in send(tmp_path, TABLES, confirmation=True, text=scoped[:-1])


@pytest.mark.parametrize("length", [2, 45])
def test_execution_journal_only_supplies_status_to_model_history(tmp_path, length):
    from workbench.agent.compaction import serialize_for_summary
    from workbench.agent.context import ContextBuilder
    from workbench.agent.operation_outcome import result_view
    from workbench.agent.session import JsonlSessionRepository

    repo = JsonlSessionRepository(tmp_path / "workbench")
    repo.create_session("s", chain_id="c", role="chain")
    status = {"record_id": "record", "operation_id": "operation.multi_step", "status": "completed"}
    result = {"statistic": 489.3592, "periods": list(range(length))}
    packet = {**status, "outputs": {"post_estimation_results": [{"result": result}]}}
    internal = repo.append("s", "custom_message", {"message_type": "operation_result", "audience": "model",
        "operation_result": packet, "content": result_view(packet)})
    assert "489.3592" not in serialize_for_summary([internal]), "Keep internal outputs out of summary prose"
    facts = {"operation_record_id": "record", "status": "completed", "operation_id": "operation.multi_step",
             "results": [{"artifacts": [{"artifact_id": "table", "result": result}]}]}
    repo.append("s", "custom_message", {"message_type": "agent_operation_result", "name": "workbench_operation_result",
        "metadata": facts, "content": outcome_text(facts)})
    messages = ContextBuilder(repo).build("s").messages
    assert json.loads(messages[0]["content"]) == status
    for policy, expected in [(STATE, 0), (TABLES, 1)]:
        save_policy(tmp_path, policy)
        with egress_project(tmp_path):
            sent = guard_outgoing_messages(messages, base_url="https://model.invalid/v1")
        assert json.dumps(sent).count("489.3592") == expected, "Only publish evidence through its permitted reader"
    assert repo.get_branch("s")[0].payload["operation_result"] == packet


def test_project_before_summary_and_recheck_recipient_before_reuse(tmp_path):
    import asyncio
    from tests.test_agent_compaction import Scripted, session
    from tests.test_v192_agent_request_projection import append_result
    from workbench.agent.compaction import CompactionPolicy, compact
    from workbench.agent.context import ContextBuilder
    from workbench.egress import EgressPolicyError
    from workbench.llm.config import LLMConfig

    repo = session(tmp_path)
    adapter = Scripted(["Average 587.926", "Read again."])
    endpoint = "https://model.invalid/v1"
    adapter.config = LLMConfig(endpoint, "offline", "mock", provider_id="reader")
    facts = {"status": "completed", "operation_id": "operation.multi_step",
             "results": [{"artifacts": [{"result": {"estimate": 587.926}}]}]}

    def exchange():
        repo.append("s", "custom_message", {"name": "workbench_operation_result", "content": outcome_text(facts)})
        append_result(repo, "s", "show_dataset_rows", "rows", {"rows": ["private-value"]})
        repo.append("s", "message", {"role": "user", "content": "Please continue."})
        asyncio.run(compact(repo, "s", adapter, CompactionPolicy(None), trigger="manual", tokens_before=520))
        return adapter.requests[-1].messages

    def wire(messages, provider="reader"):
        return json.dumps(guard_outgoing_messages(messages, base_url=endpoint, provider_id=provider))

    with egress_project(tmp_path):
        repo.append("s", "message", {"role": "user", "content": "Report the result."})
        save_policy(tmp_path, TABLES)
        initial = exchange()
        assert "587.926" in wire(initial) and "private-value" not in wire(initial), (
            "Apply the tool policy while the summary history still contains its reader identities")
        stored = ContextBuilder(repo).build("s").messages
        assert "587.926" in wire(stored) and "587.926" not in wire(stored, "other")
        save_policy(tmp_path, STATE)
        assert "587.926" not in wire(stored), "Do not reuse a summary after access changes"
        from workbench.agent.prefetch_design import correction_evidence
        evidence = correction_evidence(stored, project=tmp_path, config=adapter.config, can_read=True)
        assert "587.926" not in str(evidence), "Use only permitted values when suggesting the closest result"
        with pytest.raises(EgressPolicyError):
            wire(initial)
        later = wire(exchange())
        assert "587.926" not in later and "private-value" not in later
        assert "Please continue." in later and len(adapter.requests) == 2


def test_reused_call_ids_use_their_own_preceding_tool_request(tmp_path):
    messages = []
    for tool, value in [("show_dataset_rows", "row-private"), ("inspect_data_schema", "allowed-metadata")]:
        messages.extend([{"role": "assistant", "tool_calls": [{"tool_call_id": "same", "tool_id": tool}]},
                         {"role": "tool", "tool_call_id": "same", "content": json.dumps({"output": value})}])
    save_policy(tmp_path, TABLES)
    with egress_project(tmp_path):
        sent = guard_outgoing_messages(messages, base_url="https://model.invalid/v1")
    assert "row-private" not in sent[1]["content"] and "allowed-metadata" in sent[3]["content"], (
        "A later use of the same provider identifier cannot reclassify an earlier result")


@pytest.mark.parametrize(("tool", "collection"), [
    ("search_project_conversations", "hits"), ("read_project_conversation", "messages")
])
def test_recalled_unbound_summaries_are_not_workbench_state(tmp_path, tool, collection):
    output = {collection: [{"role": "user", "content": "question"},
                           {"role": "summary", "entry_id": "entry", "snippet": "197.223", "content": "197.223"}]}
    messages = [{"role": "assistant", "tool_calls": [{"tool_call_id": "call", "tool_id": tool}]},
                {"role": "tool", "tool_call_id": "call", "content": json.dumps({"ok": True, "output": output})}]
    save_policy(tmp_path, STATE)
    with egress_project(tmp_path):
        sent = guard_outgoing_messages(messages, base_url="https://model.invalid/v1")[-1]["content"]
    assert "197.223" not in sent and "entry" in sent and "question" in sent


def test_manual_compaction_uses_the_session_project_policy(tmp_path, monkeypatch):
    import httpx
    from fastapi.testclient import TestClient
    from tests.test_agent_compaction import session
    from tests.test_agent_routes import _config
    from workbench.agent.model import OpenAICompatibleModelAdapter
    from workbench.agent.runtime_adapter import headless_runtime_scope
    from workbench.app import app
    from workbench.egress import read_audit
    from workbench.llm import client

    monkeypatch.setenv("WORKBENCH_EGRESS_AUDIT_DIR", str(tmp_path / "other"))
    seen = []

    def respond(request):
        seen.append(json.loads(request.content))
        delta = {"choices": [{"delta": {"content": "Read the original."}, "finish_reason": "stop"}]}
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              text="data: " + json.dumps(delta) + "\n\ndata: [DONE]\n\n")

    monkeypatch.setattr(client, "_async_client_factory", lambda config: httpx.AsyncClient(
        transport=httpx.MockTransport(respond), event_hooks={"request": [client._agent_request_hook]}))
    repo = session(tmp_path)
    repo.append("s", "message", {"role": "user", "content": "Check the average."})
    facts = {"status": "completed", "operation_id": "operation.multi_step",
             "results": [{"artifacts": [{"result": {"average": 648.127}}]}]}
    repo.append("s", "custom_message", {"name": "workbench_operation_result", "content": outcome_text(facts)})
    repo.append("s", "message", {"role": "user", "content": "What next?"})
    save_policy(tmp_path, STATE)
    with headless_runtime_scope(adapter_factory=OpenAICompatibleModelAdapter, config=_config()):
        with TestClient(app, base_url="http://127.0.0.1") as http:
            response = http.post("/agent/sessions/s/compact", params={"project_root": str(tmp_path)}, json={})
    assert response.status_code == 200, response.text
    body, = seen
    assert "648.127" not in str(body) and "_workbench_summary_scope" not in str(body)
    assert len(read_audit(tmp_path)) == 1, "Audit the actual summary request once against the session project"


def test_local_near_matches_are_not_repeated_as_assistant_history(tmp_path):
    from tests.test_agent_compaction import session
    from workbench.agent.compaction import serialize_for_summary
    from workbench.agent.context import ContextBuilder
    from workbench.agent.numeric_grounding import Finding, unverified_note

    repo = session(tmp_path)
    finding = Finding("128.758", ("128.759",))
    original = repo.append("s", "message", {"role": "assistant",
        "content": "Estimated 128.758.\n\n" + unverified_note([finding], "en"),
        "numeric_check": {"unverified": [finding.to_dict()]}})
    assert "128.759" in original.payload["content"]
    assert "128.759" not in json.dumps(ContextBuilder(repo).build("s").messages)
    assert "128.759" not in serialize_for_summary([original])

"""The next permitted step comes from the local receipt without exposing evidence to MCP."""

from tests.test_manual_operations import _confirm, client
from tests.test_research_intents import DID, data, design_fixture, target
from workbench.agent.operation_outcome import outcome_text
from workbench.agent.operations import OperationRecordStore
from workbench.egress import egress_project, guard_outgoing_messages
from workbench.mcp_client import connect
from workbench.services import manual_operations


def test_status_is_local_and_does_not_rebuild_workflow_results(tmp_path, monkeypatch, client):
    case = design_fixture(tmp_path, monkeypatch, data())
    root = str(case.project_root)
    with connect(root, case.run_id, "stage:source", case.artifact_id) as mcp:
        draft = mcp.call_tool("arboris_preview_" + DID["design"], DID, next_actions=True)["structuredContent"]
        assert draft["next_actions"] == ["review_in_workbench"]
        assert mcp.call_tool("arboris_status", {"request_id": "foreign"}, next_actions=True)["isError"]
        ref = {"request_id": draft["request_id"]}
        review = client.get("/research/preview", params=dict(ref, project_root=root)).json()
        assert review["next_actions"] == draft["next_actions"]
        done = _confirm(client, root, review).json()
        assert done["status"] == "completed" and done["research"]["results"]
        status = mcp.call_tool("arboris_status", ref, next_actions=True)["structuredContent"]
        assert set(status) == {"status", "request_id", "steps", "next_actions"}
        assert status["next_actions"] == done["next_actions"] == ["inspect_evidence_in_workbench"]
        assert all(set(s) == {"step_id", "operation_id"} for s in status["steps"])

    record = OperationRecordStore(case.project_root / "workbench", create=False).get(done["operation_record_id"])
    steps = case.orchestrator.context_provider.executed_workflow_results(record)
    content = outcome_text({"status": record.status, "operation_id": record.operation_id, "results": steps})
    messages = [{"role": "system", "name": "workbench_operation_result", "content": content}]
    with egress_project(case.project_root):
        sent = guard_outgoing_messages(messages, base_url="https://remote.example/v1")[0]["content"]
    assert "Difference in differences" in sent
    assert status["next_actions"][0] in sent, "Keep actions inside the research receipt sent after confirmation"

    def unexpected_read(*args, **kwargs):
        raise AssertionError("A status lookup must not open the graph or recompute a result projection")

    monkeypatch.setattr(manual_operations, "_result", unexpected_read)
    light = manual_operations.research_status(root, ref["request_id"])
    assert light["status"] == "completed" and light["steps"] == status["steps"]
    assert light["target"]["artifact_id"] == target(case)["artifact_id"]
    assert set(light) == {"target", "request_id", "status", "steps"}

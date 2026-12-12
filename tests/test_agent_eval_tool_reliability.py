"""Only matching receipts count as local repairs. Approval and execution are separate events."""
import json

from agent_eval.tool_reliability import observe


def test_tool_denials_and_previews_do_not_become_successful_executions():
    entries = []

    def emit(kind, **payload):
        entries.append({"entry_type": kind, "payload": payload})

    def submit(name, outcome, source="source"):
        ref = str(len(entries))
        args = {"operation_id": "operation.multi_step", "target": {"run_id": source, "node_ref": "dataset"},
                "changes": {"steps": [{"step_id": "a", "operation_id": "analysis"}]}}
        emit("message", role="assistant", tool_calls=[dict(tool_id=name, tool_call_id=ref, arguments=args)])
        emit("message", role="tool", name=name, tool_call_id=ref, content=json.dumps(outcome))

    error = {"ok": False, "error": "invalid_tool_arguments"}
    accepted = {"ok": True, "output": {"requires_confirmation": True}}
    submit("run_operation", error)
    submit("run_operation", accepted, "other")
    submit("run_operation", error)
    submit("run_operation", accepted)
    submit("run_operation", {"ok": True, "output": {"denied": True}})
    submit("run_operation", {"ok": True, "output": {"executed": False, "error": "stale"}})
    submit("update_plan", {"ok": True, "output": {"saved": False}})
    emit("custom_message", name="workbench_operation_result", metadata={"operation_record_id": "a", "status": "failed"})
    emit("custom_message", name="workbench_operation_result", metadata={"operation_record_id": "a", "status": "failed"})
    submit("run_operation", error)
    emit("message", role="user", content="Correction")
    submit("run_operation", accepted)
    counts = observe({"status": "ran", "conversation": {"entries": entries, "confirmations": 3, "nudges": 1}})
    assert counts["tool_results"] == 9 and counts["refused"] == 3
    assert counts["permission_denials"] == 1 and counts["plans_not_saved"] == 1
    assert counts["execution_failed"] == 1 and counts["execution_completed"] == 0
    assert counts["operation_errors"] == 1 and counts["confirmations"] == 3 and counts["nudges"] == 1
    assert counts["proposal_incidents"] == 2 and counts["proposal_repairs"] == 1, (
        "Require the same source and steps, collapse repeated failures and stop tracking at user input")
    assert "false_refusals" not in counts, "A user-approved proposal is not an independent validity label"
    submit("run_operation", {"ok": True, "output": {"executed": True, "operation": {
        "record_id": "a", "status": "failed"}}})
    counts = observe({"status": "ran", "conversation": {"entries": entries}})
    assert counts["execution_failed"] == 1 and counts["operation_errors"] == 2, (
        "Deduplicate immediate and confirmed results by the operation record, even after an OK tool envelope")

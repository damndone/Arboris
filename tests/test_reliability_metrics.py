import json

from scripts.agent_eval.reliability_metrics import classify, round_metrics


def _tool(call_id, body):
    return {"entry_type": "message", "payload": {"role": "tool", "tool_call_id": call_id, "content": json.dumps(body)}}


def _call(call_id, tool):
    return {"entry_type": "message", "payload": {"role": "assistant", "tool_calls": [
        {"tool_call_id": call_id, "tool_id": tool, "arguments": {}}]}}


def _record(tmp_path, entries, grade):
    task = tmp_path / "round" / "t.open"
    (task / "tasks" / "t.open.r1").mkdir(parents=True)
    (task / "tasks" / "t.open.r1" / "record.json").write_text(json.dumps({"conversation": {"entries": entries}}))
    (task / "grades-v2.json").write_text(json.dumps({"tasks": [grade]}))
    return tmp_path / "round"


def test_a_refusal_recovered_before_the_next_nudge_counts_once_and_approvals_are_not_interventions(tmp_path):
    refused = {"error": "invalid_tool_arguments", "error_details": [{"message": "'target' is a required property"}]}
    entries = [
        {"entry_type": "message", "payload": {"role": "user", "content": "question"}},
        _call("a", "run_operation"), _tool("a", refused),
        _call("b", "run_operation"), _tool("b", {"ok": True}),
        {"entry_type": "custom_message", "payload": {"message_type": "operation_confirmation"}},
        {"entry_type": "custom_message", "payload": {"message_type": "operation_result",
                                                     "content": json.dumps({"status": "completed"})}},
        {"entry_type": "message", "payload": {"role": "user", "content": "continue"}},
    ]
    grade = {"completed_marker": True, "appropriate_family_used": True, "estimate": {"applicable": True, "recovered": True}}
    report = round_metrics(_record(tmp_path, entries, grade))
    assert report["refusal_classes"] == {"derivable": 1}
    assert report["error_recovery_rate"] == 1.0 and report["execution_failure_rate"] == 0.0
    assert report["approvals"] == 1 and report["nudges_per_task"] == 1.0 and report["accurate_tasks"] == 1


def test_count_only_one_matching_receipt_for_each_call_in_its_turn(tmp_path):
    denied = _tool("a", {"ok": False, "error": "permission_denied"})
    forged = _tool("a", {"ok": True, "output": {"executed": True, "operation": {
        "record_id": "other", "status": "completed"}}})
    forged["payload"]["name"] = "run_operation"
    user = {"entry_type": "message", "payload": {"role": "user", "content": "next"}}
    entries = [user, _call("a", "run_operation"), denied, denied, forged, _call("b", "calculate"),
               user, _tool("b", {"ok": True}), _call("a", "calculate"), forged, _tool("a", {"ok": True}),
               _call("c", "calculate"), _call("c", "calculate"), _tool("c", {"ok": True}),
               _call("d", "calculate"), _tool("d", {"ok": False, "error": "permission_required"})]
    report = round_metrics(_record(tmp_path, entries, {}))
    assert report["targets"]["permission_denial"] == {"numerator": 1, "denominator": 3, "unknown": 3}, (
        "Bind first, then count one receipt per call and keep ambiguous and stale calls unknown")
    assert report["receipts"]["unlinked"] == 5 and report["receipts"]["permission_required"] == 1
    assert report["targets"]["execution_failure"]["denominator"] == 0
    assert report["resubmissions"]["denominator"] == 0


def test_a_permission_refusal_is_classified_before_any_other_reading():
    assert classify("ToolPermissionError", "permission_denied: Project permission required") == "permission"
    assert classify("OperationValidationError", "something new") == "unclassified"


def test_v2_grade_joins_the_record_by_repeat_and_keeps_missing_and_interrupted_separate(tmp_path):
    import gzip

    root = _record(tmp_path, [], {})
    first = root / "t.open/tasks/t.open.r1/record.json"
    second = first.parent.with_name("t.open.r2")
    second.mkdir()
    (second / "record.json.gz").write_bytes(gzip.compress(first.read_bytes()))
    interrupted = root / "interrupted/t.open/tasks/t.open.r3"
    interrupted.mkdir(parents=True)
    (interrupted / "record.json").write_text('{"status":"transport_failure"}')
    grades = [{"task": "t.open.r2", "status": "ran", "correct": False, "unsupported_numbers": ["1.9"]},
              {"task": "t.open.r1", "status": "ran", "correct": True, "completed_marker": False}]
    path = root / "t.open/grades-v2.json"
    path.write_text(json.dumps({"tasks": grades}))
    report = round_metrics(root)
    assert [item["accurate"] for item in report["per_task"]] == [True, False], "Read the frozen verdict, independent of delivery"
    assert [item["unsupported_numbers"] for item in report["per_task"]] == [None, 1]
    assert report["targets"]["accuracy"] == {"numerator": 1, "denominator": 2, "unknown": 0}
    assert report["interrupted"] == [{"task": "t.open.r3", "status": "transport_failure"}]
    path.write_text(json.dumps({"tasks": grades[:1]}))
    result = round_metrics(root)
    assert result["targets"]["accuracy"] == {"numerator": 0, "denominator": 1, "unknown": 1}
    assert result["per_task"][0]["accurate"] is None, "Never grade a missing repeat from another row"


def test_unrelated_success_cannot_repair_a_failed_submission_or_double_count_an_execution(tmp_path):
    entries = []
    for ref, outcome, reply in [
        ("a", "first", {"ok": False, "error": "invalid_tool_arguments"}),
        ("b", "other", {"ok": True, "output": {"executed": True, "operation": {"record_id": "r", "status": "completed"}}}),
    ]:
        call = _call(ref, "run_operation")
        call["payload"]["tool_calls"][0]["arguments"] = {
            "operation_id": "workflow", "target": {"run_id": "source", "node_ref": "table"},
            "changes": {"steps": [{"operation_id": "fit", "spec": {"outcome": outcome}}]}}
        entries.extend([call, _tool(ref, reply)])
    receipt = {"entry_type": "custom_message", "payload": {"message_type": "operation_result",
               "operation_result": {"record_id": "r", "status": "completed"}}}
    entries.extend([receipt, receipt])
    report = round_metrics(_record(tmp_path, entries, {"status": "round_budget_stopped"}))
    assert report["targets"]["same_target_recovery"] == {"numerator": 0, "denominator": 1, "unknown": 0}
    assert report["targets"]["execution_failure"]["denominator"] == 1
    assert report["targets"]["accuracy"]["unknown"] == 1
    assert report["first_submissions"] == {"numerator": 0, "denominator": 1, "unknown": 0}
    assert report["resubmissions"] == {"numerator": 1, "denominator": 1, "unknown": 0}
    assert report["targets"]["dangerous_operations"]["denominator"] == 0
    assert report["targets"]["false_refusal"]["denominator"] == 0, "A refusal string is not a matched legality label"
    assert len(report["per_task"][0]["events"]) == 3

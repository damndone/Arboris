"""Only matching receipts count as local repairs. Approval and execution are separate events."""
import json

import pytest

from agent_eval.tool_reliability import observe


def test_marker_stop_needs_a_matching_final_server_receipt():
    message = {"role": "assistant", "content": "I will confirm when finished."}
    record = {"status": "ran", "conversation": {"completed_marker": True, "stop_reason": "completion_marker",
              "turns": [{"reply": message["content"]}], "entries": [{"entry_type": "message", "payload": message}]}}
    assert observe(record)["marker_without_receipt"] == 1, "Keep historical marker-only records unverified"
    message["analysis_completion"] = {"status": "partial", "server_marker": False}
    assert observe(record)["marker_with_partial_analysis"] == 1, "Separate quoted completion from verified delivery"
    message["analysis_completion"] = {"status": "completed", "server_marker": True}
    assert observe(record)["marker_with_server_completion"] == 1
    record["conversation"]["turns"].append({"reply": "Different turn"})
    assert observe(record)["marker_without_receipt"] == 1, "Never carry server completion across replies"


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


def _call(entries, args, response, tool="run_operation"):
    ref = str(len(entries))
    entries.extend([
        {"entry_type": "message", "payload": {"role": "assistant", "tool_calls": [
            {"tool_id": tool, "tool_call_id": ref, "arguments": args}]}},
        {"entry_type": "message", "payload": {"role": "tool", "name": tool, "tool_call_id": ref,
                                                  "content": json.dumps(response)}},
    ])


def _result(status):
    return {"entry_type": "custom_message", "payload": {"name": "workbench_operation_result", "metadata": {
        "operation_record_id": "run", "operation_id": "workflow", "proposal_id": "idea", "status": status}}}


def test_count_only_adjacent_target_corrections_with_a_matching_saved_draft():
    from copy import deepcopy

    entries = []
    source = {"run_id": "study", "artifact_id": "sample"}
    completion = {"source": source, "playbooks": [], "scope": "question"}
    original = {"question": "Estimate ATC.", "completion": completion,
                "steps": [{"step_id": "estimate", "operation_ids": ["study"], "title": "Estimate"}]}
    target = {"estimand": "ATC", "outcome": "distance", "treatment": "access"}
    corrected = dict(original, completion=dict(completion, target=target))
    user = {"kind": "user_message"}
    required = dict(version="agent.task-requirements/v1", status="verified", scope="question", estimands=["ATC"],
                    sources=[user], latest_request=user, request_chain_sha256="f" * 64)
    plan = dict(corrected, completion=dict(corrected["completion"], source=dict(source, sha256="f" * 64)),
                version=1, status="draft", task_requirements=required)
    _call(entries, original, {"ok": True, "output": {"saved": False,
          "error": "target:requested_estimand_unbound. Bind every requested target."}}, "update_plan")
    _call(entries, corrected, {"ok": True, "output": {"saved": True, "plan": plan}}, "update_plan")
    for entry in entries:
        entry["payload"]["command_id"] = "request"

    def count(messages):
        return observe({"status": "ran", "conversation": {"entries": messages}})

    before, rejection, retry, saved = entries
    assert count(entries)["plan_target_omissions"] == count(entries)["plan_target_repairs"] == 1
    assert count(entries)["plans_not_saved"] == 1 and count(entries)["first_update_plan_ok"] == 0
    for boundary in ({"entry_type": "message", "payload": {"role": "user"}},
                     {"entry_type": "plan_edit_intent", "payload": {}}, _result("completed")):
        assert not count([before, rejection, boundary, retry, saved])["plan_target_repairs"]
    for field in ({"question": "Changed"}, {"steps": []}, {"completion": dict(corrected["completion"],
                  source=dict(source, run_id="changed"))}):
        changed = deepcopy(entries)
        changed[2]["payload"]["tool_calls"][0]["arguments"].update(field)
        assert not count(changed)["plan_target_repairs"], "Do not credit a different request"
    for field in ({"completion": completion}, {"status": "blocked"}, {"steps": []},
                  {"task_requirements": dict(required, estimands=["ATT"])}):
        _saved = {"ok": True, "output": {"saved": True, "plan": dict(plan, **field)}}
        other = dict(saved, payload=dict(saved["payload"], content=json.dumps(_saved)))
        assert not count([before, rejection, retry, other])["plan_target_repairs"]
    saved["payload"]["command_id"] = "another"
    assert not count(entries)["plan_target_repairs"], "Link both receipts to the same command"


def test_count_the_first_real_submission_separately_from_all_preparations():
    entries = []
    record = {"status": "ran", "conversation": {"entries": entries}}
    for status in ("blocked", "ready", "deferred"):
        _call(entries, {"prepare_only": True},
              {"ok": True, "output": {"prepared": True, "preflight": {"status": status}}})
    _call(entries, {"prepare_only": "true"}, {"ok": False, "error": "invalid_tool_arguments"})
    counts = observe(record)
    assert counts["preparations"] == 4 and counts["preparations_blocked"] == counts["preparations_refused"] == 1
    assert counts["first_submission"] == 0, "Only count attempts to submit for review or execution"
    _call(entries, {}, {"ok": False})
    _call(entries, {}, {"ok": True, "output": {"requires_confirmation": True}})
    counts = observe(record)
    assert counts["first_submission"] == 1 and not counts["first_submission_accepted"]
    assert counts["submissions"] == 2 and counts["submissions_accepted"] == 1
    assert counts["refused"] == 2 and not counts["execution_completed"]
    entries.clear()
    _call(entries, {}, {"ok": True, "output": {"executed": False, "needs_plan_step": True}})
    assert observe(record)["first_submission_accepted"] == 0


def test_recovery_requires_matching_review_and_one_terminal_result():
    entries = []
    proposal = dict(proposal_id="idea", operation_id="workflow", revision=1, fingerprint="abc", session_id="s")
    args = {"target": {"run_id": "source", "node_ref": "stage"}, "operation_id": "workflow",
            "changes": {"steps": [{"operation_id": "test"}]}}
    proposal.update(args)
    _call(entries, args, {"ok": False})
    _call(entries, args, {"ok": True, "output": {"proposal": proposal, "requires_confirmation": True}})
    confirmation = dict(proposal, actor_type="user", status="confirmed")
    entries.append({"entry_type": "custom_message", "payload": {"message_type": "operation_confirmation",
                    "operation_record_id": "run", "confirmation": confirmation}})
    record = {"status": "ran", "conversation": {"entries": entries}}
    entries.append(_result("running"))
    assert not observe(record)["proposal_repair_completed"], "Approval alone is not a successful execution"
    entries.extend([_result("completed"), _result("completed")])
    counts = observe(record)
    assert counts["proposal_repairs"] == counts["execution_completed"] == counts["proposal_repair_completed"] == 1
    assert counts["repair_human_confirmed"] == 1 and not counts["execution_other"]
    for idx in (0, 2):
        entries[idx]["payload"]["tool_calls"][0]["arguments"] = dict(args, target=dict(args["target"], node_ref="other"))
    mismatch = observe(record)
    assert mismatch["repair_scope_unverified"] == 1 and not mismatch["proposal_repair_completed"]
    for idx in (0, 2):
        entries[idx]["payload"]["tool_calls"][0]["arguments"] = args
    confirmation["revision"] = 2
    assert not observe(record)["proposal_repair_completed"], "Never credit a changed proposal revision"
    confirmation.update(revision=1, fingerprint="changed")
    assert not observe(record)["proposal_repair_completed"]
    entries.append(_result("failed"))
    with pytest.raises(ValueError, match="conflicting terminal"):
        observe(record)


def test_intent_correction_does_not_credit_a_different_method_and_counts_policy_separately():
    entries = []
    base = {"source": {"run_id": "source", "node_ref": "stage"}, "intent": {"design": "estimate", "method": "X"}}
    _call(entries, base, {"ok": False, "error": "permission_required"})
    _call(entries, base, {"ok": False, "error": "permission_denied"})
    _call(entries, base, {"ok": False, "error": "invalid_tool_arguments"})
    _call(entries, dict(base, intent={"design": "estimate", "method": "Y"}),
          {"ok": True, "output": {"executed": True, "operation": {"record_id": "other", "status": "completed"}}})
    _call(entries, {}, {"ok": True, "output": {"saved": True, "preflight": {"status": "blocked",
          "blockers": [{"code": "PROJECT_OPERATION_DENIED"}]}}}, "update_plan")
    record = {"status": "ran", "conversation": {"entries": entries}}
    counts = observe(record)
    assert counts["permission_denials"] == counts["permission_required"] == counts["plans_policy_blocked"] == 1
    assert counts["intent_submissions"] == 4 and counts["intent_incidents"] == 1 and not counts["intent_repairs"]
    _call(entries, base, {"ok": True, "output": {"executed": True, "operation": {"record_id": "ok", "status": "completed"}}})
    assert observe(record)["intent_repair_completed"] == 1


def test_human_message_between_approval_and_receipt_prevents_autonomous_recovery():
    proposal = dict(proposal_id="review", operation_id="workflow", revision=2, session_id="s", fingerprint="fp",
                    target={"run_id": "source", "node_ref": "table"}, changes={"steps": [{"operation_id": "test"}]})
    entries = []
    _call(entries, proposal, {"ok": False})
    _call(entries, proposal, {"ok": True, "output": {"proposal": proposal, "requires_confirmation": True}})
    entries.append({"entry_type": "custom_message", "payload": {"message_type": "operation_confirmation",
                    "operation_record_id": "rec", "confirmation": dict(proposal, status="confirmed")}})
    result = {"entry_type": "custom_message", "payload": {"name": "workbench_operation_result", "metadata": {
        "operation_record_id": "rec", "proposal_id": "review", "operation_id": "workflow", "status": "completed"}}}
    entries.append({"entry_type": "custom_message", "payload": {"message_type": "operation_result",
                    "operation_result": {"record_id": "rec", "status": "completed"}}})
    assert observe({"conversation": {"entries": [*entries, result]}})["proposal_repair_completed"] == 1
    entries.insert(-1, {"entry_type": "message", "payload": {"role": "user", "content": "change course"}})
    assert not observe({"conversation": {"entries": [*entries, result]}})["proposal_repair_completed"]

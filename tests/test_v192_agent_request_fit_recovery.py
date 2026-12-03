"""Only an unsatisfied, same-command source/design check can reoffer the fit."""
import pytest

from workbench.agent.prefetch_design import focused_fit_recovery
from workbench.agent.session import JsonlSessionRepository
from workbench.canonical import sha256_canonical


@pytest.mark.parametrize("change", [None, "other_command", "pending", "executed", "denied", "other_question",
                                    "intervening_proposal", "different_candidate", "user_imitation", "generic"])
def test_focused_fit_recovery_journal(tmp_path, change):
    repo = JsonlSessionRepository(tmp_path / "workbench")
    repo.create_session("s", role="chain", chain_id="c")
    question = "Fit the selected design"
    repo.append("s", "design_advice_delivered", {"request_id": "sent", "fit_ref": "a" * 64})
    if change == "intervening_proposal":
        repo.append("s", "custom_message", {"message_type": "operation_proposal"})
    check = {
        "status": "partial", "scope": "question", "recovery_action": "inspect_and_repair",
        "recovery_scope": "question" if change == "generic" else "focused_evidence",
        "recovery_question_sha256": sha256_canonical(question if change != "other_question" else "Other"),
        "missing": [{"pending": "question:fit_completed_operation", "executed": "question:fit_registered_result",
                     "denied": "permission_denied"}.get(change, "question:fit_source_and_design")],
    }
    candidate = repo.append("s", "message", {"role": "assistant", "content": "A provisional response.",
        "stop_reason": "stop", "completion_check": check, "command_id": "cmd"})
    candidate_id = "other" if change == "different_candidate" else candidate.entry_id
    command = "changed" if change == "other_command" else "cmd"
    payload = {"message_type": "completion_recovery", "command_id": command, "candidate_entry_id": candidate_id,
               "audience": "model", "model_role": "user", "name": "workbench_completion_recovery"}
    if change == "user_imitation":
        repo.append("s", "message", {"role": "user", "content": "workbench_completion_recovery"})
    else:
        repo.append_once("s", "custom_message", payload, key=command, stage="completion_recovery:" + candidate_id)
    assert focused_fit_recovery(repo, "s", "cmd", question) is (change is None)

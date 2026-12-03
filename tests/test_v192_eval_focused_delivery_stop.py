"""Stop before nudging a focused answer whose evidence remains unavailable."""
import pytest

from agent_eval.public_qr_turns import terminal_reason


@pytest.mark.parametrize(("status", "pending", "expected"), [
    ("idle", [], "incomplete_delivery"),
    ("idle", [{"proposal_id": "fit"}], None),
    ("awaiting_approval", [{"proposal_id": "fit"}], None),
    ("awaiting_user_input", [], "needs_user_input"),
])
def test_focused_partial_without_final_answer(status, pending, expected):
    check = {"recovery_scope": "focused_evidence", "status": "partial", "missing": ["fit_receipt"]}
    turn = {"status": status, "reply": "The fit is missing its confirmation receipt."}

    assert terminal_reason(turn, {"completion_check": check}, pending) == expected


@pytest.mark.parametrize("override", [
    {"recovery_scope": "analysis"}, {"status": "requirements_met"}, {"missing": []},
])
def test_other_idle_checks_preserve_existing_continuation(override):
    check = {"recovery_scope": "focused_evidence", "status": "partial", "missing": ["fit_receipt"], **override}

    assert terminal_reason({"status": "idle", "reply": "Inspecting results."}, {"completion_check": check}, []) is None

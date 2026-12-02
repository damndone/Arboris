"""Public QR Ask uses a registered source and the same durable dispatch boundary as dev pilots."""
import json
from pathlib import Path

import pytest

from agent_eval import public_qr
from agent_eval.budget import BudgetStop
from agent_eval.recovery import RecoveryJournal


def test_position_and_unknown_dispatch_are_bound(tmp_path):
    journal = public_qr.QRJournal.create(tmp_path/'round', {}, source_kind='independent_mock')
    assert list(journal.position_limits.items()) == [('qrdata.368.r1', 8)]
    with pytest.raises(ValueError):
        journal.directory('qrdata.397.r1')
    key = journal.admit(public_qr.NAME, b'{}', 8192)
    journal.send(public_qr.NAME, key)
    reopened = public_qr.QRJournal(journal.root)
    assert not reopened.reconcile()
    assert reopened.state['blocked'] == 'sent_without_receipt'
    with pytest.raises(BudgetStop):
        reopened.admit(public_qr.NAME, b'{}', 8192)
    with pytest.raises(ValueError):
        RecoveryJournal(journal.root)


def test_requires_position_specific_approval(tmp_path):
    plan = {'candidate': 'a'*40, 'position': public_qr.NAME, 'root': str(tmp_path)}
    wrong = tmp_path/'approval.json'
    wrong.write_text(json.dumps({'decision': 'approve', 'position': 'wage.iv.pair'}))
    with pytest.raises(ValueError, match='authorization'):
        public_qr.approval(plan, wrong, 'test-token')


@pytest.mark.parametrize(("status", "payload", "expect"), [
    ("idle", {"early_probability_question": {"needs": "units"}}, "needs_user_input"),
    ("idle", {"completion_check": {"probability_change_clarification": {"missing": "coding"}}}, "needs_user_input"),
    ("awaiting_user_input", {}, "needs_user_input"),
    ("transport_error", {}, "transport_error"),
    ("idle", {"completion_check": {"status": "partial", "missing": ["source"]}}, "incomplete_delivery"),
    ("idle", {"completion_check": {"status": "requirements_met", "missing": []}}, "completion_marker"),
])
def test_terminal_receipt_precedes_nudge_and_eligibility(status, payload, expect):
    from agent_eval.public_qr_turns import terminal_reason
    assert terminal_reason(
        {"status": status, "reply": "ANALYSIS COMPLETE\nFINAL ANSWER: 9.2"}, payload, []) == expect

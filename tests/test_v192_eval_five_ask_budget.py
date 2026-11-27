import pytest

from agent_eval.budget import BudgetStop, TaskStop
from agent_eval.recovery import RecoveryGuard, RecoveryJournal
from agent_eval.five_ask_recovery import FiveAskMockJournal
from agent_eval_v192_ask_pair_plan import CAP
from agent_eval_v192_sentinel import DEV, FIXED

NAMES = [p.name for p in FIXED if p.parent == DEV]
BODY = b'{"max_tokens":32}'


@pytest.fixture
def plan():
    return {"schema": "five-ask-offline-pair-plan/v1", "status": "proposed_only",
            "authorized_new_requests": 0, "proposed_total_request_cap": 5 * CAP,
            "positions": [{"name": n, "proposed_request_cap": CAP} for n in NAMES]}


def test_checkpoint_profiles_reject_cross_round_authority(tmp_path, plan):
    old = RecoveryJournal.create(tmp_path / "old", {"authorized": 111}, source_kind="independent_mock")
    from agent_eval.five_ask_recovery import mock_transport
    with pytest.raises(ValueError, match="independent mock checkpoint"):
        mock_transport(old, NAMES[0], None)
    with pytest.raises(ValueError):
        FiveAskMockJournal(old.root)
    with pytest.raises(ValueError):
        FiveAskMockJournal.create(tmp_path / "live", plan, source_kind="nvidia_free")
    with pytest.raises(ValueError):
        FiveAskMockJournal.create(tmp_path / "foreign", old.state["scope"], source_kind="independent_mock")
    new = FiveAskMockJournal.create(tmp_path / "new", plan, source_kind="independent_mock")
    assert len(new.state["positions"]) == 5 and new.state["source_kind"] == "independent_mock"
    with pytest.raises(ValueError):
        RecoveryJournal(new.root)
    with pytest.raises(ValueError, match="four-position"):
        RecoveryGuard(new, NAMES[0], None)


def test_terminal_repeat_and_unknown_usage_block_other_positions_after_reopen(tmp_path, plan):
    j = FiveAskMockJournal.create(tmp_path / "five", plan, source_kind="independent_mock")
    done, uncertain = "binary_logit.open.r2", "binary_logit.open.r3"
    for file in ("record.json", "score.json"):
        (j.directory(done) / file).write_text("{}")
    j.terminal(done, "ran", scored=True)
    restarted = FiveAskMockJournal(j.root)
    with pytest.raises(TaskStop):
        restarted.admit(done, BODY, 32)
    key = restarted.admit(uncertain, BODY, 32)
    restarted.send(uncertain, key)  # journal boundary only; no receiver or transport
    assert not restarted.reconcile()
    for name in NAMES:
        with pytest.raises(BudgetStop):
            FiveAskMockJournal(j.root).admit(name, BODY, 32)
    summary = restarted.summary()
    assert (summary["admissions"], summary["unknown_requests"], summary["real_requests"]) == (1, 1, 0)
    assert summary["duplicate_postscore_dispatches_in_journal"] == 0


def test_proposed_32_per_slot_caps_total_to_160_even_on_restarts(tmp_path, plan):
    j = FiveAskMockJournal.create(tmp_path / "cap", plan, source_kind="independent_mock")
    for _ in range(CAP):
        for name in NAMES:
            j.admit(name, BODY, 32)
        assert j.reconcile()  # local process stopped before send; reservation is still charged
    for name in NAMES:
        with pytest.raises(TaskStop):
            FiveAskMockJournal(j.root).admit(name, BODY, 32)
    assert j.summary()["admissions"] == 160
    assert j.summary()["sent_boundaries"] == 0

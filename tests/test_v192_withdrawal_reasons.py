"""A withdrawn draft names the check that withdrew it, and the number check only when it compared numbers.

Live acceptance C1 on 798e8a09d (2026-12-27): a draft sent back because it saved no plan was shown as withdrawn by the
number check, "some numbers matched no result", although no number had been compared.
"""
from types import SimpleNamespace

import pytest

from workbench.agent.recovery import _send_back
from workbench.agent.session import JsonlSessionRepository
from workbench.http.agent_route_projection import _messages


@pytest.fixture
def repository(tmp_path):
    store = JsonlSessionRepository(tmp_path / "workbench")
    store.create_session("s", chain_id="c", role="chain")
    store.append("s", "message", {"role": "user", "content": "Save this regression as a plan."})
    return store


def shown(repository, **draft):
    entry = repository.append("s", "message", {"role": "assistant", "content": "A draft.", "command_id": "k", **draft})
    return entry, lambda: next(item for item in _messages(repository, "s") if item["entry_id"] == entry.entry_id)


@pytest.mark.parametrize("scope,reason", [
    ("plan_save", "plan_check"), ("numeric_hold", "number_check"), ("plan_steps", "delivery_check"),
    ("focused_evidence", "delivery_check"), ("question", "delivery_check"), (None, "delivery_check")])
def test_a_reply_sent_back_names_the_check_that_sent_it_back(repository, scope, reason):
    entry, view = shown(repository, stop_reason="stop")
    assert "withdrawn_by" not in view()
    core = SimpleNamespace(repository=repository, session_id="s", _active_command_id="k", _user_text="Save it.")
    _send_back(core, entry, "Try again.", "stage", {"recovery_scope": scope})
    assert view()["stop_reason"] == "revised" and view()["withdrawn_by"] == reason


@pytest.mark.parametrize("draft,reason", [
    ({"numeric_check": {"unverified": [{"text": "0.099"}]}}, "number_check"),
    ({"review_revision": True, "numeric_check": {"unverified": [{"text": "0.099"}]}}, "review"),
    ({"review_revision": True}, "review"), ({"period_check": {"finding": {}}}, "period_check"), ({}, None)])
def test_a_saved_draft_names_its_own_record_or_nothing(repository, draft, reason):
    _, view = shown(repository, stop_reason="revised", **draft)
    assert view().get("withdrawn_by") == reason

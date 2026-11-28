"""A durable tool receipt records a report proposal, not its current decision."""

import asyncio

import pytest

from tests.test_agent_core_restart import ProcessLost
from tests.test_v192_agent_completion_controller import (
    CONTINUE, SESSION, analysis, attach, latest, report_count, report_due,
)
from tests.test_v192_agent_completion_scope import interrupt_after_candidate


@pytest.mark.parametrize("decision", ["confirmed", "declined", "revised", "pending"])
def test_interrupted_report_publication_respects_the_current_card_decision(report_due, monkeypatch, decision):
    case = report_due
    core = attach(case, "unused", mode="ask", journal=True)
    core._user_text = CONTINUE
    payload = {"content": "The estimates are ready.", "stop_reason": "stop", "completion_check": core.completion_check()}
    core._prepare_completion_candidate(payload, model_text=payload["content"])
    assert payload["completion_report_pending"]
    turn = asyncio.run(interrupt_after_candidate(core, CONTINUE, payload, terminal=False))
    before = report_count(case)
    with monkeypatch.context() as fail:
        def interrupt(*args, **kwargs):
            raise ProcessLost()
        fail.setattr(core, "_finish_proposal_ready", interrupt)
        with pytest.raises(ProcessLost):
            asyncio.run(core.resume(turn))
    original = core._ready_proposal
    assert original and report_count(case) == before
    proposal = case.orchestrator.proposal_store.latest_revision(original["proposal_id"])
    if decision == "confirmed":
        assert asyncio.run(case.runner(proposal, "user")).status == "completed"
    elif decision == "declined":
        case.orchestrator.decline_proposal(proposal.proposal_id, actor_type="user",
                                            expected=(proposal.revision, proposal.fingerprint))
    elif decision == "revised":
        revised = case.orchestrator.revise_proposal(proposal.proposal_id, base_revision=proposal.revision,
            changes=proposal.changes, expected_effect=["Review the revised report request."])
        assert revised.revision > proposal.revision
    reply = asyncio.run(core.resume(turn))
    state = latest(case)
    assert not core.adapter.requests and report_count(case) == before + int(decision == "confirmed")
    cards = [e.payload["proposal"] for e in case.repository.get_branch(SESSION)
             if e.payload.get("message_type") == "operation_proposal"
             and e.payload["proposal"]["changes"].get("steps", [{}])[0].get("operation_id") == "report.compose"]
    assert [c["proposal_id"] for c in cards] == [proposal.proposal_id]
    if decision == "pending":
        assert state["stop_reason"] == "proposal_ready" and core._ready_proposal["proposal_id"] == proposal.proposal_id
    else:
        assert state["stop_reason"] == "stop" and core._ready_proposal is None
    expected = {"pending": "awaiting_approval", "confirmed": "completed", "declined": "partial", "revised": "partial"}[decision]
    assert state["analysis_completion"]["status"] == expected
    assert ("Workbench: ANALYSIS COMPLETE" in reply) == (decision == "confirmed")

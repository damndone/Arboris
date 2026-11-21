"""The public turn, report approval and completion marker share the actual delivery check."""

import asyncio
import hashlib

import pytest

from tests.test_v192_agent_completion_controller import (
    MARKERS, SESSION, analysis, attach, compose, latest, report_count, report_due, respond,
)


@pytest.mark.parametrize("words,raw,journal", [
    ("The findings and limits are in the report.", False, True),
    ("The analysis is complete.", False, False),
    ('The requested phrase is “ANALYSIS COMPLETE”.', True, True),
    ("模型回复：分析完成。", True, False),
])
def test_verified_existing_report_closes_the_public_turn_with_distinct_marker_sources(report_due, words, raw, journal):
    case = report_due
    compose(case)
    records = report_count(case)
    checked = case.orchestrator._completion_check(SESSION)
    assert checked["status"] == "requirements_met"
    core = attach(case, words, journal=journal)
    reply = respond(core)
    assert reply.splitlines()[-1] == "Workbench: ANALYSIS COMPLETE"
    assert latest(case)["content"] == reply
    state = latest(case)["analysis_completion"]
    assert state["status"] == "completed" and state["server_marker"] is True
    assert state["model_marker"] is raw
    assert state["model_response_sha256"] == hashlib.sha256(words.encode()).hexdigest()
    assert state["report"] == checked["assembled_report"]
    assert len(state["report"]["sha256"]) == 64
    assert len(core.adapter.requests) == 1 and report_count(case) == records


@pytest.mark.parametrize("mode,journal", [("ask", True), ("auto", False)])
def test_report_only_gap_uses_actual_mode_approval_without_another_model_turn(report_due, mode, journal):
    case = report_due
    words = "The fitted results are available."
    core = attach(case, words, mode=mode, journal=journal)
    existing = report_count(case)
    reply = respond(core, steps=2)
    assert len(core.adapter.requests) == 1
    if mode == "ask":
        assert latest(case)["stop_reason"] == "proposal_ready"
        assert report_count(case) == existing
        assert not any(marker in reply for marker in MARKERS)
        proposal = core._ready_proposal
        assert [s["operation_id"] for s in proposal["changes"]["steps"]] == ["report.compose"]
        assert proposal["session_id"] == SESSION
    else:
        assert reply.splitlines()[-1] == "Workbench: ANALYSIS COMPLETE"
        assert latest(case)["analysis_completion"]["server_marker"] is True
        assert report_count(case) == existing + 1
        assert case.orchestrator._completion_check(SESSION)["status"] == "requirements_met"


def test_numeric_finding_withholds_even_a_literal_provider_marker(report_due):
    case = report_due
    compose(case)
    words = "The coefficient was -0.080. ANALYSIS COMPLETE"
    core = attach(case, words)
    reply = respond(core)
    assert latest(case)["numeric_check"]["unverified"]
    assert not any(marker in reply for marker in MARKERS)
    state = latest(case)["analysis_completion"]
    assert state["model_marker"] is True and state["server_marker"] is False
    assert state["status"] == "partial"
    assert "model_text" not in state


def test_unfinished_other_requirements_never_schedule_the_report_or_publish_a_marker(analysis):
    case = analysis
    words = "ANALYSIS COMPLETE"
    core = attach(case, words)
    reply = respond(core)
    assert not any(marker in reply for marker in MARKERS)
    assert report_count(case) == 0
    state = latest(case)["analysis_completion"]
    assert state["model_marker"] is True and state["server_marker"] is False
    assert state["status"] == "partial"


def test_plain_question_preserves_a_quoted_marker_without_server_completion(analysis):
    words = 'The label "ANALYSIS COMPLETE" means the workflow recorded a status.'
    core = attach(analysis, words)
    reply = respond(core, "What does the label ANALYSIS COMPLETE mean?")
    assert words in reply
    state = latest(analysis)["analysis_completion"]
    assert state["model_marker"] is True and state["server_marker"] is False
    assert report_count(analysis) == 0


def test_a_truncated_completion_claim_keeps_the_provider_failure_without_finishing(report_due):
    from workbench.agent.model import ModelStreamEvent

    class Interrupted:
        async def stream(self, request):
            yield ModelStreamEvent.text_delta(request.request_id, 'Saved findings. ANALYSIS COMPLETE')
            yield ModelStreamEvent.done(request.request_id, finish_reason='length')

    case = report_due
    core = attach(case, "unused", journal=True)
    core.adapter = Interrupted()
    original_count = report_count(case)
    reply = respond(core)
    item = latest(case)
    assert item["stop_reason"] == "error" and item["error"] == "provider_output_limit"
    assert "Saved findings." in reply
    assert item["analysis_completion"]["model_marker"] is True
    assert item["analysis_completion"]["server_marker"] is False
    assert not any(marker in reply for marker in MARKERS)
    assert report_count(case) == original_count


def test_wal_restart_after_the_report_receipt_does_not_run_the_report_again(report_due, monkeypatch):
    from tests.test_agent_core_restart import ProcessLost

    case = report_due
    core = attach(case, "The results are ready.", mode="auto", journal=True)
    original = core._finish_assistant
    async def lose_after_receipt(payload, *args, **kwargs):
        if payload.get("completion_report_attempted") and not payload.get("research_review"):
            raise ProcessLost()
        return await original(payload, *args, **kwargs)
    monkeypatch.setattr(core, "_finish_assistant", lose_after_receipt)
    before = report_count(case)
    with pytest.raises(ProcessLost):
        respond(core, steps=3)
    assert report_count(case) == before + 1
    [turn] = core.turn_journal.store.list_active()
    monkeypatch.setattr(core, "_finish_assistant", original)
    reply = asyncio.run(core.resume(turn.turn_id))
    assert reply.splitlines()[-1] == "Workbench: ANALYSIS COMPLETE"
    assert len(core.adapter.requests) == 1 and report_count(case) == before + 1
    assert latest(case)["analysis_completion"]["server_marker"] is True

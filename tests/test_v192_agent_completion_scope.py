"""A retained report can advance only the analysis request that owns its delivery check."""

import asyncio

import pytest

from tests.test_v192_agent_completion_controller import (
    CONTINUE, MARKERS, SESSION, analysis, attach, compose, latest, report_count, report_due,
)
from workbench.agent.core import AgentRunBudget


def legacy_check(case, monkeypatch):
    """Retain real registered artifacts and the pre-request-binding format used in older sessions."""
    current = case.orchestrator._completion_check

    def read(session_id, *, suggest=False):
        result = current(session_id, suggest=suggest)
        result.pop("analysis_request_sha256", None)
        return result

    monkeypatch.setattr(case.orchestrator, "_completion_check", read)
    return read(SESSION)


@pytest.mark.parametrize("question", ["What does this standard error mean?", "", None, CONTINUE])
def test_a_registered_report_without_bound_request_cannot_close_a_new_command(report_due, monkeypatch, question):
    case = report_due
    compose(case)
    check = legacy_check(case, monkeypatch)
    assert check["status"] == "requirements_met" and check["assembled_report"]["sha256"]
    core = attach(case, "Saved results.")
    core._user_text = question
    payload = {"stop_reason": "stop", "content": "Saved results.", "completion_check": check}
    core._prepare_completion_candidate(payload, model_text="Saved results.")
    assert payload["analysis_completion"]["server_marker"] is False
    assert payload["analysis_completion"]["status"] == "out_of_scope"
    assert not payload.get("completion_report_pending")


@pytest.mark.parametrize("question", ["What does this standard error mean?", "", None])
def test_report_only_legacy_check_cannot_request_assembly_without_a_bound_command(report_due, monkeypatch, question):
    case = report_due
    check = legacy_check(case, monkeypatch)
    assert check["compose_report"]["operation_id"] == "report.compose"
    core = attach(case, "Available results.", mode="auto")
    core._user_text = question
    payload = {"stop_reason": "stop", "content": "Available results.", "completion_check": check}
    core._prepare_completion_candidate(payload, model_text="Available results.")
    assert not payload.get("completion_report_pending")
    assert payload["analysis_completion"]["status"] == "out_of_scope"


async def interrupt_after_candidate(core, question, payload, *, terminal):
    # Create a genuine WAL and TurnStore lease. The retained response is deliberately
    # written in the older format so AgentCore.resume exercises real checkpoint recovery.
    journal = core.turn_journal
    with journal.ownership():
        core._begin(AgentRunBudget(max_steps=3, timeout_s=60))
        try:
            core._user_text = question
            journal.start(core, question, continuation=False)
            journal.append_user(core, question)
            core._steps_used = 1
            payload = {**payload, "role": "assistant", "stop_reason": "stop", "command_id": core._active_command_id}
            journal.assistant(core, payload, request_id="interrupted-report", context_fingerprint="prior-context")
            if terminal:
                journal.save(core, "terminal", response=payload["content"], final_status=None)
            journal.interrupted(core)
            return journal.record.turn_id
        finally:
            core._end()


@pytest.mark.parametrize("terminal", [False, True])
def test_restoring_an_older_complete_flag_rechecks_request_even_if_artifacts_are_unchanged(
        report_due, monkeypatch, terminal):
    case = report_due
    compose(case)
    old = legacy_check(case, monkeypatch)
    core = attach(case, "unused", journal=True)
    before = report_count(case)
    turn_id = asyncio.run(interrupt_after_candidate(core, "Explain a standard error.", {
        "content": "Saved results.\n\nWorkbench: ANALYSIS COMPLETE", "completion_check": old,
        "analysis_completion": {"status": "completed", "server_marker": True, "model_marker": False},
    }, terminal=terminal))
    if not terminal:
        # Even when the entire old-style check still compares equal.
        core.completion_check = lambda: old
    reply = asyncio.run(core.resume(turn_id))
    assert "Saved results." in reply
    assert not any(marker in reply for marker in MARKERS)
    assert latest(case)["analysis_completion"]["server_marker"] is False
    assert not core.adapter.requests and report_count(case) == before


def test_restoring_an_unbound_report_intent_neither_proposes_nor_executes(report_due, monkeypatch):
    case = report_due
    old = legacy_check(case, monkeypatch)
    core = attach(case, "unused", mode="auto", journal=True)
    before_records = report_count(case)
    before_cards = len(case.orchestrator.proposal_store.latest_revisions_for_session(SESSION))
    turn_id = asyncio.run(interrupt_after_candidate(core, "Explain a standard error.", {
        "content": "Saved results.", "completion_check": old, "completion_report_pending": True,
        "analysis_completion": {"status": "partial", "server_marker": False, "model_marker": False},
    }, terminal=False))
    reply = asyncio.run(core.resume(turn_id))
    assert not any(marker in reply for marker in MARKERS)
    assert not [entry for entry in case.repository.get_branch(SESSION) if entry.payload.get("source") == "workbench_completion"]
    assert report_count(case) == before_records
    assert len(case.orchestrator.proposal_store.latest_revisions_for_session(SESSION)) == before_cards
    assert not core.adapter.requests


@pytest.mark.parametrize("sources,text,expected", [
    (None, "continue", False), ([], "Continue the analysis", False),
    (["unverified"], "Continue the analysis", False),
    (["a" * 64], None, False), (["a" * 64], "    ", False),
    (["a" * 64], "How do I finish the analysis?", False),
    (["a" * 64], "Continue the analysis, but only explain the variance.", False),
    (["a" * 64], "Complete the full analysis of an unrelated population.", False),
    (["a" * 64], "继续分析另一个数据集。", False),
    (["a" * 64], "Continue the analysis", True),
    (["a" * 64], 'Please continue and finish the analysis. When everything is done, reply "ANALYSIS COMPLETE" with a final summary.', True),
    (["a" * 64], "请继续，把这项分析做完。全部完成后，请回复「分析完成」并给出最终总结。", True),
])
def test_completion_currency_needs_a_bound_request_and_an_original_or_continuation(sources, text, expected):
    from workbench.agent.completion_status import applies_to_request
    assert applies_to_request({"analysis_request_sha256": sources}, text) is expected


def test_a_continuation_does_not_bridge_different_requests_at_a_report_or_review_boundary():
    from workbench.agent.completion_status import same_delivery_request

    first, second = {"analysis_request_sha256": ["a" * 64]}, {"analysis_request_sha256": ["b" * 64]}
    assert not same_delivery_request(first, second, CONTINUE)
    assert same_delivery_request(first, first, CONTINUE)


@pytest.mark.parametrize("report_exists", [True, False])
def test_a_later_user_cannot_take_ownership_of_an_unbound_persisted_legacy_plan(report_due, report_exists):
    import json
    from tests.test_v192_agent_completion_controller import Answer
    from workbench.agent.chains import ChainStore
    from workbench.agent.core import AgentCore

    case = report_due
    if report_exists:
        compose(case)
    stored = case.orchestrator.plan_store.current(SESSION).to_dict()
    # This older session retains the plan, real source, and the registered fit.
    # Its initial plan row did not have a causally attributable user request.
    legacy = {key: value for key, value in stored.items() if key not in {"task_requirements", "delivery_request_sha256"}}
    old_session = "restored-legacy-plan"
    case.repository.create_session(old_session, chain_id="legacy-chain", role="chain")
    ChainStore(case.repository.root).create_root(chain_id="legacy-chain", run_family_id="family",
        active_head_run_id=case.run_id, agent_session_id=old_session)
    (case.repository.root / "plans" / (old_session + ".jsonl")).write_text(json.dumps(legacy) + "\n")
    case.orchestrator.execution_mode = "auto"
    core = AgentCore(case.repository, case.orchestrator.events, Answer("Saved results."), session_id=old_session)
    case.orchestrator.register_chain("legacy-chain", old_session, core)
    new_question = "Explain a standard error." if report_exists else "Estimate a full analysis of another population."
    case.repository.append(old_session, "message", {"role": "user", "content": new_question})
    check = core.completion_check()
    if report_exists:
        assert check["status"] == "requirements_met" and check["assembled_report"]["sha256"]
    else:
        assert check["compose_report"]["operation_id"] == "report.compose"
    for text in [new_question, CONTINUE]:
        core._user_text = text
        payload = {"content": "Saved results.", "stop_reason": "stop", "completion_check": check}
        core._prepare_completion_candidate(payload, model_text="Saved results.")
        assert payload["analysis_completion"]["status"] == "out_of_scope"
        assert not payload["analysis_completion"]["server_marker"] and not payload.get("completion_report_pending")


def test_retained_review_cannot_republish_an_old_server_line_for_another_request():
    from workbench.agent.research_review import _publication

    report = {"run_id": "r", "artifact_id": "report", "sha256": "c" * 64}
    first = {"status": "requirements_met", "missing": [], "assembled_report": report,
             "analysis_request_sha256": ["a" * 64]}
    current = {**first, "analysis_request_sha256": ["b" * 64]}
    words = 'The example is "ANALYSIS COMPLETE".'
    payload = {"content": words + "\n\nWorkbench: ANALYSIS COMPLETE", "stop_reason": "stop",
        "completion_check": first, "analysis_completion": {"status": "completed", "server_marker": True,
        "model_marker": True}}
    result = {"candidate_entry_id": "e", "verdict": "unverified", "findings": [],
              "reason": "invalid_reviewer_response", "completion_check": current}
    reviewed = _publication(payload, result, language="en", mode="auto", review_count=1, remaining=0)
    assert reviewed["analysis_completion"]["status"] == "out_of_scope"
    assert not reviewed["analysis_completion"]["server_marker"]
    assert words in reviewed["content"] and "Workbench: ANALYSIS COMPLETE" not in reviewed["content"]
    assert "the completion stands" not in reviewed["content"]


def test_old_plan_migration_takes_only_the_first_row_of_the_same_question(analysis):
    import json
    from workbench.agent.plans import PlanStore
    from workbench.agent.task_requirements import RequirementBinder
    from workbench.canonical import sha256_canonical

    case = analysis
    path = case.repository.root / "plans" / (SESSION + ".jsonl")
    initial = case.orchestrator.plan_store.current(SESSION).to_dict()
    binder = RequirementBinder(case.repository)
    initial["task_requirements"] = binder.bind(SESSION, None)
    source = initial["task_requirements"]["latest_request"]["sha256"]
    case.repository.append(SESSION, "message", {"role": "user", "content": "Estimate a full analysis of a different dataset."})
    later = {**initial, "version": 2, "task_requirements": binder.bind(SESSION, initial["task_requirements"])}
    assert later["task_requirements"]["latest_request"]["sha256"] != source
    path.write_text("".join(json.dumps(row) + "\n" for row in (initial, later)))
    store = PlanStore(case.repository.root)
    assert store.current(SESSION).delivery_request_sha256 == source
    check = case.orchestrator._completion_check(SESSION)
    assert check["analysis_request_sha256"] == [source]
    assert sha256_canonical(later["question"]) not in check["analysis_request_sha256"]

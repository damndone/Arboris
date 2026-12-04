"""Real registered products, approvals and the completion controller, independent of provider dispatch."""

import asyncio

import pytest

from tests.test_agent_completion_request_refs import analysis, inspect, run_ref
from workbench.agent.model import ModelStreamEvent
from workbench.agent.operation_outcome import outcome_extras
from workbench.agent.turn_journal import TurnJournal
from workbench.agent.turn_store import TurnStore


SESSION = "chain-session"
CONTINUE = "Continue the analysis"
MARKERS = ("分析完成", "ANALYSIS COMPLETE")


class Answer:
    def __init__(self, text):
        self.text = text
        self.requests = []

    async def stream(self, request):
        self.requests.append(request)
        yield ModelStreamEvent.text_delta(request.request_id, self.text)
        yield ModelStreamEvent.done(request.request_id)


@pytest.fixture
def report_due(analysis):
    case = analysis
    [ref] = inspect(case)["operation_requests"]
    assert ref["kind"] == "sensitivity"
    pending = run_ref(case, ref["request_ref"])
    proposal = case.orchestrator.proposal_store.latest_revision(pending.output["proposal"]["proposal_id"])
    fit = asyncio.run(case.runner(proposal, "user"))
    assert fit.status == "completed"
    outcome_extras(case.project, SESSION, fit)
    assert case.orchestrator._completion_check(SESSION)["missing"] == ["report:registered_nonempty"]
    return case


def attach(case, words, *, mode="ask", journal=False):
    case.orchestrator.execution_mode = mode
    _, core = case.orchestrator._chain("chain-a")
    core.adapter = Answer(words)
    if journal:
        core.turn_journal = TurnJournal(TurnStore(case.project), case.repository,
            session_id=SESSION, execution_mode=mode)
    return core


def compose(case):
    [ref] = inspect(case, invocation="report-inspection")["operation_requests"]
    assert ref["kind"] == "report"
    result = run_ref(case, ref["request_ref"], call_id="report-execution")
    assert result.ok, result
    if result.output.get("requires_confirmation"):
        proposal = case.orchestrator.proposal_store.latest_revision(result.output["proposal"]["proposal_id"])
        assert asyncio.run(case.runner(proposal, "user")).status == "completed"
    else:
        assert result.output["executed"], result.output


def respond(core, text=CONTINUE, *, steps=1):
    return asyncio.run(core.prompt(text, budget={"max_steps": steps, "timeout_s": 60}))


def latest(case):
    return next(entry.payload for entry in reversed(case.repository.get_branch(SESSION))
        if entry.entry_type == "message" and entry.payload.get("role") == "assistant")


def report_count(case):
    return len([record for record in case.orchestrator.operation_store.list_records()
        if record.workflow_step_id is None])


def test_candidate_controller_preserves_checked_evidence_and_withholds_a_narrow_followup(report_due):
    case = report_due
    compose(case)
    core = attach(case, "The analysis is complete.")
    checked = case.orchestrator._completion_check(SESSION)
    for question, expected in [(CONTINUE, "completed"), ("Explain this standard error.", "out_of_scope"),
                               ("Stop the analysis.", "out_of_scope")]:
        core._user_text = question
        payload = {"content": "The analysis is complete.", "stop_reason": "stop", "completion_check": checked}
        core._prepare_completion_candidate(payload, model_text='The model wrote “ANALYSIS COMPLETE”.')
        state = payload["analysis_completion"]
        assert state["status"] == expected and state["model_marker"] is True
        assert state["server_marker"] is (expected == "completed")
        assert state["report"] == checked["assembled_report"]


@pytest.mark.parametrize("mode,scope,expected", [
    ("ask", "grant", "awaiting_approval"), ("auto", "approved", "completed"),
    ("auto", "out_of_plan_grant", "awaiting_approval"), ("auto", "project_deny", "partial"),
])
def test_report_controller_uses_the_real_scoped_tools_and_original_permissions(report_due, mode, scope, expected):
    from dataclasses import replace
    from workbench.agent.core import AgentRunBudget
    from workbench.agent.permissions import Grants, PermissionClass, Rule, Rules

    case = report_due
    orch = case.orchestrator
    core = attach(case, "The results are ready.", mode=mode)
    if scope.endswith("grant"):
        orch.session_grants = Grants(frozenset({Rule(PermissionClass.DERIVE, "report.compose")}))
    if scope == "out_of_plan_grant":
        orch.plan_store.update(SESSION, lambda plan: replace(plan, steps=plan.steps[:-1]))
    if scope == "project_deny":
        orch.permission_rules = Rules(deny=(Rule(PermissionClass.DERIVE, "report.compose"),))
    before = report_count(case)

    async def process_candidate():
        core._begin(AgentRunBudget(max_steps=3, timeout_s=60))
        try:
            core._steps_used = 1
            core._user_text = CONTINUE
            check = core.completion_check()
            payload = {"role": "assistant", "content": "The fitted results are ready.",
                       "stop_reason": "stop", "completion_check": check, "command_id": core._active_command_id}
            core._prepare_completion_candidate(payload, model_text="The fitted results are ready.")
            assert payload.get("completion_report_pending") is True
            entry = core.repository.append(SESSION, "message", payload)
            return await core._finish_assistant(payload, entry, request_id="component-inspection",
                context_fingerprint="component", tool_context=None, completion_checked=True)
        finally:
            core._end()

    reply = asyncio.run(process_candidate())
    state = latest(case)["analysis_completion"]
    assert state["status"] == expected
    assert state["server_marker"] is (expected == "completed") and state["model_marker"] is False
    assert core.adapter.requests == []
    assert report_count(case) == before + int(expected == "completed")
    if expected == "completed":
        assert reply.splitlines()[-1] == "Workbench: ANALYSIS COMPLETE"
        records = [record for record in orch.operation_store.list_records() if record.workflow_step_id is None]
        report = next(record for record in records if record.changes["steps"][0]["operation_id"] == "report.compose")
        assert report.actor_type == "approved_plan"
    else:
        assert not any(marker in reply for marker in MARKERS)


@pytest.mark.parametrize("words", [
    'The label "ANALYSIS COMPLETE" is a dataset category.',
    'The method named `ANALYSIS COMPLETE` is a string in the import.',
    '这里的“分析完成”是报告中的字段值。',
    'I would not call this analysis complete.',
    'This is not ANALYSIS COMPLETE.',
])
def test_literal_mentions_and_negations_keep_the_original_words_when_no_analysis_is_complete(words):
    from workbench.agent.completion import qualify_protocol_markers
    from workbench.agent.completion_status import decide, model_marker_evidence

    check = {"status": "partial", "missing": ["completion_contract:select_playbooks_and_source"]}
    payload = {"stop_reason": "stop", "content": qualify_protocol_markers(words, "delivery status unverified"),
               "completion_check": check, "analysis_completion": model_marker_evidence(words)}
    decide(payload, "en", current_request=False)
    assert payload["content"] == words
    assert payload["analysis_completion"]["server_marker"] is False
    assert payload["analysis_completion"]["model_marker"] == any(marker in words for marker in MARKERS)

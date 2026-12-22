"""Completion recovery resumes on any request to finish the analysis and gives the gate's next step."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from workbench.agent.recovery import prepare_completion_recovery
from workbench.agent.session import JsonlSessionRepository
from workbench.canonical import sha256_canonical
from workbench.agent.delivery import _outstanding_step

ORIGINAL = "请完整分析密度与租金的关系。"
COMPOSE = {"operation_id": "report.compose", "spec": {"result_refs": [
    {"run_id": "r1", "artifact_id": "ols_1", "role": "primary"}]}}


def _core(tmp_path, question):
    repo = JsonlSessionRepository(tmp_path / "workbench")
    repo.create_session("s1", role="chain", chain_id="c1")
    entry = repo.append("s1", "message", {"role": "assistant", "content": "分析完成"})
    core = SimpleNamespace(_user_text=question, repository=repo, session_id="s1",
                           _active_command_id="cmd-1", _has_step_left=lambda: True)
    payload = {"stop_reason": "stop", "tool_calls": None, "completion_check": {
        "status": "partial", "recovery_action": "inspect_and_repair", "missing": ["report:registered_nonempty"],
        "recovery_question_sha256": sha256_canonical(ORIGINAL), "compose_report": COMPOSE,
        "next_step": "No report covers the bound results yet. Propose compose_report exactly as given."}}
    return core, payload, entry


@pytest.mark.parametrize("question, resumes", [
    ("请继续，把这项分析做完。全部完成后，请回复「分析完成」并给出最终总结。", True),
    ('Please continue and finish the analysis. When everything is done, reply "ANALYSIS COMPLETE".', True),
    (ORIGINAL, True),
    ("继续，但只告诉我系数", False),
    ("教育的系数是多少？", False),
    ("请停止分析", False),
])
def test_recovery_resumes_on_finishing_requests_only(tmp_path, question, resumes):
    core, payload, entry = _core(tmp_path, question)
    assert prepare_completion_recovery(core, payload, entry) is resumes


def test_recovery_note_carries_the_gates_next_step(tmp_path):
    core, payload, entry = _core(tmp_path, ORIGINAL)
    assert prepare_completion_recovery(core, payload, entry)
    note = next(e for e in core.repository.get_branch("s1")
                if e.payload.get("message_type") == "completion_recovery").payload["content"]
    assert "Propose compose_report exactly as given" in note
    assert '"operation_id": "report.compose"' in note


OLS_GAP = ["ols:diagnostics:computed_and_model_bound", "report:registered_nonempty"]


def recoveries(core):
    return [e.payload for e in core.repository.get_branch(core.session_id)
            if e.payload.get("message_type") == "completion_recovery"]


def answer(core, text):
    return core.repository.append(core.session_id, "message", {"role": "assistant", "content": text})


def test_an_identical_gap_is_sent_back_once_across_commands(tmp_path):
    """The delivery gate names each outstanding repair and sends one gap back once per analysis request.
    
    dev18 dirty_data (2026-12-13): six identical recoveries over three nudges said only "Resolve the outstanding analysis
    requirements" while the bound diagnostic of the clustered primary held no Breusch-Pagan or Cook's result, and each
    carried an IV Anderson-Rubin instruction for an OLS analysis.
    """
    core, payload, entry = _core(tmp_path, "请继续，把这项分析做完。")
    payload["completion_check"]["missing"] = list(OLS_GAP)
    assert prepare_completion_recovery(core, payload, entry)
    core._active_command_id = "cmd-2"
    assert prepare_completion_recovery(core, payload, answer(core, "分析完成")) is False
    payload["completion_check"]["missing"] = list(reversed(OLS_GAP))
    assert prepare_completion_recovery(core, payload, answer(core, "分析完成")) is False
    assert len(recoveries(core)) == 1


def test_a_changed_gap_is_sent_back_again(tmp_path):
    core, payload, entry = _core(tmp_path, "请继续，把这项分析做完。")
    payload["completion_check"]["missing"] = list(OLS_GAP)
    assert prepare_completion_recovery(core, payload, entry)
    payload["completion_check"]["missing"] = ["report:registered_nonempty"]
    assert prepare_completion_recovery(core, payload, answer(core, "分析完成"))
    assert len(recoveries(core)) == 2


def test_the_anderson_rubin_instruction_appears_only_for_an_iv_gap(tmp_path):
    for missing, expected in ((OLS_GAP, False), (["iv:diagnostics:ar_unavailable"], True)):
        core, payload, entry = _core(tmp_path / missing[0].replace(":", "_"), "请继续，把这项分析做完。")
        payload["completion_check"]["missing"] = list(missing)
        assert prepare_completion_recovery(core, payload, entry)
        text = recoveries(core)[0]["content"]
        assert ("iv.ar_confidence" in text) is expected and ("AR evidence" in text) is expected


def test_the_next_step_names_the_repairs_and_an_uncovering_report():
    action = "No bound diagnostic holds a Breusch-Pagan test and Cook's distance computed on the primary model ols_1."
    result = {"repair_steps": [{"reason": "diagnostics_not_computed_on_primary", "action": action}],
              "dropped_references": [{"report": {"run_id": "r", "artifact_id": "report_html"},
                                      "does_not_cover": [{"run_id": "r", "artifact_id": "ols_1"}]}]}
    step = _outstanding_step(result, OLS_GAP)
    assert step.startswith(action) and "report_html does not cover the selected evidence" in step


def test_without_a_repair_the_next_step_lists_the_requirements_and_where_to_read_them():
    step = _outstanding_step({}, ("panel:sensitivity:x", "report:result_sources"))
    assert "panel:sensitivity:x" in step and "report:result_sources" not in step and "inspect_analysis_completion" in step


def _held(tmp_path, question="请继续，把这项分析做完。"):
    from workbench.canonical import sha256_canonical
    from tests.test_agent_completion_recovery_wording import ORIGINAL

    core, payload, entry = _core(tmp_path, question)
    payload["completion_check"] = {"status": "requirements_met", "missing": [],
                                   "analysis_request_sha256": [sha256_canonical(ORIGINAL)]}
    payload["numeric_check"] = {"unverified": [{"kind": "number", "text": "+15.6", "closest": ["16", "18"]}]}
    return core, payload, entry


def test_a_reply_held_only_by_an_unsupported_number_is_told_that_number_once(tmp_path):
    from workbench.agent.recovery import prepare_numeric_hold_recovery

    core, payload, entry = _held(tmp_path)
    assert prepare_completion_recovery(core, payload, entry) is False
    assert prepare_numeric_hold_recovery(core, payload, entry)
    text = recoveries(core)[0]["content"]
    assert "+15.6 (closest computed: 16, 18)" in text and "calculate" in text
    core._active_command_id = "cmd-2"
    assert prepare_numeric_hold_recovery(core, payload, answer(core, "分析完成")) is False
    payload["numeric_check"]["unverified"][0]["text"] = "+15.7"
    assert prepare_numeric_hold_recovery(core, payload, answer(core, "分析完成"))
    assert len(recoveries(core)) == 2


def test_an_unmet_requirement_or_a_narrowed_request_is_not_a_numeric_hold(tmp_path):
    from workbench.agent.recovery import prepare_numeric_hold_recovery

    core, payload, entry = _held(tmp_path / "a")
    payload["completion_check"]["missing"] = ["report:registered_nonempty"]
    assert prepare_numeric_hold_recovery(core, payload, entry) is False
    core, payload, entry = _held(tmp_path / "b", "继续，但只告诉我系数")
    assert prepare_numeric_hold_recovery(core, payload, entry) is False


def test_the_persons_own_request_resumes_a_plan_that_restates_it(tmp_path):
    from workbench.canonical import sha256_canonical

    question = "收入越高的人越可能拥有住房吗？请完整分析。"
    core, payload, entry = _core(tmp_path, question)
    payload["completion_check"]["recovery_question_sha256"] = sha256_canonical("收入与住房拥有的关系")
    payload["completion_check"]["analysis_request_sha256"] = [sha256_canonical(question)]
    assert prepare_completion_recovery(core, payload, entry)
    core, payload, entry = _core(tmp_path / "other", "教育的系数是多少？")
    payload["completion_check"]["analysis_request_sha256"] = [sha256_canonical(question)]
    assert prepare_completion_recovery(core, payload, entry) is False

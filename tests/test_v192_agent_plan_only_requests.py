"""A request to save a plan and run nothing ends when the plan is saved.

Live acceptance C1 (2026-12-25): the reply had saved the requested one-step plan and run nothing. The delivery check
found an older fit in the project, reported the analysis as partial, and asked for sensitivity fits, an influence
comparison and a report, so the saved plan was rewritten to four steps nobody had asked for.
"""
import pytest

from tests.test_agent_completion_recovery_wording import ORIGINAL, _core, recoveries
from workbench.agent.completion import enforce_request_scope, holds_execution, verification_view
from workbench.agent.completion_status import report_only
from workbench.agent.delivery_gap import delivery_gap
from workbench.agent.recovery import prepare_completion_recovery
from workbench.canonical import sha256_canonical

HELD = "在我现在选中的这个模型里加上 year，先存成计划，不要执行。"


@pytest.mark.parametrize("text", [
    HELD, "只写计划，不执行", "先做个计划", "先别跑，给我看看步骤", "仅保存一份分析计划。", "先存成计划，不要执行，等我确认后再执行。",
    "把 bonus 对 training 的回归存成计划。", "把这个比较保存成一份分析计划", "Save this regression as a plan.",
    "Save it as a plan and do not run it.", "Just draft a plan.", "Write the steps without running anything.",
])
def test_a_request_that_holds_execution_is_recognised(text):
    assert holds_execution(text)


@pytest.mark.parametrize("text", [
    ORIGINAL, "按计划执行。", "先制定计划，再执行分析并写报告。", "先做个计划，然后完成分析。", "不要执行删除操作，其他照做。",
    "完成分析并把步骤存成计划。", "把这个回归存成计划，然后执行。", "Fit the model and save it as a plan.",
    "Save this regression as a plan, then run it.", "存成计划的那个模型结果是什么？", "只做计划里的第一步", "不要跑 logit，用 OLS 完成分析", "这个模型运行了吗？", "用户说“不要执行”是什么意思？", "", None,
    "Make a plan and then run it.", "Do not run the logit; complete the analysis with OLS.", "Finish the analysis.",
])
def test_other_requests_are_not_held(text):
    assert not holds_execution(text)


def _checked(tmp_path, question):
    core, payload, entry = _core(tmp_path, question)
    check = payload["completion_check"]
    check["recovery_question_sha256"] = sha256_canonical(question)
    check["sensitivity_options"] = [{"label": "without training"}]
    payload["completion_check"] = enforce_request_scope(check, question)
    return core, payload, entry


def test_a_saved_plan_is_not_sent_back_for_more_work(tmp_path):
    core, payload, entry = _checked(tmp_path, HELD)
    check = payload["completion_check"]
    assert prepare_completion_recovery(core, payload, entry) is False and recoveries(core) == []
    assert not report_only(check) and "sensitivity_options" not in check
    assert check["status"] == "partial" and check["missing"] == ["report:registered_nonempty"]


def test_the_next_request_does_not_inherit_the_unasked_work(tmp_path):
    _, payload, _ = _checked(tmp_path, HELD)
    reply = {"role": "assistant", "content": "计划已保存，尚未执行。"}
    assert delivery_gap(reply, {**reply, "completion_check": payload["completion_check"]}) is None


def test_an_analysis_request_is_still_sent_back(tmp_path):
    core, payload, entry = _checked(tmp_path, ORIGINAL)
    assert prepare_completion_recovery(core, payload, entry) and len(recoveries(core)) == 1
    assert payload["completion_check"]["sensitivity_options"]


def test_a_saved_plan_shows_no_unverified_results_unless_it_claims_completion(tmp_path):
    check = _checked(tmp_path, HELD)[1]["completion_check"]
    assert verification_view(check) is None
    assert verification_view(check, claimed=True)["status"] == "unverified"

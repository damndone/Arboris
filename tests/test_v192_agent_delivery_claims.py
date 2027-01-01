"""Verification accompanies delivery claims and identifies missing or stale evidence."""

import pytest

from workbench.agent.completion import claims_completion, qualify_protocol_markers, verification_view


@pytest.mark.parametrize('content', [
    '所有要求的分析步骤已执行完毕，报告已生成。',
    '报告已保存到主模型运行 (20261206_173916_477320_41785816) 的 revision 2。',
    '工作流报告已输出（`report_html`）。',
    '报告文件已生成，包含全部关键结果。',
    '完整报告已生成（HTML/PDF/XLSX），关联 artifact：`workflow_report_workflow_oprec_a54a71d1`。',
    'A full HTML report has been generated (workflow_oprec_93bd8ffa68eb11a1fce35e66).',
    'The deliverable was saved.',
])
def test_a_report_announcement_is_a_delivery_claim(content):
    assert claims_completion(content)


@pytest.mark.parametrize('content', [
    'The report is generated from the step results, so read those results instead.',
    'Now let me check if the report was generated and get its content.',
    '检查报告是否已生成。',
    '',
])
def test_prose_about_a_report_is_not_a_delivery_claim(content):
    assert not claims_completion(content)


def test_the_analysis_wording_still_claims():
    assert claims_completion('分析已完成。')


def _check(status, missing, count=0):
    return {"status": status, "missing": missing, "verified_artifact_count": count}


def test_verified_check_counts_saved_results():
    assert verification_view(_check("requirements_met", [], 3)) == {
        "status": "verified", "unverified": [], "verified_results": 3}


def test_bookkeeping_alone_shows_nothing_to_the_person():
    assert verification_view(_check("partial", ["completion_contract:select_playbooks_and_source"])) is None


def test_an_unverified_completion_claim_always_carries_its_reasons():
    view = verification_view(_check("partial", ["completion_contract:select_playbooks_and_source"]), claimed=True)
    assert view["status"] == "unverified" and len(view["unverified"]) == 1


def test_a_missing_plan_says_only_that_completeness_was_not_checked():
    from workbench.agent.completion import partial_notice
    check = _check("partial", ["completion_contract:select_playbooks_and_source"])
    assert verification_view(check, claimed=True)["unverified"] == [
        "No analysis plan is saved, so completeness was not checked."]
    assert "没有保存分析计划，因此未核对分析是否完整。" in partial_notice(check, "zh")
    assert "数据来源" not in partial_notice(check, "zh").split("**下一步：**")[0]


def test_unbound_estimand_is_described_as_not_verified_not_as_not_estimated():
    view = verification_view(_check("partial", ["completion_contract:select_playbooks_and_source",
                                                "target:requested_estimand_unbound"], 1))
    assert view["status"] == "unverified"
    assert view["unverified"] == [
        "The causal quantity you asked for is not tied to a verified estimate; a regression coefficient does not "
        "stand in for it."]


def test_changed_evidence_is_flagged_and_unknown_states_have_no_view():
    assert verification_view(_check("requirements_met", [], 1), evidence_changed=True)["evidence_changed"] is True
    assert verification_view(None) is None
    assert verification_view({"status": "not_required", "missing": []}) is None


def test_only_the_literal_protocol_markers_are_qualified():
    reply = "The analysis is complete. ANALYSIS COMPLETE\n分析完成，见上。"
    assert qualify_protocol_markers(reply, "delivery status unverified") == (
        "The analysis is complete. delivery status unverified\ndelivery status unverified，见上。")


def test_a_quoted_or_mentioned_marker_is_left_alone():
    words = 'The label "ANALYSIS COMPLETE" means the workflow recorded a status.'
    assert qualify_protocol_markers(words, "delivery status unverified") == words


def test_a_stopped_turn_leaves_its_gaps_to_the_verification_beside_the_reply():
    from types import SimpleNamespace

    from workbench.agent.core_parts.lifecycle import LifecycleMixin
    check = _check("partial", ["completion_contract:select_playbooks_and_source", "report:registered_nonempty"])
    core = SimpleNamespace(completion_check=lambda: dict(check), _user_text="请完成完整分析并生成报告。")
    result, notice, failure = LifecycleMixin._terminal_completion_notice(core)
    assert notice == "" and failure is None
    view = verification_view(result)
    assert view["status"] == "unverified" and view["unverified"]


def test_a_stopped_turn_says_in_the_reply_when_verification_itself_could_not_run():
    from types import SimpleNamespace

    from workbench.agent.core_parts.lifecycle import LifecycleMixin

    def broken():
        raise RuntimeError("offline")
    core = SimpleNamespace(completion_check=broken, _user_text="Please finish the analysis.")
    result, notice, failure = LifecycleMixin._terminal_completion_notice(core)
    assert result is None and failure["type"] == "RuntimeError" and "unverified" in notice


def test_a_stale_approved_answer_is_replaced_and_the_models_words_stay():
    from types import SimpleNamespace

    from workbench.agent.core_parts.finish import FinishMixin
    appended = []
    current = {"status": "requirements_met", "missing": [], "approved_result_answer": "Estimate: 2.0",
               "verified_manifest_sha256": "new"}
    core = SimpleNamespace(
        completion_check=lambda: dict(current), _user_text="What is the estimate?", session_id="s",
        _active_command_id="c", repository=SimpleNamespace(
            append_once=lambda *args, **kwargs: appended.append(args) or "entry"))
    payload = {"role": "assistant", "content": "Estimate: 1.0\n\nThe model's own explanation.", "stop_reason": "stop",
               "completion_check": {**current, "approved_result_answer": "Estimate: 1.0", "verified_manifest_sha256": "old"}}
    reviewed, _ = FinishMixin._recheck_completion(core, payload, None)
    assert reviewed["content"] == "Estimate: 2.0\n\nThe model's own explanation."
    assert appended

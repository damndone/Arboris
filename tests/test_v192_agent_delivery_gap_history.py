"""The model's history carries the delivery check behind each final reply (2026-12-06).

In the dev18 quantile task the Agent answered eight nudges with the same summary; each time the completion marker was
replaced and the person saw the missing items, but the model never did.
"""
from workbench.agent.delivery_gap import with_delivery_gap

CHECK = {"status": "partial", "missing": ["report:registered_nonempty", "outcome_family:sensitivity:distinct_point_estimation"],
         "next_step": "Propose a source-bound sensitivity fit before composing the report."}


def reply(check, **extra):
    payload = {"role": "assistant", "content": "分析已全部完成。", "completion_check": check, **extra}
    return with_delivery_gap({"role": "assistant", "content": payload["content"]}, payload)


def test_a_partial_final_reply_shows_what_is_missing_and_the_next_step():
    content = reply(CHECK)["content"]
    assert content.startswith("分析已全部完成。")
    assert "report:registered_nonempty" in content and "Next step: Propose a source-bound sensitivity fit" in content


def test_met_checks_tool_calls_and_user_messages_are_unchanged():
    assert reply({**CHECK, "status": "requirements_met", "missing": []})["content"] == "分析已全部完成。"
    assert reply(CHECK, tool_calls=[{"tool_id": "update_plan"}])["content"] == "分析已全部完成。"
    local = {"role": "assistant", "content": "Workbench showed the user the result locally."}
    assert with_delivery_gap(local, {"role": "assistant", "content": "分析已全部完成。", "completion_check": CHECK}) == local
    plain = {"role": "assistant", "content": "Please confirm the proposal."}
    assert "Workbench delivery check" in with_delivery_gap(plain, {**plain, "completion_check": CHECK})["content"]
    user = {"role": "user", "content": "继续"}
    assert with_delivery_gap(user, {**user, "completion_check": CHECK}) == user


def test_the_note_is_bounded():
    check = {**CHECK, "missing": [f"code:{i}" for i in range(40)], "next_step": "x" * 5000}
    content = reply(check)["content"]
    assert "code:11" in content and "code:12" not in content and len(content) < 1500


def test_a_final_summary_that_never_says_complete_still_carries_the_gap():
    """survival.open.1 (2026-12-07): two replies carried a partial check and a confident summary that never used a
    completion phrase ("报告已生成…", "结果稳健"), so the model was told nothing while the person saw the gap."""

    payload = {"role": "assistant", "content": "报告已生成（HTML/PDF/XLSX），可在 Workbench 查看。", "completion_check": CHECK}
    content = with_delivery_gap({"role": "assistant", "content": payload["content"]}, payload)["content"]
    assert "Workbench delivery check after this reply: partial." in content
    assert "report:registered_nonempty" in content

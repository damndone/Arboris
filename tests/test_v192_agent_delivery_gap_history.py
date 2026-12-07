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
    assert with_delivery_gap(plain, {**plain, "completion_check": CHECK}) == plain
    user = {"role": "user", "content": "继续"}
    assert with_delivery_gap(user, {**user, "completion_check": CHECK}) == user


def test_the_note_is_bounded():
    check = {**CHECK, "missing": [f"code:{i}" for i in range(40)], "next_step": "x" * 5000}
    content = reply(check)["content"]
    assert "code:11" in content and "code:12" not in content and len(content) < 1500

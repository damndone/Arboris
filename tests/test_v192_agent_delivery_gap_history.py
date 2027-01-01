"""The model's history carries the delivery check behind each final reply (2026-12-06).

In the dev18 quantile task the Agent answered eight nudges with the same summary; each time the completion marker was
replaced and the person saw the missing items, but the model never did.
"""
from workbench.agent.context import ContextBuilder
from workbench.agent.delivery_gap import NOTE_NAME, delivery_gap
from workbench.agent.session import JsonlSessionRepository

CHECK = {"status": "partial", "missing": ["report:registered_nonempty", "outcome_family:sensitivity:distinct_point_estimation"],
         "next_step": "Propose a source-bound sensitivity fit before composing the report."}


def reply(check, **extra):
    payload = {"role": "assistant", "content": "分析已全部完成。", "completion_check": check, **extra}
    return delivery_gap({"role": "assistant", "content": payload["content"]}, payload)


def test_a_partial_final_reply_is_followed_by_what_is_missing_and_the_next_step():
    note = reply(CHECK)
    assert note["role"] == "system" and note["name"] == NOTE_NAME
    content = note["content"]
    assert "report:registered_nonempty" in content and "Next step: Propose a source-bound sensitivity fit" in content


def test_met_checks_tool_calls_and_user_messages_get_no_note():
    assert reply({**CHECK, "status": "requirements_met", "missing": []}) is None
    assert reply(CHECK, tool_calls=[{"tool_id": "update_plan"}]) is None
    local = {"role": "assistant", "content": "Workbench showed the user the result locally."}
    assert delivery_gap(local, {"role": "assistant", "content": "分析已全部完成。", "completion_check": CHECK}) is None
    plain = {"role": "assistant", "content": "Please confirm the proposal."}
    assert "Workbench delivery check" in delivery_gap(plain, {**plain, "completion_check": CHECK})["content"]
    user = {"role": "user", "content": "继续"}
    assert delivery_gap(user, {**user, "completion_check": CHECK}) is None


def test_the_note_is_bounded():
    check = {**CHECK, "missing": [f"code:{i}" for i in range(40)], "next_step": "x" * 5000}
    content = reply(check)["content"]
    assert "code:11" in content and "code:12" not in content and len(content) < 1500


def test_a_final_summary_that_never_says_complete_still_carries_the_gap():
    """survival.open.1 (2026-12-07): two replies carried a partial check and a confident summary that never used a
    completion phrase ("报告已生成…", "结果稳健"), so the model was told nothing while the person saw the gap."""

    payload = {"role": "assistant", "content": "报告已生成（HTML/PDF/XLSX），可在 Workbench 查看。", "completion_check": CHECK}
    content = delivery_gap({"role": "assistant", "content": payload["content"]}, payload)["content"]
    assert "Workbench delivery check after the previous reply: partial." in content
    assert "report:registered_nonempty" in content


def test_the_history_keeps_the_reply_as_written_and_the_check_as_the_workbench(tmp_path):
    """Live A2 (2026-12-26): the check stood at the end of the model's earlier reply, so its next reply ended with a
    delivery check of its own making, and the person read it as the Workbench's."""
    repository = JsonlSessionRepository(tmp_path)
    repository.create_session(session_id="chat", chain_id="chain", role="main")
    session = "chat"
    turns = [("user", "拟合模型。", None), ("assistant", "模型已拟合。", CHECK), ("user", "再加一个变量。", None),
             ("assistant", "已加上。", {**CHECK, "status": "requirements_met", "missing": []}), ("user", "谢谢。", None)]
    for role, content, check in turns:
        repository.append(session, "message", {"role": role, "content": content,
                                               **({"completion_check": check} if check else {})})
    snapshot = ContextBuilder(repository).build(session)
    assert [(m["role"], m["content"]) for m in snapshot.messages if m["role"] != "system"] == [turn[:2] for turn in turns]
    assert [m.get("name") for m in snapshot.messages] == [None, None, NOTE_NAME, None, None, None]
    assert len(snapshot.source_entry_ids) == len(snapshot.messages)

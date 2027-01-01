"""A plan the person asked for is saved, or the reply is shown as not having saved it.

Live acceptance C1 on 988735266 (2026-12-26): asked to save a plan, the model read the facts, wrote the plan out in its
reply and said it was saved. update_plan was never called, so no receipt disagreed, and the delivery check itself told
the model to stop with the saved plan.
"""
import pytest

from tests.operation_request_fixtures import async_test
from tests.test_agent_core_restart import setup
from tests.test_operation_receipt_status import BUDGET, REFUSED_PLAN, SAVED_PLAN, Scripted, registry, replies
from workbench.agent.completion import asks_for_saved_plan, enforce_request_scope
from workbench.agent.operation_states import PLAN_NEVER_SENT
from workbench.agent.session import JsonlSessionRepository

HELD = "在我现在选中的这个模型里加上 year，先存成计划，不要执行。"
CLAIM = "计划草稿已经存下来了，尚未执行。"


@pytest.mark.parametrize("text", [
    HELD, "把 bonus 对 training 的回归存成计划。", "把性别对工资的回归存成计划。", "把是否培训对工资的回归存成计划", "先做个计划", "只写计划，不执行",
    "把这个回归存成计划，然后执行。", "Save this regression as a plan, then run it.", "Save the model without age as a plan.",
    "Save it as a plan and do not run it.", "Just draft a plan.",
])
def test_a_request_to_save_a_plan_is_recognised(text):
    assert asks_for_saved_plan(text)


@pytest.mark.parametrize("text", [
    "按计划执行。", "不要执行。", "不要把它存成计划，直接跑。", "请别存成计划。", "要不要存成计划？", "先制定计划，再执行分析并写报告。",
    "存成计划的那个模型结果是什么？", "用户说“把它存成计划”是什么意思？", "Do not save it as a plan.", "Run the plan.", "", None,
])
def test_other_requests_ask_for_no_saved_plan(text):
    assert not asks_for_saved_plan(text)


def offered(tmp_path, adapter, tools):
    core, _, repository = setup(tmp_path, adapter, runtime=tools)
    core.attach_tools(tools.catalog(), tools)
    return core, repository


async def converse(tmp_path, steps, *, tools=None):
    adapter = Scripted([(tool, arguments) for tool, arguments, _ in steps], CLAIM)
    core, repository = offered(tmp_path, adapter, tools or registry(output for *_, output in steps))
    await core.prompt(HELD, budget=BUDGET)
    return core, adapter, repository


def reminders(repository):
    return [entry.payload for entry in repository.get_branch("session-a")
            if entry.payload.get("recovery_scope") == "plan_save"]


class SavesWhenReminded(Scripted):
    async def stream(self, request):
        if request.messages[-1].get("name") == "workbench_completion_recovery":
            self.calls = [("update_plan", {})]
        async for event in super().stream(request):
            yield event


@async_test
async def test_a_plan_that_was_only_written_out_is_sent_back_once_and_then_saved(tmp_path):
    adapter = SavesWhenReminded([("inspect", {})], CLAIM)
    core, repository = offered(tmp_path, adapter, registry([{"columns": ["year"]}, SAVED_PLAN]))
    await core.prompt(HELD, budget=BUDGET)
    assert len(reminders(repository)) == 1 and len(adapter.requests) == 4
    draft, final = replies(repository)
    assert draft["stop_reason"] == "revised"
    assert final["stop_reason"] == "stop" and "undone_operations" not in final


@async_test
async def test_a_reply_that_still_saves_nothing_is_shown_as_not_saved(tmp_path):
    core, adapter, repository = await converse(tmp_path, [("inspect", {}, {"columns": ["year"]})])
    assert len(reminders(repository)) == 1 and len(adapter.requests) == 3
    final = replies(repository)[-1]
    assert final["content"] == CLAIM
    assert final["undone_operations"] == [{"title": "Plan", "state": "not_saved", "reason": PLAN_NEVER_SENT}]
    assert replies(JsonlSessionRepository(tmp_path / "workbench")) == replies(repository)


@pytest.mark.parametrize(("steps", "reasons"), [
    ([("update_plan", {}, SAVED_PLAN)], []),
    ([("update_plan", {}, REFUSED_PLAN)], [REFUSED_PLAN["error"]]),
])
@async_test
async def test_a_reply_that_tried_to_save_is_not_sent_back(tmp_path, steps, reasons):
    _, _, repository = await converse(tmp_path, steps)
    [reply] = replies(repository)
    assert reminders(repository) == []
    assert [item["reason"] for item in reply.get("undone_operations", [])] == reasons


@async_test
async def test_only_the_reply_to_the_request_owes_the_plan(tmp_path):
    core, _, repository = await converse(tmp_path, [("update_plan", {}, SAVED_PLAN)])
    core.adapter.reply = "training 的系数是 0.91。"
    await core.prompt("training 的系数是多少？", budget=BUDGET)
    assert reminders(repository) == [] and "undone_operations" not in replies(repository)[-1]


@async_test
async def test_a_conversation_without_the_plan_tool_is_not_sent_back(tmp_path):
    tools = registry([])
    del tools._definitions["update_plan"]
    _, adapter, repository = await converse(tmp_path, [], tools=tools)
    assert reminders(repository) == [] and len(adapter.requests) == 1
    assert replies(repository)[-1]["undone_operations"][0]["state"] == "not_saved"


def test_the_delivery_check_does_not_say_a_plan_is_saved():
    check = enforce_request_scope({"status": "partial", "missing": ["completion_contract:select_playbooks_and_source"]}, HELD)
    assert check["execution_held"] and "saved plan" not in check["next_step"] and "update_plan" in check["next_step"]


@async_test
async def test_the_reminder_keeps_the_reply_in_the_persons_language(tmp_path):
    """Live acceptance D1 on 21d3d62cd (2026-12-26): the English reminder turned a Chinese conversation to English."""
    _, _, chinese = await converse(tmp_path / "zh", [("inspect", {}, {"columns": ["year"]})])
    assert reminders(chinese)[0]["content"].endswith("the language of the person's own message, which is Chinese.")
    core, english = offered(tmp_path / "en", Scripted([("inspect", {})], "The plan is saved."), registry([{"columns": ["year"]}]))
    await core.prompt("Save this regression as a plan.", budget=BUDGET)
    assert reminders(english)[0]["content"].endswith("the language of the person's own message.")

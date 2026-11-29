"""Restating a verified result preserves the person's definition and its original source."""
import asyncio

import pytest

from tests.test_agent_plan_preflight import SESSION, _execute_tool, fixture
from tests.test_v192_agent_completion_discrete_change import test_manual_discrete_change_and_agent_completion as run_contrast
from tests.test_v192_agent_completion_personal_dictionary import QUESTION


def test_same_result_restatement_survives_reconnect_but_does_not_complete_a_new_goal(fixture, monkeypatch):
    run_contrast(fixture, QUESTION, {}, 10, False)
    check = _execute_tool(fixture, "inspect_analysis_completion", {}).output
    fixture.repository.append(SESSION, "message", {"role": "assistant", "content": "请确认数据定义。",
                              "completion_check": check, "stop_reason": "stop"})
    _, core = fixture.orchestrator._chain("chain-a")
    monkeypatch.setattr(core.adapter, "stream", lambda _: pytest.fail("a verified result can be restated locally"))
    asyncio.run(core.prompt("x1 表示收入，以千元为单位；yb=1 表示拥有住房。"))
    verified = _execute_tool(fixture, "inspect_analysis_completion", {}).output
    assert verified["status"] == "requirements_met"
    original = verified["user_probability_definition"]
    del fixture.orchestrator._task_requirement_binder
    assert _execute_tool(fixture, "inspect_analysis_completion", {}).output["user_probability_definition"] == original
    for followup in ("把刚才同一结果做成一句报告。", "继续", "把上面的结果写成一句话。"):
        answer = asyncio.run(core.prompt(followup))
        del fixture.orchestrator._task_requirement_binder
        check = _execute_tool(fixture, "inspect_analysis_completion", {}).output
        assert check["status"] == "requirements_met" and check["user_probability_definition"] == original
        if followup != "继续":
            assert "|" not in answer and "百分点" in answer and "本会话" in answer
    fixture.repository.append(SESSION, "message", {"role": "user", "content": "现在换一个目标，请完整分析不同地区的失业率。", "command_id": "new"})
    other = _execute_tool(fixture, "inspect_analysis_completion", {}).output
    assert other["status"] == "partial" and not other.get("user_probability_definition")


def test_completed_question_without_a_user_dictionary_uses_the_normal_turn(tmp_path):
    from tests.test_agent_task_requirements import _call, _focused
    from tests.test_read_only_analysis import _Fixture
    from workbench.agent.completion_dictionary import is_dictionary_turn

    runtime = _Fixture(tmp_path)
    runtime.repository.append(SESSION, "message", {"role": "user", "content": "Classify the variable."})
    assert _call(runtime, _focused(runtime))["saved"]
    check = runtime.orchestrator._completion_check(SESSION)
    assert check["status"] == "requirements_met"
    runtime.repository.append(SESSION, "message", {"role": "assistant", "content": "Done.",
                              "completion_check": check, "stop_reason": "stop"})
    _, core = runtime.orchestrator._chain("chain-a")
    assert not is_dictionary_turn(core, "继续")
    assert not is_dictionary_turn(core, "把刚才同一结果做成一句报告。")

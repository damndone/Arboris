"""Approved answers, including requested contrasts, use only verified and disclosable results."""

import asyncio

import pandas as pd
import pytest

from tests.test_agent_completion_outcome_real_fits import _execute
from tests.test_agent_plan_preflight import SESSION, _execute_tool, fixture
from tests.test_read_only_analysis import _explore, _t_test
from tests.test_v192_agent_completion_discrete_change import (
    test_manual_discrete_change_and_agent_completion as run_contrast,
)
from tests.test_v192_agent_completion_personal_dictionary import QUESTION
from tests.test_v192_agent_completion_plan_obligations import execute, research
from workbench.agent.model import ModelStreamEvent
from workbench.agent.plan_control import PlanControl
from workbench.orchestrator import run_workflow


class SavedReceipt:
    text = "The group comparison and the regional counts are saved."

    async def stream(self, request):
        yield ModelStreamEvent.text_delta(request.request_id, self.text)
        yield ModelStreamEvent.done(request.request_id)


@pytest.mark.parametrize("draft", [SavedReceipt.text, "共 60 行，结果已保存。"])
def test_approved_counts_and_comparison_reach_the_answer_only_for_the_current_question(research, draft):
    runtime, _ = research
    execute(runtime, _explore("counts", "region"))
    execute(runtime, _t_test("group_test"))
    _, agent = runtime.orchestrator._chain("chain-a")
    agent.adapter = SavedReceipt()
    agent.adapter.text = draft
    question = runtime.orchestrator.plan_store.current(SESSION).question
    answer = asyncio.run(agent.prompt(question))
    for value in ("south", "23", "west", "21", "north", "16", "b − a", "2.676", "1.22e-6", "2.43e-6"):
        assert value in answer
    assert "样本数" in answer and answer.startswith("按 region")
    assert answer.count(draft) == 1
    later = asyncio.run(agent.prompt("请说明电子表格应当如何命名。"))
    assert "south" not in later and "2.676" not in later


def test_private_column_prevents_the_result_appendix_and_tool_output_has_no_local_answer(research):
    from tests.test_v192_agent_completion_plan_obligations import call
    from workbench.egress import EgressPolicy, save_policy

    runtime, _ = research
    execute(runtime, _explore("counts", "region"))
    execute(runtime, _t_test("group_test"))
    save_policy(runtime.project_root, EgressPolicy(columns={"region": "restricted"}))
    _, agent = runtime.orchestrator._chain("chain-a")
    agent.adapter = SavedReceipt()
    question = runtime.orchestrator.plan_store.current(SESSION).question
    answer = asyncio.run(agent.prompt(question))
    assert "south" not in answer and "2.676" not in answer
    assert "approved_result_answer" not in call(runtime, "inspect_analysis_completion", {})


def test_public_categories_are_escaped_and_local_numbers_do_not_round_tiny_p_values_to_zero():
    from workbench.agent.completion_approved_answers import _label, _number

    assert _label("市场（A/B）50%") == "市场（A/B）50%"
    assert "<" not in _label("<img>")
    assert _label("[link](x)") == r"\[link\](x)"
    assert _number(1.2156136749290078e-06) == "1.22e-6"


def test_another_registered_test_uses_its_own_saved_medians(tmp_path):
    from tests.test_v192_agent_completion_plan_obligations import approve, call, runtime_for, step

    runtime = runtime_for(tmp_path)
    runtime.orchestrator.execution_mode = "auto"
    question = "Compare wages between the groups using a rank test and give the medians."
    runtime.repository.append(SESSION, "message", {"role": "user", "content": question})
    operation = {**_t_test("rank"), "operation_id": "test.nonparametric"}
    requirement = {"id": "rank_result", "covers": [{"step_id": "rank", "output_index": 0}], "operation": operation}
    plan = call(runtime, "update_plan", {"question": question, "steps": [step("rank", operation["operation_id"], "Rank test")],
        "completion": {"scope": "question", "playbooks": [], "source": {"run_id": runtime.run_id, "artifact_id": runtime.artifact_id},
                       "requirements": [requirement]}})
    approve(runtime, plan["plan"]["version"])
    assert execute(runtime, operation)["executed"]
    _, agent = runtime.orchestrator._chain("chain-a")
    agent.adapter = SavedReceipt()
    answer = asyncio.run(agent.prompt(question))
    assert "mann whitney u" in answer and "Median wage" in answer and "b − a" in answer
    assert "Mean wage" not in answer


def completion(fixture):
    reply = _execute_tool(fixture, "inspect_analysis_completion", {})
    assert reply.ok, reply
    return reply.output


@pytest.mark.parametrize("question,requires_finite", [
    ("我要一张表和一段话说明收入每增加 1 万元，拥有住房的概率变化多少。请完成。", True),
    ("How much does the probability of default change for a 3-unit increase in leverage?", True),
    ("Report the average marginal effect of income_k on the probability scale.", False),
])
def test_a_repaired_fit_alone_cannot_close_the_original_question(fixture, question, requires_finite):
    root = fixture.project_root
    data = pd.read_csv(root / "runs" / fixture.run_id / "data.csv")
    data.rename(columns={"event": "owns_home", "wage": "income_k", "period": "age"})[
        ["owns_home", "income_k", "age"]].to_csv(root / "binary.csv", index=False)
    fit = run_workflow(root, [root / "binary.csv"], mode="auto",
                       model_type="logit", y="owns_home", x=["income_k", "age"])
    assert fit["status"] == "completed"
    run_id = fit["run_id"]
    source = {"run_id": run_id, "artifact_id": "cleaned_dataset"}
    model = {"run_id": run_id, "artifact_id": "logit_1"}
    contract = {"scope": "question", "playbooks": [], "source": source}

    def update(**args):
        reply = _execute_tool(fixture, "update_plan", args)
        assert reply.ok, reply
        return reply.output

    def inspect():
        return completion(fixture)

    fixture.repository.append(SESSION, "message", {"role": "user", "content": question})
    assert not update(question=question, steps=[{"step_id": "effect", "title": "Compute requested change",
                                                 "operation_ids": ["calculate"]}])["saved"]
    assert update(question="Fit the binary outcome.", steps=[{"step_id": "fit", "title": "Fit",
                  "operation_ids": ["model.rerun"]}], completion=contract, completion_evidence={"results": [model]})["saved"]
    gap = "question:requested_probability_change"
    assert gap in inspect()["missing"]

    def bind_margins(variable):
        state = _execute(root, contract, "registered-margins-" + variable, [
            {"step_id": "effect", "operation_id": "postestimation.margins",
             "spec": {"model_ref": "model:logit_1", "variables": [variable]}}])
        ref = {"run_id": run_id, "artifact_id": state.steps["effect"].artifact_ids[0]}
        assert update(completion_evidence={"results": [ref]})["saved"]
        return inspect()

    assert gap in bind_margins("age")["missing"]
    checked = bind_margins("income_k")
    assert checked["status"] == ("partial" if requires_finite else "requirements_met")
    if requires_finite:
        assert gap in checked["missing"] and "finite" in checked["next_step"]

    plan = fixture.orchestrator.plan_store.current(SESSION)
    PlanControl(root, fixture.repository, SESSION).revise(plan.version, {"question": "Report fitted coefficients only."})
    assert update(completion_evidence={"results": [model]})["saved"]
    assert inspect()["status"] == "requirements_met"


@pytest.mark.parametrize("text", [
    "Report the coefficient for income_k.",
    'Translate “收入每增加 2 元，生病的概率变化多少”。',
    'Explain the term "average marginal effect".',
    "Do not report the average marginal effect of leverage on the probability scale.",
])
def test_no_bound_comparison_for_a_different_request(text):
    from workbench.agent.completion_probability import requested_change
    from workbench.agent.task_requirements import _QUOTED_TEXT
    assert requested_change(text, unquoted=_QUOTED_TEXT.sub(' ', text)) is None


HOUSING = "如果每户收入都提高 1 万元，平均而言，拥有住房的概率会改变多少？"
EMPLOYMENT = "若将所有人的年龄减去 5 岁，平均预测的就业概率会下降多少个百分点？"


@pytest.mark.parametrize("question,expected", [
    (HOUSING, ("收入", "提高", "1", "万元", "拥有住房")),
    (EMPLOYMENT, ("年龄", "减少", "5", "岁", "就业")),
    ("如果温度降低 2.5 度，发芽的概率会提高多少？", ("温度", "降低", "2.5", "度", "发芽")),
    ("只翻译“" + HOUSING + "”", None),
    ("不要计算：" + EMPLOYMENT, None),
    (HOUSING + "不用计算这项变化。", None),
    ("如果没有把年龄减去 5 岁，就业概率改变多少？", None),
    ("如果每户收入都没有提高 1 万元，拥有住房的概率改变多少？", None),
    ("如果它降低 2 度，发芽的概率会提高多少？", (None, "降低", "2", "度", "发芽")),
    ("如果年龄减去5岁再增加2岁，就业概率改变多少？", None),
    ("如果每户收入都提高 1 万元，拥有住房的概率是否会提高？", None),
    ("若将所有人的年龄减去 5 岁，求就业概率的平均边际效应。", None),
    ("如果收入和支出都提高 1 万元，拥有住房的概率改变多少？", (None, "提高", "1", "万元", "拥有住房")),
])
def test_conditional_quantity_in_ask_draft(fixture, question, expected):
    fixture.orchestrator.execution_mode = "ask"
    fixture.repository.append(SESSION, "message", {"role": "user", "content": question})
    saved = _execute_tool(fixture, "update_plan", {"question": "Estimate a derivative.",
        "steps": [{"step_id": "effects", "title": "Effects", "operation_ids": ["postestimation.margins"]}]}).output
    changes = saved["plan"]["task_requirements"]["probability_changes"]
    assert saved["saved"]
    if expected is None:
        assert changes == [] and "method_guidance" not in saved
    else:
        variable, direction, amount, unit, outcome = expected
        assert changes == [dict(kind="finite_change", variable=variable, direction=direction,
                                amount=amount, unit=unit, outcome=outcome)]
        assert saved["method_guidance"]["requested_changes"] == changes


@pytest.mark.parametrize("question,labels,delta,complete", [
    (HOUSING, {"x1": "收入（千元）", "yb": "拥有住房"}, 10, True),
    (EMPLOYMENT, {"x1": "年龄（岁）", "yb": "就业"}, -5, True),
    (EMPLOYMENT, {"x1": "年龄（岁）", "yb": "就业"}, 5, False),
])
def test_conditional_completion_checks_the_observed_contrast(fixture, question, labels, delta, complete):
    run_contrast(fixture, question, labels, delta, complete)


def test_same_result_restatement_survives_reconnect_but_does_not_complete_a_new_goal(fixture, monkeypatch):
    run_contrast(fixture, QUESTION, {}, 10, False)
    check = completion(fixture)
    fixture.repository.append(SESSION, "message", {"role": "assistant", "content": "请确认数据定义。",
                              "completion_check": check, "stop_reason": "stop"})
    _, core = fixture.orchestrator._chain("chain-a")
    monkeypatch.setattr(core.adapter, "stream", lambda _: pytest.fail("a verified result can be restated locally"))
    asyncio.run(core.prompt("x1 表示收入，以千元为单位；yb=1 表示拥有住房。"))
    verified = completion(fixture)
    assert verified["status"] == "requirements_met"
    original = verified["user_probability_definition"]
    del fixture.orchestrator._task_requirement_binder
    assert _execute_tool(fixture, "inspect_analysis_completion", {}).output["user_probability_definition"] == original
    for followup in ("把刚才同一结果做成一句报告。", "继续", "把上面的结果写成一句话。"):
        answer = asyncio.run(core.prompt(followup))
        del fixture.orchestrator._task_requirement_binder
        check = completion(fixture)
        assert check["status"] == "requirements_met" and check["user_probability_definition"] == original
        if followup != "继续":
            assert "|" not in answer and "百分点" in answer and "本会话" in answer
    fixture.repository.append(SESSION, "message", {"role": "user", "content": "现在换一个目标，请完整分析不同地区的失业率。", "command_id": "new"})
    other = completion(fixture)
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

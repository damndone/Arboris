"""Conditional questions bind the signed contrast through the public Ask draft."""
import pytest

from tests.test_agent_plan_preflight import SESSION, _execute_tool, fixture
from tests.test_v192_agent_completion_discrete_change import test_manual_discrete_change_and_agent_completion as run_contrast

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

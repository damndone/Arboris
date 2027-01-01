"""A verified decimal said again in percent, or a verified ratio said as a percent change, is the same number."""
import json

import pytest

from workbench.agent.numeric_grounding import check


def tool(output):
    return {"role": "tool", "name": "inspect_project_model_coefficients", "content": json.dumps({"ok": True, "error": None, "output": output})}


FIT = tool({"nobs": 412, "share_gain": 0.05731, "share_loss": -0.31862, "hazard_ratio": 0.7284, "rate_ratio": 1.4137})


def flagged(reply):
    return [finding.text for finding in check(reply, [FIT])]


@pytest.mark.parametrize("reply", [
    "占比提升 0.0573（约 5.7 个百分点）。",
    "占比提升 **0.0573**，即 5.73 个百分点。",
    "The share rose by 0.0573 (about 5.7 percentage points).",
    "The share rose by 5.7 pp (0.0573).",
    "调整速度是 -0.3186，每季度修正 31.86 个百分点的偏差。",
    "HR = 0.7284，风险降低 27.2%。",
    "The hazard ratio is 0.7284, so the hazard is 27.2% lower.",
    "就诊次数增加 41.4%（IRR = 1.4137）。",
])
def test_the_same_number_in_percent_is_not_flagged(reply):
    assert not flagged(reply)


@pytest.mark.parametrize("reply,number", [
    ("占比提升 0.0573（约 5.8 个百分点）。", "5.8"),
    ("占比提升 0.0573（约 5.74 个百分点）。", "5.74"),
    ("占比提升 0.0573（约 -5.7 个百分点）。", "-5.7"),
    ("占比是 0.0573，下降 5.73 个百分点。", "5.73"),
    ("占比是 0.0573。\n另一组提升 5.73 个百分点。", "5.73"),
    ("占比提升 0.0573（约 5.7 天）。", "5.7"),
    ("占比是 0.0573，另一组的占比提升 5.7 个百分点。", "5.7"),
    ("占比提升 0.0641（约 6.41 个百分点）。", "6.41"),
    ("HR = 0.7284，风险升高 27.2%。", "27.2"),
    ("HR = 0.7284，风险降低 28.2%。", "28.2"),
    ("IRR = 1.4137，就诊次数减少 41.4%。", "41.4"),
    ("系数是 1.4137，就诊次数增加 41.4%。", "41.4"),
])
def test_another_number_unit_direction_or_source_stays_flagged(reply, number):
    assert number in flagged(reply)


def calculated(*expressions):
    from workbench.agent.numeric_grounding import calculate

    shares = tool({"nobs": 412, "share_a": 0.41832, "share_b": 0.33519, "cost_a": 7.41832, "cost_b": 7.33519})
    output = calculate([{"label": f"d{index}", "expression": text} for index, text in enumerate(expressions)])
    return [shares, {"role": "tool", "name": "calculate", "content": json.dumps({"ok": True, "error": None, "output": output})}]


RISE, FALL = "0.41832 - 0.33519", "0.33519 - 0.41832"


@pytest.mark.parametrize("expression,reply", [
    (RISE, "占比增加约 0.0831（从 0.3352 上升到 0.4183），即新流程使按时完成的比例提升了约 8.3 个百分点。"),
    (RISE, "The new process lifts on-time completion by about 8.3 percentage points."),
    (RISE, "| 指标 | 变化 |\n|---|---|\n| 占比 | +0.0831 |\n\n也就是多出 8.31 个百分点。"),
    (RISE, "占比变化：**+8.3 pp**"),
    (FALL, "占比下降了 8.3 个百分点。"),
    (FALL, "The share is 8.3 percentage points lower."),
    (RISE, "占比从 0.4183 到 0.3352，下降 8.3 个百分点。"),
])
def test_a_calculated_difference_of_shares_may_be_said_in_percentage_points(expression, reply):
    from workbench.agent.numeric_grounding import check

    assert not [finding.text for finding in check(reply, calculated(expression))]


@pytest.mark.parametrize("expression,reply,number", [
    (RISE, "占比提升了约 8.4 个百分点。", "8.4"),
    (RISE, "占比下降了约 8.3 个百分点。", "8.3"),
    (FALL, "占比提升了约 8.3 个百分点。", "8.3"),
    (RISE, "占比变化：-8.3 pp", "-8.3"),
    (RISE, "占比提升了约 8.3 天。", "8.3"),
    (RISE, "占比提升了 41.8 个百分点。", "41.8"),
    ("0.41832 + 0.33519", "占比提升了 75.4 个百分点。", "75.4"),
    ("7.41832 - 7.33519", "占比提升了 8.3 个百分点。", "8.3"),
    ("0.41832 - 0.33512", "占比提升了 8.3 个百分点。", "8.3"),
])
def test_percentage_points_without_such_a_difference_stay_flagged(expression, reply, number):
    from workbench.agent.numeric_grounding import check

    assert number in [finding.text for finding in check(reply, calculated(expression))]

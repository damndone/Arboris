"""A number in a sentence belongs to the variable the sentence gives it to, on data no evaluation question uses."""
import json

import pytest

from workbench.agent.numeric_grounding import check


FIT = {"role": "tool", "name": "inspect_project_model_coefficients", "content": json.dumps({"ok": True, "error": None, "output": {
    "nobs": 412, "coefficients": [
        {"term": "Intercept", "estimate": 14.2718, "std_error": 1.3365, "p_value": 0.0004},
        {"term": "canopy", "label": "树冠面积", "estimate": 0.3174, "std_error": 0.0612, "p_value": 0.0027},
        {"term": "slope_deg", "label": "坡度", "estimate": -1.3955, "std_error": 0.2281, "p_value": 0.0173},
        {"term": "canopy:slope_deg", "estimate": 0.0871, "std_error": 0.0419, "p_value": 0.0382}]}})}


def flagged(reply, *messages):
    return [finding.text for finding in check(reply, [*messages, FIT])]


@pytest.mark.parametrize("reply", [
    "模型还包含截距项（系数 14.2718，标准误 1.3365）和 canopy（系数 0.3174，标准误 0.0612）。",
    "模型还包含常数项（14.2718）和树冠面积（0.3174）。",
    "Relative to an intercept of 14.2718, canopy adds 0.3174.",
    "The intercept is 14.2718 (SE 1.3365) and canopy is 0.3174.",
    "交互项 canopy × slope_deg 的系数是 0.0871，标准误 0.0419。",
    "The interaction `canopy * slope_deg` is 0.0871 (SE 0.0419).",
    "交互项 canopy × 雨季 的标准误是 0.0419。",
    "yield = 14.2718 + 0.3174 × canopy",
    "不含 canopy 的模型里，系数是 -1.3955。",
    "Without canopy the estimate is -1.3955.",
    "控制 canopy 后，坡度的系数是 -1.3955。",
    "斜坡（系数 -1.3955，标准误 0.2281）和 canopy（系数 0.3174）都显著。",
    "坡度每增加 1 度，产量 ↓ 1.40。",
    "坡度每增加 1 度，产量多降 1.40。",
])
def test_a_number_the_sentence_gives_to_something_else_is_not_flagged(reply):
    assert not flagged(reply)


@pytest.mark.parametrize("reply,finding", [
    ("canopy 的标准误是 0.2281。", "canopy: 0.2281"),
    ("The standard error of canopy is 0.2281.", "canopy: 0.2281"),
    ("canopy 每增加 1，产量上升 0.0871。", "canopy: 0.0871"),
    ("canopy（系数 0.3174，标准误 0.2281）显著。", "canopy: 0.2281"),
    ("yield = 14.2718 + 0.0871 × canopy", "canopy: 0.0871"),
    ("Intercept is 14.2718 and canopy is 1.3365.", "canopy: 1.3365"),
    ("The intercept is 14.2718 and canopy is 1.3365.", "canopy: 1.3365"),
    ("坡度每增加 1 度，产量 ↑ 1.40。", "1.40"),
    ("坡度每增加 1 度，产量多 1.40。", "1.40"),
])
def test_a_statistic_of_another_term_stays_flagged(reply, finding):
    assert finding in flagged(reply)


def table(*row):
    return "| 模型 | 系数 | 标准误 | 解释 |\n|---|---|---|---|\n| " + " | ".join(row) + " |"


def test_a_table_row_may_say_a_decrease_in_words():
    assert not flagged(table("slope_deg", "-1.3955", "0.2281", "每增加 1 度，产量下降 1.40"))
    assert "1.40" in flagged(table("slope_deg", "-1.3955", "0.2281", "每增加 1 度，产量上升 1.40"))
    asked = {"role": "user", "content": "Is it 1.40?"}
    assert "slope_deg: 1.40" in flagged(table("slope_deg", "-1.3955", "0.2281", "每增加 1 度，产量上升 1.40"), asked)


def test_a_row_for_a_model_without_a_term_is_not_a_row_of_that_term():
    assert not flagged(table("不含 canopy", "-1.3955", "0.2281", ""))
    assert "canopy: 0.2281" in flagged(table("canopy", "0.3174", "0.2281", ""))

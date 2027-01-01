"""A term that says which model a number comes from does not own the number, on data no evaluation question uses.

Live A3 (2026-12-26): a right standard error, listed under "with <regressor>:", was flagged as that regressor's.
"""
import json

import pytest

from workbench.agent.numeric_grounding import check


def fit(run, **terms):
    return {"role": "tool", "name": "inspect_project_model_coefficients", "content": json.dumps({"ok": True, "error": None, "output": {
        "run_id": run, "nobs": 412, "coefficients": [
            {"term": term, "estimate": estimate, "std_error": error} for term, (estimate, error) in terms.items()]}})}


SHORT = fit("run_a", canopy=(0.3174, 0.0612))
LONG = fit("run_b", canopy=(0.4283, 0.0739), slope_deg=(-1.3955, 0.2281))


def flagged(reply):
    return [finding.text for finding in check(reply, [SHORT, LONG])]


@pytest.mark.parametrize("reply", [
    "canopy 的标准误分别是：\n- 不含 `slope_deg`：0.0612\n- 含 `slope_deg`：0.0739",
    "canopy 的标准误：\n1. **包含 slope_deg**：0.0739",
    "canopy 的标准误：\n- 加上 slope_deg：0.0739\n- 加了 slope_deg 以后：0.0739",
    "The standard error of canopy:\n- Without slope_deg: 0.0612\n- With slope_deg: 0.0739",
    "With slope_deg, the standard error is 0.0739.",
    "含 slope_deg 的模型给出的标准误是 0.0739。",
    "含 slope_deg 时标准误是 0.0739。",
    "模型 2（含 slope_deg）的标准误是 0.0739。",
    "树冠每增加 1，产量变化 0.4283（含slope_deg模型），标准误 0.0739。",
    "Model 2 (with slope_deg) has a standard error of 0.0739.",
    "The model including slope_deg gives a standard error of 0.0739.",
    "| 模型 | 系数 | 标准误 |\n|---|---|---|\n| 不含 slope_deg | 0.3174 | 0.0612 |\n| 含 slope_deg | 0.4283 | 0.0739 |",
    "| 模型 | 系数 | 标准误 |\n|---|---|---|\n| 加入 `slope_deg` | 0.4283 | 0.0739 |",
    "| Model | Estimate | SE |\n|---|---|---|\n| Including slope_deg | 0.4283 | 0.0739 |",
])
def test_a_number_listed_by_model_is_not_given_to_the_term_that_names_the_model(reply):
    assert not flagged(reply)


@pytest.mark.parametrize("reply", [
    "- slope_deg：0.0739",
    "模型还包含 slope_deg（标准误 0.0739）。",
    "模型还包含 slope_deg：标准误 0.0739。",
    "还显著的变量：\n- 包含 slope_deg（标准误 0.0739）",
    "结果包含 slope_deg 的标准误 0.0739。",
    "其他变量（含 slope_deg：0.0739）也显著。",
    "The model with slope_deg (0.0739) fits better.",
    "The results include slope_deg, 0.0739.",
    "含 slope_deg 的模型里，slope_deg 的标准误是 0.0739。",
    "With slope_deg, the standard error of slope_deg is 0.0739.",
    "| 变量 | 系数 | 标准误 |\n|---|---|---|\n| slope_deg | -1.3955 | 0.0739 |",
])
def test_a_number_given_to_the_term_itself_is_still_checked(reply):
    assert "slope_deg: 0.0739" in flagged(reply)


@pytest.mark.parametrize("reply,finding", [
    ("含 slope_deg 的模型里，canopy 的标准误是 0.2281。", "canopy: 0.2281"),
    ("The standard error of canopy:\n- With slope_deg: 0.0888", "0.0888"),
    ("- 含 slope_deg：0.0888", "0.0888"),
])
def test_naming_the_model_does_not_hide_a_wrong_number(reply, finding):
    assert finding in flagged(reply)


def test_a_term_that_begins_with_an_inclusion_word_heads_its_own_row():
    held = fit("run_c", 含水量=(0.5127, 0.0391), 坡度=(-1.3955, 0.2281))
    table = "| 变量 | 系数 | 标准误 |\n|---|---|---|\n| 含水量 | 0.5127 | 0.2281 |"
    assert "含水量: 0.2281" in [finding.text for finding in check(table, [held])]
    assert "含水量: 0.2281" in [finding.text for finding in check("含水量：标准误 0.2281。", [held])]

"""A change in fit may be said before the values it comes from, or in percentage points after a table gave it.

Recorded live on 2026-12-27: "explanatory power rose by about 6.3 percentage points (R² from 0.0768 to 0.1395)" was
right and was reported as matching no result. Each wording here has wrong twins that must still be reported.
"""
import json

import pytest

from workbench.agent.numeric_grounding import check


def reading(run_id, r2, adjusted, terms):
    model = {"run_id": run_id, "model_id": "ols_1", "by_group": None, "outcome": "wage", "nobs": 60, "r_squared": r2,
             "r_squared_adj": adjusted, "evidence_ref": {"run_id": run_id, "model_id": "ols_1", "registered_sha256": run_id[-1] * 64},
             "coefficients": [{"term": term, "estimate": e, "std_error": s} for term, (e, s) in terms.items()]}
    return {"role": "tool", "name": "inspect_project_model_coefficients",
            "content": json.dumps({"ok": True, "output": {"models": [model]}})}


FIRST = reading("run-a", 0.07678129448027748, 0.044387655690111716, {"training": (0.905327, 1.955871)})
SECOND = reading("run-b", 0.1395201256099089, 0.09342298948186822, {"training": (1.387211, 2.003712), "year": (1.914402, 0.947318)})
THIRD = reading("run-c", 0.2211482, 0.1702155, {"training": (1.412906, 2.114207)})
TWO = [{"role": "user", "content": "Add year and compare."}, FIRST, SECOND]
THREE = [*TWO, THIRD]
VALUES = "| 模型 | R² | 调整 R² |\n|---|---|---|\n| 1 | 0.0768 | 0.0444 |\n| 2 | 0.1395 | 0.0934 |\n"
CHANGES = VALUES + "| 变化 | +0.0627 | +0.0490 |\n"


def flagged(reply, messages=TWO):
    return [finding.text for finding in check(reply, messages)]


@pytest.mark.parametrize("reply", [
    "加入 `year` 后，解释力提升了约 6.3 个百分点（R² 从 0.0768 提升到 0.1395）；"
    "调整 R²（已惩罚多出的参数）也提升了约 4.9 个百分点（从 0.0444 提升到 0.0934）。",
    "加入 year 后解释力提升了约 6.3 个百分点（R² 从 0.0768 提升到 0.1395）。",
    "控制 training 的影响后，解释力提升了 6.3 个百分点（R² 从 0.0768 提升到 0.1395）。",
    "解释力提升了 0.063（R² 从 0.0768 提升到 0.1395）。",
    "调整 R² 提升了 0.049（从 0.0444 提升到 0.0934）。",
    "R² 从 0.0768 提升到 0.1395，提升了 6.3 个百分点。",
    "The explained variance rises by 6.3 percentage points (R² from 0.0768 to 0.1395).",
    "Explained variance is 6.3 percentage points higher (R² 0.0768 vs 0.1395).",
    CHANGES + "\n解释力提升了约 6.3 个百分点。",
    CHANGES + "\n拟合优度：+6.3 pp。",
    CHANGES + "\n解释力提升了 6.3 个百分点，比预期好（调整 R² 从 0.0444 提升到 0.0934）。",
    VALUES + "| 变化 | +6.3 pp | +4.9 pp |\n\n解释力提升了 0.063。",
])
def test_a_right_change_in_fit_is_not_flagged(reply):
    assert flagged(reply) == []
    assert flagged(reply, THREE) == []


@pytest.mark.parametrize("reply", [
    VALUES + "\n解释力提升了约 6.3 个百分点，调整后也提升了 4.9 个百分点。",
    VALUES + "\nR² 的变化约为 6.3 个百分点。",
])
def test_two_models_shown_in_a_table_show_their_change(reply):
    assert flagged(reply) == []


@pytest.mark.parametrize("reply,number", [
    ("解释力提升了约 6.4 个百分点（R² 从 0.0768 提升到 0.1395）。", "6.4"),
    ("解释力下降了约 6.3 个百分点（R² 从 0.0768 提升到 0.1395）。", "6.3"),
    ("解释力提升了约 4.9 个百分点（R² 从 0.0768 提升到 0.1395）。", "4.9"),
    (CHANGES + "\n解释力提升了约 4.9 个百分点（R² 从 0.0768 提升到 0.1395）。", "4.9"),
    ("解释力提升了 0.064（R² 从 0.0768 提升到 0.1395）。", "0.064"),
    ("解释力提升了约 6.3 个百分点。", "6.3"),
    (CHANGES + "\nR² 提升了约 4.9 个百分点。", "4.9"),
    (CHANGES + "\n调整 R² 提升了约 6.3 个百分点。", "6.3"),
    (CHANGES + "\n组内 R² 提升了 6.3 个百分点。", "6.3"),
    (CHANGES + "\ntraining 的系数提升了 6.3 个百分点。", "6.3"),
    (CHANGES + "\ntraining 提升了 6.3 个百分点。", "6.3"),
    (CHANGES + "\ntraining 的系数变大，提升了 6.3 个百分点。", "6.3"),
    (CHANGES + "\n解释力提升了约 6.3%。", "6.3"),
    (CHANGES + "\n解释力提升了约 6.3 倍。", "6.3"),
    (CHANGES + "\n解释力提升了 0.063%。", "0.063"),
    (CHANGES + "\n解释力提升了 0.063 倍。", "0.063"),
    (CHANGES + "\n解释力提升了 0.63 个百分点。", "0.63"),
    (CHANGES + "\ntraining 的标准误明显变大，提升了 0.063。", "0.063"),
    (CHANGES + "\n| 项目 | 数值 |\n|---|---|\n| 新增收入 | +0.063 |", "+0.063"),
    ("| | 前 | 后 | 变化 |\n|---|---|---|---|\n| training | 0.905 | 1.387 | +0.482 |\n\n解释力提升了 0.482。", "0.482"),
    (CHANGES + "\n解释力：-6.3 pp。", "-6.3"),
    (CHANGES + "\n解释力下降 +6.3 pp。", "+6.3"),
    (CHANGES + "\n解释力是 6.3 个百分点。", "6.3"),
])
def test_another_size_direction_unit_or_statistic_stays_flagged(reply, number):
    assert number in flagged(reply)


def test_a_fall_is_read_the_same_way():
    messages = [TWO[0], SECOND, FIRST]
    assert flagged("解释力下跌了 0.063（R² 从 0.1395 降到 0.0768）。", messages) == []
    assert "0.063" in flagged("解释力提升了 0.063（R² 从 0.1395 降到 0.0768）。", messages)


def test_the_change_is_that_of_the_two_models_the_sentence_gives():
    assert flagged("解释力提升了约 14.4 个百分点（R² 从 0.0768 提升到 0.2211）。", THREE) == []
    assert "6.3" in flagged("解释力提升了约 6.3 个百分点（R² 从 0.0768 提升到 0.2211）。", THREE)
    assert "6.3" in flagged(VALUES + "| 3 | 0.2211 | 0.1702 |\n\n解释力提升了约 6.3 个百分点。", THREE)


def test_each_mention_of_the_same_number_is_checked_on_its_own():
    right = "解释力提升了约 6.3 个百分点（R² 从 0.0768 提升到 0.1395）。"
    assert "6.3" in flagged("training 的系数提升了 6.3 个百分点。" + right)
    assert "6.3" in flagged(right + "training 的系数提升了 6.3 个百分点。")

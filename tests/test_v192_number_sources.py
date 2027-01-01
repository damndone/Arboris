"""Numbers reported side by side must come from one result row, whatever the variable, model or layout."""
import json
import time

import pytest

from workbench.agent.numeric_grounding import check, unverified_note
from workbench.agent.numeric_grounding_rows import reported_together


def tool(output, name="inspect_project_model_coefficients"):
    return {"role": "tool", "name": name, "content": json.dumps({"ok": True, "error": None, "output": output})}


def row(term, estimate, std_error, low, high, p):
    return {"term": term, "estimate": estimate, "std_error": std_error, "ci_lower": low, "ci_upper": high, "p_value": p}


SEEN = [
    tool({"models": [
        {"model_id": "glm_1", "r_squared": 0.4127, "nobs": 318, "coefficients": [
            row("salinity", -0.7316, 0.1184, -0.9637, -0.4995, 0.0000031), row("depth_m", 0.2458, 0.0913, 0.0669, 0.4247, 0.0071)]},
        {"model_id": "glm_2", "r_squared": 0.4583, "nobs": 301, "coefficients": [
            row("salinity", -0.6642, 0.1239, -0.9070, -0.4214, 0.000014), row("depth_m", 0.1927, 0.0958, 0.0049, 0.3805, 0.0443),
            row("salinity_pow2", 0.0381, 0.0172, 0.0044, 0.0718, 0.0267)]}]}),
    tool({"variables": {"salinity": {"mean": 21.374, "std": 4.862, "median": 20.915, "skewness": 0.638},
                        "depth_m": {"mean": 13.529, "std": 6.147, "median": 12.483, "skewness": 1.274}}}, "summarize_variables"),
    tool({"ratios": [1.27864, 1.06919, 1.52913, 1.00491]}, "calculate_ratios"),
]


def flagged(reply, *more):
    return [finding.text for finding in check(reply, [*SEEN, *more])]


CORRECT = {
    "prose": "盐度越高，密度越低：系数 −0.732（SE = 0.118，95% CI [−0.964, −0.500]）。",
    "english": "Salinity goes with lower density: −0.732 (SE 0.118, 95% CI −0.964 to −0.500).",
    "magnitude": "Density is 0.732 lower per unit (95% CI 0.500 to 0.964).",
    "ratio": "The odds ratio is 1.279 (95% CI 1.069–1.529, p = 0.0071).",
    "models as rows": "| Model | Coefficient | SE | 95% CI | R² |\n|---|---|---|---|---|\n"
                      "| Base | -0.732 | 0.118 | [-0.964, -0.500] | 0.413 |\n| Extended | -0.664 | 0.124 | [-0.907, -0.421] | 0.458 |",
    "a model named by its regressor": "| Model | Coefficient | SE | R² |\n|---|---|---|---|\n"
                                      "| Base | 0.246 | 0.0913 | 0.413 |\n| + salinity | 0.193 | 0.0958 | 0.458 |",
    "a squared term": "| Variable | Estimate | SE | p |\n|---|---|---|---|\n| salinity | -0.664 | 0.124 | <0.001 |\n"
                      "| salinity² | 0.0381 | 0.0172 | 0.0267 |",
    "two columns": "| Item | Value |\n|---|---|\n| Estimate | -0.732 |\n| 标准误 | 0.118 |\n| 95% CI | [-0.964, -0.500] |",
    "a non-breaking minus": "Salinity: ‑0.732 [‑0.964, ‑0.500].",
    "descriptive": "salinity：均值 21.37，标准差 4.86，中位数 20.92，偏度 0.64。",
    "p in brackets": "| Term | Base | Extended |\n|---|---|---|\n| depth_m coefficient (p) | 0.246 (0.0071) | 0.193 (0.0443) |",
    "a long interval label": "Depth adds 0.246 (95% CI for the mean difference: 0.067 to 0.425).",
    "coefficient of determination": "| Statistic | Value |\n|---|---|\n| Coefficient of determination (R-squared) | 0.4127 |",
    "a percentage and its error": "Each metre adds about 24.6% (SE 9.13, 95% CI 6.69 to 42.47).",
    "a power of ten": "salinity: −0.7316 (SE = 0.1184, p = 3.1×10⁻⁶).",
}


@pytest.mark.parametrize("reply", CORRECT.values(), ids=CORRECT)
def test_numbers_of_one_row_pass(reply):
    assert not flagged(reply)


@pytest.mark.parametrize("layout,right,wrong", [
    ("prose", "0.118", "0.500"), ("prose", "−0.964", "−0.907"), ("prose", "−0.732", "0.246"),
    ("english", "0.118", "0.0913"), ("english", "−0.500", "−0.421"),
    ("ratio", "1.069", "1.005"),
    ("models as rows", "0.118", "0.124"), ("models as rows", "-0.907", "-0.964"), ("models as rows", "-0.421]", "0.425]"),
    ("a long interval label", "0.425", "0.381"),
    ("two columns", "0.118", "0.500"), ("two columns", "-0.732", "-0.664"),
    ("descriptive", "4.86", "6.15"), ("descriptive", "20.92", "12.48"),
])
def test_a_number_of_another_row_or_column_is_reported(layout, right, wrong):
    reply = CORRECT[layout].replace(right, wrong, 1)
    assert reply != CORRECT[layout]
    assert any(wrong.strip("]") in text for text in flagged(reply)), reply


def test_the_warning_says_where_the_number_belongs():
    findings = check("系数 −0.732（SE = 0.124，95% CI [−0.964, −0.500]）。", SEEN)
    assert [(finding.text, finding.closest, finding.status) for finding in findings] == [("0.124", ("0.1184",), "CONTRADICTED")]
    note = unverified_note(findings, "en")
    assert "0.1184" in note and "do not match any computed result" not in note


@pytest.mark.parametrize("reply", ["The mean is 4.862.", "R² = 0.118.", "均值为 0.638。"])
def test_a_labelled_number_held_as_another_statistic_is_reported(reply):
    assert flagged(reply)


@pytest.mark.parametrize("reply", [
    "The estimate is 0.246 (SE 0.0913), Holm-adjusted p = 0.0443.",
    "The effect is 0.246 (SE 0.0913); the residual test for the extended model gives p = 0.0267.",
    "Coefficients run from −0.732 to 0.246 (R² 0.413–0.458).",
])
def test_a_number_about_something_else_is_not_tied_to_the_row_beside_it(reply):
    assert not [finding for finding in check(reply, SEEN) if finding.status]


def test_an_error_beside_a_plain_number_is_not_read_as_a_percentage():
    assert flagged("Each metre adds about 0.246 (SE 9.13).")


def test_long_text_and_large_results_are_checked_quickly():
    rows = [row(f"x{place}", place / 7, place / 91, place / 9, place / 5, 1 / (place + 2)) for place in range(1500)]
    reply = "0.246 " + "wordswithoutspaces" * 400 + "\n" + "".join(f"| x{place} | {place / 7:.3f} | {place / 91:.3f} |\n" for place in range(60))
    started = time.perf_counter()
    check(reply, [tool({"coefficients": rows})])
    assert time.perf_counter() - started < 10


TESTS = tool({"tests": [{"test": "unit_root", "statistic": -2.3834, "p_value": 0.3891}, {"test": "endogeneity", "statistic": 28.8041, "p": 0.0082}],
              "groups": {"control": {"mean": 60.414, "std": 10.402}, "treated": {"mean": 59.283, "std": 9.513}}, "inflation": 1.9797}, "run_tests")


@pytest.mark.parametrize("reply", [
    "- **Consumption**: statistic = −2.383, p = 0.389, so the unit root is not rejected.",
    "| 检验 | 结果 |\n|---|---|\n| 内生性检验 | 28.80, p=0.0082 |",
    "| 指标 | 对照组 | 干预组 |\n|---|---|---|\n| 前测 (SD) | 60.41 (10.40) | 59.28 (9.51) |",
    "忽略聚类会低估标准误约 1.98 倍。",
])
def test_a_number_the_reply_does_not_call_an_estimate_is_not_judged_as_one(reply):
    assert not flagged(reply, TESTS)


def test_two_numbers_that_no_row_holds_together_are_left_alone():
    assert not flagged("Across both models the effect lies in [0.193, 0.246], and joint terms give 0.193 (p = 0.0071).")


def test_an_interval_beside_a_decrease_keeps_its_sign_when_no_decrease_is_stated():
    assert flagged("The coefficient is 0.732 (95% CI 0.500 to 0.964).")


def test_a_swapped_row_under_a_variable_name_is_still_reported():
    reply = "| Variable | Estimate | SE | p |\n|---|---|---|---|\n| salinity | 0.246 | 0.0913 | 0.0071 |"
    assert flagged(reply)


def test_other_words_between_two_numbers_separate_them():
    groups = [[token.text for token in group] for group in reported_together(
        "Estimate 0.246 (SE 0.0913).\nThe normality test has p = 0.31.\n\nEstimate 0.193, 95% CI [0.005, 0.381]") if group]
    assert groups == [["0.246", "0.0913"], ["0.31"], ["0.193", "0.005", "0.381"]]

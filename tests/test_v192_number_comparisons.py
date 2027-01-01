"""A number a reply only compares with is settled by the results it compares."""
import json

import pytest

from workbench.agent.numeric_grounding import check


def fit(run, fit_values, *terms):
    return {"role": "tool", "name": "inspect_project_model_coefficients", "content": json.dumps({"ok": True, "error": None, "output": {
        "run_id": run, "nobs": 412, **fit_values,
        "coefficients": [dict(zip(("term", "estimate", "std_error", "p_value"), term)) for term in terms]}})}


FITS = [
    fit("first", {"r_squared": 0.2117, "adj_r_squared": 0.2059}, ("canopy", 0.3174, 0.0612, 0.0004), ("slope_deg", -1.3955, 0.2281, 0.0173)),
    fit("second", {"r_squared": 0.2632, "adj_r_squared": 0.2541}, ("canopy", 0.2986, 0.0607, 0.0011), ("slope_deg", -1.2217, 0.2264, 0.0236)),
]


def flagged(reply, messages=FITS):
    return [finding.text for finding in check(reply, messages)]


@pytest.mark.parametrize("reply", [
    "两个模型的 R² 总体都较低（均小于 0.28）。",
    "两个模型的 R² 都不超过 0.27。",
    "R² 都很低，均低于 **0.28**。",
    "R² 在两个模型中都高于 0.18。",
    "R² 均小于 28.5%。",
    "Both R² values are below 0.28.",
    "The R² of both models is less than 0.28.",
    "R² remains above 0.18 in both.",
    "p 值均小于 0.03。",
    "All p-values are at most 0.024.",
    "标准误都小于 0.24。",
    "两模型的 R² 差异小于 0.058。",
    "The difference in R² is below 0.058.",
])
def test_a_comparison_the_results_settle_is_not_flagged(reply):
    assert not flagged(reply)


@pytest.mark.parametrize("reply,number", [
    ("两个模型的 R² 均小于 0.235。", "0.235"),
    ("两个模型的 R² 都不低于 0.235。", "0.235"),
    ("Both R² values are above 0.235.", "0.235"),
    ("p 值均小于 0.021。", "0.021"),
    ("The p-value is less than 0.0007.", "0.0007"),
    ("系数都小于 0.45。", "0.45"),
    ("R² 差异小于 0.04。", "0.04"),
    ("The increase in R² is above 0.07.", "0.07"),
    ("R² 提高超过 0.07。", "0.07"),
    ("The ratio of R² is above 0.18.", "0.18"),
])
def test_a_comparison_the_results_contradict_or_leave_open_is_flagged(reply, number):
    assert number in flagged(reply)


@pytest.mark.parametrize("reply,number", [
    ("R² 是 0.28。", "0.28"),
    ("R² 约为 0.28，偏低。", "0.28"),
    ("均小于 0.28。", "0.28"),
    ("R² 较高的模型的 AIC 小于 0.28。", "0.28"),
    ("R² 很低，年龄的影响小于 0.28。", "0.28"),
    ("R² 很低。均小于 0.28。", "0.28"),
    ("标准误都小于 24.5%。", "24.5"),
])
def test_only_a_statistic_named_right_before_the_comparison_settles_it(reply, number):
    assert number in flagged(reply)


def test_one_model_says_nothing_about_a_difference():
    assert "0.058" in flagged("R² 差异小于 0.058。", FITS[:1])


def test_a_number_stated_as_a_result_elsewhere_in_the_reply_is_still_flagged():
    assert "0.28" in flagged("R² 均小于 0.28。第二个模型的 R² 是 0.28。")


def test_no_result_settles_nothing():
    assert "0.28" in flagged("R² 均小于 0.28。", [{"role": "user", "content": "How good is the fit?"}])


def test_the_widest_gap_does_not_settle_which_pair_rose_by_more():
    third = fit("third", {"r_squared": 0.2641, "adj_r_squared": 0.2549}, ("canopy", 0.2979, 0.0608, 0.0012))
    assert "0.047" in flagged("R² 提高超过 0.047。", [*FITS, third])


WITHOUT_INTERVALS = [
    fit("first", {"r_squared": 0.2117}, ("canopy", 0.3174, 0.2912, 0.6451), ("soil", -1.3955, 0.2281, 0.0173)),
    fit("second", {"r_squared": 0.2632}, ("canopy", 0.2986, 0.2807, 0.4916), ("soil", -1.2217, 0.2264, 0.0236),
        ("relief", 0.8014, 0.4502, 0.0812)),
]


def _with_bounds(message, **bounds):
    packet = json.loads(message["content"])
    for row in packet["output"]["coefficients"]:
        if row["term"] in bounds:
            row["ci_lower"], row["ci_upper"] = bounds[row["term"]]
    return dict(message, content=json.dumps(packet))


THREE = [
    _with_bounds(WITHOUT_INTERVALS[0], canopy=(-.2534, .8882)),
    _with_bounds(WITHOUT_INTERVALS[1], canopy=(-.2516, .8488)),
]


def test_matching_p_values_do_not_replace_either_models_interval():
    statement = "canopy 在两个模型中均不显著（p > 0.4），置信区间都包含零。"
    assert not flagged("canopy 在两个模型中均不显著（p > 0.4）。", WITHOUT_INTERVALS)
    assert "包含零" in flagged(statement, WITHOUT_INTERVALS)
    for index in range(len(THREE)):
        missing = THREE.copy()
        missing[index] = WITHOUT_INTERVALS[index]
        assert "包含零" in flagged(statement, missing)
        conflicts = THREE.copy()
        conflicts[index] = _with_bounds(THREE[index], canopy=(.03, .61))
        assert "包含零" in flagged(statement, conflicts)


@pytest.mark.parametrize("reply", [
    "canopy 在两个模型中均不显著（p > 0.4），置信区间都包含零。",
    "`canopy` 在两个模型中的 p 值都大于 0.45。",
    "canopy is not significant in either model (p > 0.4).",
    "加入 relief 后，canopy 的 p 值仍大于 0.4。",
    "canopy 的 p 值大于 0.4，soil 的 p 值小于 0.03。",
    "canopy 的系数为 0.3174 和 0.2986，p 值都大于 0.4。",
    "soil 和 relief 的 p 值都小于 0.09。",
    "relief 的标准误大于 0.42。",
])
def test_a_named_coefficient_is_settled_by_its_own_results(reply):
    """Live A2 (2026-12-28): "training is not significant in either model (p > 0.4)" was flagged for year's p = 0.081."""
    assert not flagged(reply, THREE)


@pytest.mark.parametrize("reply,number", [
    ("canopy 在两个模型中均不显著（p > 0.55）。", "0.55"),
    ("canopy is not significant in either model (p < 0.55).", "0.55"),
    ("canopy 和 relief 的 p 值都大于 0.4。", "0.4"),
    ("canopy 不显著，其他变量的 p 值也都大于 0.4。", "0.4"),
    ("除 canopy 外，p 值都大于 0.4。", "0.4"),
    ("Compared with canopy, the p-value is above 0.4.", "0.4"),
    ("canopy 不显著，截距的 p 值大于 0.4。", "0.4"),
    ("加入 canopy 后，p 值都大于 0.4。", "0.4"),
    ("relief 的系数为 0.8014，canopy 不显著，p 值都大于 0.4。", "0.4"),
    ("relief 的系数为 0.8014，soil、canopy 的 p 值都大于 0.4。", "0.4"),
    ("canopy × relief 的 p 值大于 0.4。", "0.4"),
    ("canopy 不显著。p 值都大于 0.4。", "0.4"),
])
def test_a_comparison_about_other_or_several_coefficients_needs_all_of_them(reply, number):
    assert number in flagged(reply, THREE)

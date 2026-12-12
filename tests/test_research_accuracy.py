"""Regression checks for source, polarity and outcome binding at the research interface."""
import pytest

from tests.test_agent_multi_target_completion import ATT, REGION_ATT, _plan
from workbench.agent import causal_choice_check, proportion_check
from workbench.agent.completion_targets import requested_outcomes


def test_negated_edges_are_not_supporting_choices_for_the_same_direction():
    question = ("Which relationship holds?\nA. X does not cause Y\nB. Y causes X\n"
                "C. X causes Y\nD. Y is not caused by X\nPlease choose A, B, C, or D.")
    evidence = [{"role": "tool", "content": {"test_type": "causal_direction", "variables": ["X", "Y"],
                 "effect": {"most_supported_edge": "X -> Y", "most_supported_edge_determined": True}}}]
    for letter in ("A", "B", "D"):
        finding = causal_choice_check.finding(question, f"FINAL ANSWER: {letter}", evidence)
        assert finding["supported_options"] == ["C"], "Separate directed negation from the positive edge."
    assert causal_choice_check.finding(question, "FINAL ANSWER: C", evidence) is None
    evidence[0]["content"]["effect"]["most_supported_edge"] = "Y -> X"
    assert causal_choice_check.finding(question, "FINAL ANSWER: A", evidence) is None
    assert causal_choice_check.claim("X causes Y but not vice versa", ("X", "Y")) != "not: X causes Y"
    assert causal_choice_check.claim("no_car causes Y", ("no_car", "Y")) == "no_car causes Y"


@pytest.mark.parametrize("text", ["A 不会导致 B", "B 并非由 A 引起", "A doesn't influence B"])
def test_one_excluded_direction_does_not_identify_another(text):
    assert causal_choice_check.claim(text, ("A", "B")) not in (
        "A causes B", "B causes A", causal_choice_check.NEITHER)


def test_a_ratio_requires_evidence_from_the_current_request():
    question = "计算每户食品支出占比的均值。"
    unrelated = {"role": "tool", "content": {"variables": {"age": {"mean": 30}, "height_cm": {"mean": 170}}}}
    source = {"role": "tool", "content": {"variables": {"food_share": {"mean": 0.15}}}}
    request = {"role": "user", "content": question}
    reply = "各户比例的均值为 0.15。"
    grouped = {"role": "tool", "content": {"groups": [{"value": "cohort", **unrelated["content"]}]}}
    assert proportion_check.finding(question, reply, [request, grouped, source]) is None
    assert proportion_check.finding(question, reply, [request, unrelated, source]) is None
    evidence = {"role": "tool", "content": {"variables": {"food": {"sum": 30}, "other": {"sum": 170}}}}
    known = {"role": "tool", "content": {"groups": [{"value": "cohort", **evidence["content"]}]}}
    assert proportion_check.finding("Share of food", reply, [known])
    assert proportion_check.finding("Share of food", reply, [known, request, source]) is None
    assert proportion_check.finding(question, "30/(30+170) = 0.15", [request, evidence])


@pytest.mark.parametrize("request_text", [
    "请分别估计 wage 和 region 的 ATT，并报告结果。",
    "估计region与wage的ATT。",
    "Estimate the ATT on wage and region.",
])
def test_partial_plans_cannot_discard_requested_columns(tmp_path, request_text):
    partial = _plan(tmp_path / "narrow", {"target": ATT}, request=request_text)
    assert partial["saved"] is False and "requested_estimand_unbound" in partial["error"]
    complete = _plan(tmp_path / "full", {"targets": [ATT, REGION_ATT]}, request=request_text)
    assert complete["saved"]


@pytest.mark.parametrize("question,bind,targets", [
    ("Estimate the ATC.", "completion.target", ["ATC"]),
    ("Estimate ATT for wage and region.", "completion.targets", ["ATT"]),
    ("Compare ATT and ATE.", "completion.targets", ["ATE", "ATT"]),
])
def test_first_missing_plan_target_requests_bindings_without_narrowing_or_saving(tmp_path, question, bind, targets):
    from workbench.agent.completion_targets import TARGET_SCHEMA

    reply = _plan(tmp_path, {}, request=question)
    assert reply["saved"] is False and "requested_estimand_unbound" in reply["error"]
    assert reply["update_plan"] == {"bind_in": bind, "requested_estimands": targets,
                                    "required_per_target": TARGET_SCHEMA["required"]}, (
        "Return the same role contract as the first request so a new plan can be repaired without making assumptions")
    assert "unchanged" in reply["guidance"] and "ambiguous" in reply["guidance"]


def test_three_targets_keep_names_and_treatment():
    fields = requested_outcomes("Estimate ATC on hours, wage, and `monthly cost` with treatment column group.")
    assert [item["outcome"] for item in fields] == ["hours", "wage", "monthly cost"]
    assert all(item["estimand"] == "ATC" and item["treatment"] == "group" for item in fields)
    assert requested_outcomes("Estimate ATE for wage and report the result.") == []
    assert [item["outcome"] for item in requested_outcomes("请计算 x、y 及 z 的 ATE。")] == ["x", "y", "z"]

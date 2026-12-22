"""Regression checks for source, polarity and outcome binding at the research interface."""
import pytest

from tests.test_agent_multi_target_completion import ATT, REGION_ATT, _plan
from workbench.agent.completion_targets import requested_outcomes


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

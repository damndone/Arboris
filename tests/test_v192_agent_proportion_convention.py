"""A group's proportion is the mean of each unit's proportion unless the pooled share is asked.

User decision 2026-12-11. Panels 4684a355, acdd6305 and e6e8a150: 380 and 381 divided group means or sums of the
count columns in five of six runs. A sweep of five recorded panels (275 sessions) fired only on those two runs.
"""
import json

import pytest

from workbench.agent import proportion_check
from workbench.agent.analysis_integrity import ANALYSIS_INTEGRITY_RULES

ASK = "What is the difference in the proportion of full-time employees in NJ and PA?"


def _summary(**groups):
    return {"role": "tool", "content": json.dumps({"groups": [
        {"key": key, "variables": {"full": {"mean": full}, "part": {"mean": part}}} for key, (full, part) in groups.items()]})}


def _calc(expression):
    return {"role": "assistant", "content": "", "tool_calls": [
        {"function": {"name": "calculate", "arguments": json.dumps({"expression": expression})}}]}


EVIDENCE = [_summary(NJ=(9.925, 21.015), PA=(14.0, 23.145))]


def test_a_proportion_from_divided_group_means_is_withdrawn():
    reply = "PA: 14.0 / (14.0 + 23.145) = 0.377.\nFINAL ANSWER: -0.05"
    found = proportion_check.finding(ASK, reply, EVIDENCE)
    assert found["divisions"] == ["14.0 / (14.0 + 23.145)", "0.377 = full mean / (full + part) mean"]
    message = proportion_check.correction_message(found)
    assert "mean over its units of each unit's proportion" in message and "naming the convention" in message
    assert "derived_variable add" in message and "total is zero" in message


def test_a_division_in_this_turns_calculations_counts_too():
    found = proportion_check.finding(ASK, "FINAL ANSWER: 0.008", [*EVIDENCE, _calc("9.925 / (9.925 + 21.015)")])
    assert found["divisions"] == ["9.925 / (9.925 + 21.015)"]


@pytest.mark.parametrize("question, reply, evidence", [
    (ASK, "NJ mean proportion 0.320, PA 0.272.\nFINAL ANSWER: 0.048", EVIDENCE),
    (ASK, "0.3 / (0.3 + 0.7)\nFINAL ANSWER: 0.3", EVIDENCE),
    ("What is the pooled share of full-time employees in NJ?", "14.0 / (14.0 + 23.145)\nFINAL ANSWER: 0.377", EVIDENCE),
    ("What is the mean wage in NJ?", "14.0 / (14.0 + 23.145)\nFINAL ANSWER: 0.377", EVIDENCE),
    (ASK, "14.0 / (14.0 + 23.145)\nFINAL ANSWER: 0.377", []),
])
def test_unit_means_other_numbers_pooled_questions_and_other_asks_pass(question, reply, evidence):
    assert proportion_check.finding(question, reply, evidence) is None


def test_a_number_matches_a_summary_only_to_its_printed_precision():
    assert proportion_check._pooled_divisions("14.00 / (14.00 + 23.15)", [14.0, 23.145])
    assert not proportion_check._pooled_divisions("14.00 / (14.00 + 23.20)", [14.0, 23.145])


def test_the_rule_is_in_both_protocols():
    from workbench.agent import request_projection

    compact = open(request_projection.__file__).read()
    assert "mean over its units of each unit's proportion" in ANALYSIS_INTEGRITY_RULES
    assert "mean of the per-row proportions unless the pooled share is asked" in compact


def test_calculations_before_a_correction_belong_to_the_withdrawn_draft():
    """6f863f10, 380: the check kept quoting the pooled divisions of the first draft after the Agent switched."""
    messages = [*EVIDENCE, _calc("9.925 / (9.925 + 21.015)"),
                {"role": "user", "name": "proportion_check", "content": "withdrawn"}, _calc("0.32 - 0.27")]
    assert proportion_check.finding(ASK, "Mean of unit proportions.\nFINAL ANSWER: 0.048", messages) is None
    assert proportion_check.finding(ASK, "9.925 / (9.925 + 21.015)\nFINAL ANSWER: 0.3", messages)


def test_a_stated_share_equal_to_a_ratio_of_group_summaries_is_withdrawn():
    """Panel 80dc0464, 381: totals came from n * mean and the reply stated 0.330 for PA in prose, with no division."""
    reply = "PA: 14.0 full-time of 37.1 employees, proportion 0.377.\nFINAL ANSWER: 0.008"
    found = proportion_check.finding(ASK, reply, EVIDENCE)
    assert found["divisions"] == ["0.377 = full mean / (full + part) mean"]


@pytest.mark.parametrize("reply", ["The mean of the unit proportions is 0.320.\nFINAL ANSWER: 0.048",
                                   "The share is 0.38 percent of the sample.\nFINAL ANSWER: 1.377"])
def test_a_stated_number_that_is_no_ratio_of_summaries_passes(reply):
    assert proportion_check.finding(ASK, reply.replace("0.38", "0.41"), EVIDENCE) is None

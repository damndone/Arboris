"""exp-lane-80b22207 collinear.open.1: "需求下降约 3.71 单位" for a slope of -3.709 was withdrawn as unsupported.

The check accepted an unsigned magnitude only before an English direction word ("4.91 points lower"), so the
Chinese answer, which puts the direction first, was refused four times and rewritten as "下降 -3.71", a double
negative, until the nudge budget ran out.
"""
import json

import pytest

from workbench.agent.numeric_grounding import check

MESSAGES = [{"role": "tool", "content": json.dumps({"price": -3.7091644783360636, "price_with_tax": -3.429100862286136,
                                                    "ci_upper": -3.3878065955175702, "ci_lower": -3.8879751821805915})}]


@pytest.mark.parametrize("reply", [
    "每升高 1 元，需求下降约 3.71 单位",
    "需求下降约 **3.43** 单位",
    "每升高 1 元需求下降约 3.4–3.9 单位",
    "需求减少了大约 3.71 单位",
    "demand decreased by about 3.71 units",
    "demand falls by 3.43 units per yuan",
])
def test_an_unsigned_magnitude_after_a_decrease_word_states_a_negative_result(reply):
    assert check(reply, MESSAGES) == ()


@pytest.mark.parametrize("reply, flagged", [
    ("需求上升 3.71 单位", "3.71"),
    ("系数为 3.71", "3.71"),
    ("需求下降约 3.12 单位", "3.12"),
    ("demand increased by 3.71 units", "3.71"),
])
def test_a_wrong_value_or_a_wrong_direction_is_still_flagged(reply, flagged):
    assert [finding.text for finding in check(reply, MESSAGES)] == [flagged]

@pytest.mark.parametrize("claim", [
    "The effect is −3.71. This implies a *reduction* in monthly demand of about 3.71 units.",
    "Demand: -3.71, a decline of 3.71 per day.",
])
def test_allow_an_explicit_negative_estimate_restated_as_a_reduction(claim):
    assert not check(claim, MESSAGES)


@pytest.mark.parametrize("claim", [
    "The effect is −3.71. This implies an increase in demand of about 3.71 units.",
    "Demand: -3.71, a decline of 3.12 per day.",
    "Demand: -3.71, no reduction in demand of 3.71 units.",
    "Demand: -3.71, a reduction in demand of +3.71 units.",
    "Demand: -3.71, a reduction in volume and increase of 3.71 units.",
])
def test_keep_independent_or_conflicting_magnitudes_flagged(claim):
    assert check(claim, MESSAGES)

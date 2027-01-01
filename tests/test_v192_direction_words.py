"""Direction words state a sign, limits do not, and a stated change must go the way its two values go."""
from __future__ import annotations

import json

import pytest

from workbench.agent.numeric_grounding import check, unverified_note
from workbench.agent.numeric_grounding_prose import reversed_changes, stated_direction

SEEN = [{"role": "tool", "name": "read_result", "content": json.dumps({"ok": True, "error": None, "output": {
    "gap_mean": -19.5136, "other_gap": 7.2418, "accuracy": [0.905, 0.645, 0.492], "p_value": 0.0312}})}]


def flagged(reply):
    return [finding.text for finding in check(reply, SEEN)]


@pytest.mark.parametrize("reply", [
    "Sales were 19.51 packs below the synthetic unit.",
    "Sales were on average 19.51 packs per person below the comparison.",
    "Sales stayed below the synthetic unit by about 19.51.",
    "The unit sold 7.24 packs above its comparison.",
])
def test_a_gap_below_or_above_carries_its_sign(reply):
    assert flagged(reply) == []


@pytest.mark.parametrize("reply", [
    "Sales were 19.51 packs above the synthetic unit.",
    "Sales stayed above the synthetic unit by 19.51.",
    "The mean gap is 19.51.",
    "Sales were not 19.51 packs below the synthetic unit.",
    "Sales were 18.51 packs below the synthetic unit.",
])
def test_a_lost_or_opposite_sign_is_still_flagged(reply):
    assert len(flagged(reply)) == 1


@pytest.mark.parametrize("reply,number", [
    ("The p-value is 0.0312, below 0.05.", "0.0312"), ("The p-value is 0.0312 and below the limit.", "0.0312"),
    ("A p-value below 0.05 is significant.", "0.05"), ("p 值低于 0.05。", "0.05"), ("p 值 0.0312 低于 0.05。", "0.0312"),
    ("A p-value of 0.0312 below the 0.05 level.", "0.0312"), ("Values above 0.9 are strong.", "0.9"),
])
def test_a_limit_gives_no_direction(reply, number):
    start = reply.index(number)
    assert stated_direction(reply, start, start + len(number)) is None


@pytest.mark.parametrize("reply", [
    "准确率由 0.645 升至 0.492。", "测试准确率从 0.645 提高到约 0.492，有所改善。", "准确率由 64.5% 上升至 49.2%。",
    "Accuracy rose from 0.645 to 0.492.", "This increases the test accuracy from **0.645** to **0.492**.",
    "Accuracy fell from 0.645 to 0.905.", "准确率从 0.645 降至 0.905。",
])
def test_a_change_stated_the_wrong_way_is_flagged(reply):
    findings = check(reply, SEEN)
    assert [finding.status for finding in findings][:1] == ["CONTRADICTED"]
    assert ("从" in findings[0].reason) == ("率" in reply)
    assert findings[0].text in unverified_note(findings, "en")


@pytest.mark.parametrize("reply", [
    "准确率由 0.645 降至 0.492。", "Accuracy fell from 0.905 to 0.645.", "Accuracy rose from 0.492 to 0.645.",
    "Accuracy did not rise from 0.645 to 0.492.", "准确率并未从 0.645 升至 0.492。",
    "As depth increases, accuracy goes from 0.645 to 0.492.", "With increased depth accuracy went from 0.645 to 0.492.",
    "The effect fell from 2001 to 2005.", "风险从 40 降到 60 岁之后。", "从 0.2 降到 5 月的 0.1。",
    "Its rank rose from 5.5 to 2.5.", "排名从 5.5 升至 2.5。", "The effect increased from -0.5 to -0.8 in size.",
    "The effect decreased from −0.5 to −0.8.", "Sales rose from 950.5 thousand to 1.2 million.", "由 9.5 千增至 1.2 万。",
    "The share rose from 30.5% to 0.35.", "The coefficient changed from 0.645 to 0.492.",
    "The interval runs from 0.645 to 0.905.",
])
def test_a_change_that_may_be_right_is_left_alone(reply):
    assert reversed_changes(reply) == []


def test_both_wrong_changes_of_one_reply_are_named():
    reply = "Training rose from 0.905 to 0.645, and testing rose from 0.645 to 0.492."
    assert len(reversed_changes(reply)) == 2


def test_the_change_check_is_fast_on_a_long_reply():
    import time

    begun = time.perf_counter()
    reversed_changes("从 " * 4000 + "increases the a b c d from 0.5 " * 2000)
    assert time.perf_counter() - begun < 2

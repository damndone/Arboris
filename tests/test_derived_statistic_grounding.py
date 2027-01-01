"""A change between two fitted models is right or wrong by the unrounded values both models published.

Recorded on the v1.9.2 candidate (2026-12-24): R² +0.0029 and adjusted R² −0.0026 were right and were reported as
matching no computed result. Each right case here has wrong twins that must still be reported.
"""
from __future__ import annotations

import copy
import json

import pytest

from workbench.agent.numeric_grounding import check
from workbench.agent.numeric_grounding_claims import checked_draft, review

A = dict(r_squared=0.1375046882391876, r_squared_adj=0.12651748681548303, nobs=160, outcome="score", terms={
    "training": (6.249030818, 1.328437705, 6e-06), "age": (0.134866027, 0.094850561, 0.157)})
B = dict(r_squared=0.14043053730669808, r_squared_adj=0.12390035533182697, nobs=160, outcome="score", terms={
    "training": (6.286270123744676, 1.331383321925406, 5e-06), "age": (0.13475860336164644, 0.09501160339110826, 0.158087),
    "year": (-0.21027987007837368, 0.2885691701252818, 0.467279)})


def reading(run_id, facts, **changes):
    facts = {**facts, **changes}
    model = {"run_id": run_id, "model_id": "ols_1", "by_group": None, **{k: v for k, v in facts.items() if k != "terms"},
             "evidence_ref": {"run_id": run_id, "model_id": "ols_1", "registered_sha256": run_id[-1] * 64},
             "coefficients": [{"term": term, "estimate": e, "std_error": s, "p_value": p}
                              for term, (e, s, p) in facts["terms"].items()]}
    return {"role": "tool", "name": "inspect_project_model_coefficients",
            "content": json.dumps({"ok": True, "output": {"models": [model]}})}


SEEN = [{"role": "user", "content": "Add year and compare the two models."}, reading("run-a", A), reading("run-b", B)]


def table(rows, header="| Statistic | Before | After | Change |"):
    return "\n".join([header, "|" + "---|" * (header.count("|") - 1), *rows])


def flagged(reply, messages=SEEN):
    return [finding.text.split(": ")[-1] for finding in check(reply, messages)]


R2 = "| R² | 0.1375 | 0.1404 | {} |"
ADJUSTED = "| 调整 R² | 0.1265 | 0.1239 | {} |"
TRAINING = "| training | 6.249（SE 1.3284） | 6.286（SE 1.3314） | {} |"

PAIRS = {
    "difference": (R2, "+0.0029", ["+0.0030", "+0.0019", "+0.029"]),
    "direction": (ADJUSTED, "−0.0026", ["+0.0026", "0.0026"]),
    "coefficient change": (TRAINING, "+0.037", ["+0.038", "−0.037", "+0.073"]),
    "percent change of a coefficient": (TRAINING, "+0.6%", ["+0.06%", "+3.7%"]),
    "percent change, not points": (R2, "+2.13%", ["+0.29%", "+2.18%"]),
    "percentage points": (R2, "+0.29 个百分点", ["+2.13 个百分点", "+0.0029 个百分点"]),
    "ratio": (R2, "1.021 倍", ["1.012 倍", "0.979 倍"]),
    "difference and percent": (R2, "+0.0029（+2.1%）", ["+0.0029（+2.9%）", "+0.0092（+2.1%）"]),
    "rounding from the unrounded values": (ADJUSTED, "−0.00262", ["−0.00261", "−0.00260"]),
    "standard error": ("| training SE | 1.3284 | 1.3314 | {} |", "+0.0029", ["+0.0030", "+0.0372"]),
}


@pytest.mark.parametrize("row,right,wrong", PAIRS.values(), ids=PAIRS)
def test_a_right_change_passes_and_its_wrong_twins_are_reported(row, right, wrong):
    assert flagged(table([row.format(right)])) == []
    for value in wrong:
        assert flagged(table([row.format(value)])), value


@pytest.mark.parametrize("reply", [
    "| Model | R² | Adj. R² |\n|---|---|---|\n| before | 0.1375 | 0.1265 |\n| after | 0.1404 | 0.1239 |\n| Change | {0} | {1} |",
    table(["| R² | 0.1375 | 0.1404 | {0} |", "| Adjusted R² | 0.1265 | 0.1239 | {1} |"]),
    table(["| R² | 0.1404 | 0.1375 | {0} |", "| Adjusted R² | 0.1239 | 0.1265 | {1} |"], "| Statistic | New | Old | New − Old |"),
    table(["| R² | 13.75% | 14.04% | +0.29 pp |", "| Adj. R² | 0.1265 | 0.1239 | {1} |"]),
    "R² rises from 0.1375 to 0.1404, an increase of 0.0029. Adjusted R² falls from 0.1265 to 0.1239 ({1}).",
    "加入 year 后，R² 从 0.1375 升至 0.1404（{0}），调整 R² 从 0.1265 降至 0.1239，下降 0.0026。",
    "R² 仅提高了 0.0029，调整后的 R² 反而下降 0.0026。",
    "training 的系数从 6.249 变为 6.286，增加 0.037。",
])
def test_the_same_changes_are_read_in_other_layouts(reply):
    assert flagged(reply.format("+0.0029", "−0.0026")) == []


@pytest.mark.parametrize("reply", [
    "R² rises from 0.1375 to 0.1404, an increase of 0.0028.",
    "R² 从 0.1375 升至 0.1404，下降 0.0029。",
    "调整 R² 提高了 0.0029。",
    "R² 下降了 0.0026。",
    "R² is 0.0029.",
    "The p-value is 0.0029.",
    "age 的系数从 0.1349 变为 0.1348，增加 0.037。",
    "Pseudo R² rises by 0.0029.",
    "training 的标准误增加 0.037。",
])
def test_wrong_changes_in_prose_are_still_reported(reply):
    assert flagged(reply)


def test_a_change_that_equals_some_other_result_is_reported_for_the_statistic_it_names():
    messages = [*SEEN, {"role": "tool", "name": "read", "content": json.dumps({"ok": True, "output": {"other": -0.0026}})}]
    assert flagged(table([R2.format("−0.0026")]), messages) == ["−0.0026"]


def test_operands_must_identify_two_models():
    assert flagged(table(["| R² | 0.1265 | 0.1239 | −0.0026 |"])), "adjusted values under the R² label"
    assert flagged(table(["| training | 0.1349 | 0.1348 | −0.0001 |"])), "another term's coefficients"
    same = [SEEN[0], SEEN[1], reading("run-a", A)]
    assert flagged(table([R2.format("+0.0029")]), same)
    three = [*SEEN, reading("run-c", B, r_squared=0.14041)]
    assert flagged(table([R2.format("+0.0029")]), three) == [], "both candidates give the same shown change"
    assert flagged(table([R2.format("+0.00293")]), three), "but not to five decimals"


@pytest.mark.parametrize("messages", [
    [SEEN[0], SEEN[1]],
    [*SEEN, reading("run-b", B, r_squared=0.15)],
    [SEEN[0], SEEN[1], reading("run-b", B, outcome="wage")],
    [SEEN[0], SEEN[1], {**SEEN[2], "role": "assistant"}],
    [SEEN[0], SEEN[1], {**SEEN[2], "content": json.dumps({"ok": False, "output": json.loads(SEEN[2]["content"])["output"]})}],
], ids=["missing", "conflicting", "another outcome", "own words", "failed read"])
def test_missing_or_conflicting_evidence_proves_nothing(messages):
    assert "+0.0029" in flagged(table([R2.format("+0.0029")]), messages)


def test_a_percent_change_from_zero_is_undefined():
    messages = [SEEN[0], reading("run-a", A, r_squared=0.0), SEEN[2]]
    for change in ("+100%", "+14.04%", "2.5 倍"):
        assert not [c for c in review(table([f"| R² | 0.0000 | 0.1404 | {change} |"]), messages).claims if c.status == "VERIFIED"]
    assert flagged(table(["| R² | 0.0000 | 0.1404 | +55.2% |"]), messages)


def test_a_verified_change_records_its_sources_and_is_never_rewritten():
    reply = table([R2.format("+0.0029"), ADJUSTED.format("−0.0026")])
    before = copy.deepcopy(SEEN)
    audit, findings, remaining = checked_draft(reply, SEEN)
    assert (audit.text, findings, remaining, SEEN) == (reply, (), (), before)
    [first, second] = [claim for claim in audit.claims if claim.status == "VERIFIED"]
    assert (first.field, first.role, first.observed) == ("r_squared", "difference", "+0.0029")
    assert first.expected.startswith("0.00292584906751") and second.expected.startswith("-0.00261713148365")
    assert audit.graphs[first.source]["inputs"] == {"0": f"run-a/ols_1/{'a' * 64}/r_squared", "1": f"run-b/ols_1/{'b' * 64}/r_squared"}
    wrong, _, remaining = checked_draft(table([R2.format("+0.0030")]), SEEN)
    [claim] = [claim for claim in wrong.claims if claim.status == "CONTRADICTED"]
    assert wrong.text == table([R2.format("+0.0030")]) and remaining and "run-a/ols_1" in claim.reason

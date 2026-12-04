import json

import pytest

from workbench.agent.numeric_grounding import check
from workbench.agent.numeric_grounding_contrasts import reconcile_contrast_claims


def receipt(outcome="yield", first="East", second="West", difference=3.125):
    row = {"outcome": outcome, "group": "region", "groups": [first, second],
           "effect": {f"mean_{first}": 10, f"mean_{second}": 10 + difference, "difference": difference},
           "p_value": 0.017, "source_id": "test.source"}
    artifact = {"artifact_id": "result", "evidence_ref": {"artifact_id": "result", "sha256": "a" * 64},
                "result": {"results": [row]}}
    return {"role": "tool", "name": "run_operation",
            "content": json.dumps({"ok": True, "output": {"results": [{"artifacts": [artifact]}]}})}


@pytest.mark.parametrize("draft", ["East 组的平均产量比 West 组高 3.125", "East is higher than West by 3.125",
                                    "East − West = 3.125"])
def test_wrong_direction_uses_verified_outcome_and_retains_other_clauses(draft):
    suffix = "，p = 0.017。请保留地区样本量表。"
    messages = [{"role": "user", "content": "比较两组的产量均值差。"}, receipt()]
    assert any("West − East = 3.125" in item.closest[0] for item in check(draft + suffix, messages))
    revised = reconcile_contrast_claims(draft + suffix, messages, "zh")
    assert revised == "yield 的均值差为 West − East = 3.125" + suffix


@pytest.mark.parametrize("draft", ["East 组比 West 组低 3.125", "West is higher than East by 3.125",
                                    "East − West = -3.125", "West − East = 3.125"])
def test_equivalent_correct_direction_is_preserved(draft):
    assert reconcile_contrast_claims(draft, [receipt()], "en") == draft
    assert not check(draft, [receipt()])


def test_negative_source_contrast_and_borrowed_value():
    draft = "南组比北组高 0.017。"
    msg = receipt("weight", "南", "北", -1.75)
    assert reconcile_contrast_claims(draft, [msg], "zh") == "weight 的均值差为 北 − 南 = -1.75。"


def test_scope_and_evidence_ambiguity():
    draft = "East is higher than West by 3.125"
    for text in [draft + "?", "If " + draft, "We did not find that " + draft, "The treatment caused " + draft]:
        assert reconcile_contrast_claims(text, [receipt()], "en") == text
    assert reconcile_contrast_claims(draft, [receipt(), receipt("loss", difference=-3.125)], "en") == draft
    assert reconcile_contrast_claims(draft, [{**receipt(), "role": "user"}], "en") == draft


def test_variable_binding_selects_correct_result_for_reused_groups():
    messages = [receipt(), receipt("cost", difference=-3.125)]
    draft = "East's mean yield is higher than West by 3.125."
    assert reconcile_contrast_claims(draft, messages, "en") == "yield mean difference: West − East = 3.125."
    draft = "若估计不稳，East 组比 West 组高 3.125，这可信吗？"
    assert reconcile_contrast_claims(draft, messages[:1], "zh") == draft


def test_reversed_source_and_comparative_synonym():
    msg = receipt("weight", "南", "北", -1.75)
    assert reconcile_contrast_claims("北组低于南组 1.75", [msg], "zh") == "北组低于南组 1.75"
    assert reconcile_contrast_claims("北组高于南组 1.75", [msg], "zh") == "weight 的均值差为 北 − 南 = -1.75"


def test_real_operation_fields_bind_group_labels_and_requested_measure(tmp_path, monkeypatch):
    from tests import test_read_only_analysis as real

    frame = real._frame()
    frame["group"] = frame["group"].replace({"a": "coastal", "b": "inland"})
    frame["wage"] = frame["wage"] * 2
    monkeypatch.setattr(real, "_frame", lambda: frame)
    output = real._Fixture(tmp_path).propose([real._t_test("wage_test")])
    row = output["results"][0]["artifacts"][0]["result"]["results"][0]
    assert set(row["effect"]) == {"mean_coastal", "mean_inland", "difference"}
    messages = [{"role": "user", "content": "按地区列出样本数，并检验两组的工资均值差。"},
                {"role": "tool", "name": "run_operation", "content": json.dumps({"ok": True, "output": output})}]
    wrong = "coastal 组的平均工资比 inland 组高 5.352"
    other = wrong.replace("工资", "身高")
    assert reconcile_contrast_claims(wrong, messages, "zh") == "wage 的均值差为 inland − coastal = 5.352"
    assert reconcile_contrast_claims(other, messages, "zh") == other


def test_approved_comparison_owns_unparsed_restatements_independently_of_word_order():
    from workbench.agent.numeric_grounding_contrasts import remove_unverified_restatements

    typed = [{"outcome": "yield", "group": "region", "groups": ["Harbor", "Forest"],
              "center": "mean", "difference": -7.6251}]
    extras = "The next step is to inspect the study design."
    for unsupported in ["Yields averaged 7.625 more in the Harbor group than in the Forest group.",
                        "For Forest and Harbor the yields differed by 7.625 in Harbor's favor.",
                        "7.625 was the lead enjoyed by Forest over Harbor for yield."]:
        assert remove_unverified_restatements(unsupported + " " + extras, typed) == extras
    for keep in ["Weights averaged 7.625 more in Harbor than in Forest.", "Harbor − Forest = 7.625.",
                 "If yield changed by 7.625 in Harbor and Forest, would the conclusion hold?",
                 "Harbor and Forest yields differed on another outcome by 2.25."]:
        assert remove_unverified_restatements(keep, typed) == keep


def test_approved_restatement_within_sentence_leaves_the_other_clause_intact():
    from workbench.agent.numeric_grounding_contrasts import remove_unverified_restatements

    typed = [{"outcome": "speed", "group": "lane", "groups": ["Green", "Blue"], "center": "median", "difference": 4.582}]
    assert remove_unverified_restatements(
        "Blue and Green had a gap of 4.582 in median speed, inspect the group sizes.", typed
    ) == "inspect the group sizes."
    other = "The mean speed of Blue and Green differed by 4.582."
    assert remove_unverified_restatements(other, typed) == other

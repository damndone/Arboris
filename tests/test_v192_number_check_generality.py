"""The number check on wording, scripts and models no evaluation question uses."""
import json

import pytest

from workbench.agent.numeric_grounding import check


def tool(output, name="inspect_project_model_coefficients"):
    return {"role": "tool", "name": name, "content": json.dumps({"ok": True, "error": None, "output": output})}


FIT = tool({"nobs": 412, "coefficients": [
    {"term": "canopy", "label": "树冠面积", "estimate": 0.3174, "std_error": 0.0612, "ci_lower": 0.1974, "ci_upper": 0.4374},
    {"term": "slope_deg", "label": "坡度", "estimate": -1.3955, "std_error": 0.2281, "ci_lower": -1.8426, "ci_upper": -0.9484},
]})


def flagged(reply, *messages):
    return [finding.text for finding in check(reply, [FIT, *messages])]


@pytest.mark.parametrize("reply", [
    "坡度每增加 1 度，产量约低 1.40。",
    "Each extra degree of slope_deg lowers yield by about 1.40.",
    "The 95% interval is 0.3174 ± 1.96 × 0.0612.",
    "10 × 0.3174 = 3.174, so ten more units go with about 3.17 more.",
    "The model used 412 plots.",
    "canopy is 0.3174 and slope_deg is -1.3955.",
    "Model 176 uses specification 3.",
    "模型 12 的样本是 412 个地块。",
])
def test_a_correct_reply_is_not_flagged(reply):
    assert not flagged(reply)


@pytest.mark.parametrize("reply,number", [
    ("Each extra degree of slope_deg raises yield by about 1.40.", "1.40"),
    ("slope_deg does not lower yield by 1.40.", "1.40"),
    ("The slope_deg coefficient is 1.40.", "1.40"),
    ("Yield decreased from plot_a to plot_b by 1.40.", "1.40"),
    ("10 × 0.3174 = 3.274.", "3.274"),
    ("The model used 418 plots.", "418"),
    ("模型用了 481 个地块。", "481"),
])
def test_a_wrong_number_is_flagged(reply, number):
    assert number in flagged(reply)


@pytest.mark.parametrize("reply,finding", [
    ("canopy has a standard error of 0.2281.", "canopy: 0.2281"),
    ("树冠面积的标准误是 0.2281。", "canopy: 0.2281"),
    ("canopy is 0.3174 and slope_deg is 0.4374.", "slope_deg: 0.4374"),
])
def test_a_number_of_another_term_is_flagged_by_name_or_label(reply, finding):
    assert finding in flagged(reply)


def test_a_sentence_whose_order_leaves_the_owner_open_binds_nothing():
    assert not flagged("canopy and slope_deg are 0.3174 and -1.3955.")


def test_a_share_of_counts_written_out_does_not_certify_itself():
    counts = tool({"nobs": 2000, "n_treated": 320, "n_control": 1022}, "inspect_operation_artifact")
    assert "0.16" in [item.text for item in check("320 / 2,000 = 0.16", [counts])]
    assert "0.671" in [item.text for item in check("(320 + 1022) / 2,000 = 0.671", [counts])]


def test_the_sample_size_shown_with_the_selected_result_is_evidence():
    context = {"role": "system", "name": "workbench_context",
               "content": "Selected result\n" + json.dumps({"selected": {"nobs": 733, "note": "1691 rows"}})}
    assert not check("The selected model used 733 of 1,691 rows.", [context])
    assert check("The selected model used 737 rows.", [context])


def test_the_missing_count_behind_a_profiled_share_is_evidence():
    profile = tool({"dataset": {"row_count": 640, "columns": [{"name": "ph", "missing_rate": 48 / 640}]}}, "inspect_project_dataset_schema")
    assert not check("ph is missing in 48 rows, which leaves 592.", [profile])
    assert check("ph is missing in 47 rows.", [profile])

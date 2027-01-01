"""v1.8.9 trust round — proposals read as sentences, with the data's labels."""

from __future__ import annotations

from workbench.agent.proposal_text import proposal_lines, step_sentence
from workbench.agent.turn_messages import proposal_summary

LABELS = {"age": "年龄", "wage": "小时工资", "region": "地区"}


def _workflow(*steps: dict) -> dict:
    return {"operation_id": "operation.multi_step", "changes": {"steps": list(steps)}}


def test_a_workflow_reads_step_by_step_with_labels() -> None:
    lines = proposal_lines(
        _workflow(
            {"step_id": "keep", "operation_id": "data.subset",
             "spec": {"columns": ["wage", "age"], "filters": [{"column": "age", "op": "between", "value": [25, 55]}]}},
            {"step_id": "freq", "operation_id": "statistical.explore",
             "spec": {"operation": "tabulate", "selected_columns": ["region"], "options": {}}},
            {"step_id": "tt", "operation_id": "test.t_tests",
             "spec": {"input_mode": "frame", "column_bindings": {"columns": ["wage", "female"]}, "options": {}}},
            {"step_id": "m", "operation_id": "model.genesis",
             "spec": {"model_family": "ols", "covariance": "robust",
                      "branches": [{"branch_id": "m1", "outcome": "wage", "predictors": ["age"], "categorical": ["region"]}]}},
        ),
        LABELS,
    )
    assert lines == [
        "Keep rows where age (年龄) is between 25 and 55; columns wage (小时工资), age (年龄)",
        "Frequency table of region (地区)",
        "Welch two-sample t-test of a numeric outcome across a binary group: female, wage (小时工资)",
        "Estimate OLS: wage (小时工资) on age (年龄), C(region) (robust standard errors)",
    ]


def test_every_legacy_data_operation_has_its_own_sentence() -> None:
    assert step_sentence("data.recode", {
        "column": "age", "output": "age_group",
        "rules": [{"from": {"low": 18, "high": 39}, "to": 1}, {"from": "missing", "to": None}],
    }, LABELS) == "Recode age (年龄) into new variable age_group: 18–39 → 1, missing → missing"
    assert step_sentence("data.fill_missing", {"strategies": [{"column": "wage", "strategy": "median"}]}, LABELS) == (
        "Missing values: fill wage (小时工资) with its median"
    )
    assert step_sentence("data.merge", {
        "secondary_run_id": "r2", "secondary_node_id": "stage:raw", "secondary_artifact_id": "a", "keys": ["id"],
    }, {}) == "Merge with stage:raw of run r2 on id (left join)"


def test_metadata_edits_say_what_changes() -> None:
    lines = proposal_lines(
        {"operation_id": "metadata.edit", "changes": {"labels": {
            "variable_labels": {"age": "受访者年龄"}, "user_missing_values": {"wage": [-99]}, "value_labels": {"region": None},
        }}},
        LABELS,
    )
    assert lines == [
        "Set the label of age (年龄) to 受访者年龄",
        "Remove the value labels of region (地区)",
        "Set the missing-value codes of wage (小时工资) to [-99]",
    ]


def test_the_closing_reply_uses_the_same_sentences() -> None:
    proposal = _workflow({"step_id": "d", "operation_id": "data.dedupe", "spec": {"columns": ["id"], "keep": "first"}})
    text = proposal_summary(proposal, "en")
    assert "1. Drop rows that repeat id, keeping the first one" in text
    assert "{" not in text
    zh = proposal_summary(proposal, "zh")
    assert "id" in zh and "去重" in zh and "第一" in zh
    assert "Drop rows" not in zh and "{" not in zh


def test_experimental_fast_engine_is_visible_before_confirming_a_model_step():
    spec = {"model_family": "iv_2sls", "covariance": "robust",
            "branches": [{"branch_id": "iv", "outcome": "wage", "predictors": ["age"]}]}
    default = step_sentence("model.genesis", spec, LABELS)
    assert step_sentence("model.genesis", {**spec, "estimation_engine": "reference"}, LABELS) == default
    fast = step_sentence("model.genesis", {**spec, "estimation_engine": "fast"}, LABELS)
    assert fast == default + " · Experimental fast IV; resource acceptance pending"


def test_a_single_model_proposal_does_not_hide_the_experimental_fast_engine():
    proposal = {"operation_id": "model.genesis", "changes": {"model_params": {"model_type": "iv_2sls"}}}
    assert proposal_lines(proposal) == ["model.genesis"]
    proposal["changes"]["model_params"]["estimation_engine"] = "reference"
    assert proposal_lines(proposal) == ["model.genesis"]
    proposal["changes"]["model_params"]["estimation_engine"] = "fast"
    assert proposal_lines(proposal) == ["model.genesis · Experimental fast IV; resource acceptance pending"]

def test_show_filter_and_weight_in_exploration_approval():
    spec = {"operation": "tabulate", "selected_columns": ["score"],
            "filters": [{"column": "week", "operator": ">=", "value": 3},
                        {"column": "week", "operator": "<=", "value": 7}],
            "options": {"frequency_weight": "visits"}}
    title = step_sentence("statistical.explore", spec)
    assert "week >= 3" in title and "week <= 7" in title and "visits" in title


def test_data_steps_use_the_registered_sentences_in_both_languages():
    from workbench.data_operation_registry import data_operation_declarations

    for item in data_operation_declarations():
        text = step_sentence(item.workflow_operation_id, item.example, LABELS, zh=True)
        assert text == item.sentence(item.example, LABELS, zh=True)
        assert text != item.sentence(item.example, LABELS)
        assert "请核对" not in text and "{" not in text
    step = {"filters": [{"column": "age", "op": "between", "value": [25, 55]},
                        {"column": "region", "op": "not_in", "value": ["Keep rows", "West"]}],
            "columns": ["wage"]}
    text = step_sentence("data.subset", step, LABELS, zh=True)
    assert all(value in text for value in ("age (年龄)", "25", "55", "region (地区)", "'Keep rows'", "'West'", "wage (小时工资)"))


def test_chinese_rerun_preserves_metadata_and_parameter_values():
    proposal = {"operation_id": "model.rerun", "target": {"node_ref": "source-node"},
                "changes": {"labels": {"variable_labels": {"age": "Age label", "region": None}},
                            "cluster": "region", "x": {"old": ["age"], "new": ["age", "time"]}}}
    text = " ".join(proposal_lines(proposal, LABELS, language="zh"))
    assert all(term in text for term in ("source-node", "Age label", "移除", "region (地区)", "cluster", "['age']", "['age', 'time']"))


def test_filter_position_range_and_exclusions_are_visible_before_approval():
    subset = {"filters": [{"column": "age", "op": "ge", "value": 21}], "row_range": [2, 8]}
    for zh in (False, True):
        text = step_sentence("data.subset", subset, zh=zh)
        assert "age ≥ 21" in text and "[2, 8)" in text
        leave_out = step_sentence("data.subset", {"exclude_row_indices": [6, 9]}, zh=zh)
        assert ("排除" if zh else "Exclude") in leave_out and "6, 9" in leave_out
        kept = step_sentence("data.subset", {"row_indices": list(range(11))}, zh=zh)
        assert "…" in kept and "11" in kept

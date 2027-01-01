"""A causal-graph result states what it identifies: the direct edge, a path through other variables, and the columns
it leaves out."""
import numpy as np
import pandas as pd
import pytest

from workbench.statistical_test_causal_direction import causal_directions


def _uniform(rng, n):
    return rng.uniform(-1, 1, n)


def _chain(n=2000, seed=4):
    rng = np.random.default_rng(seed)
    x = _uniform(rng, n)
    m = 0.9 * x + _uniform(rng, n)
    return pd.DataFrame({"x_level": x, "m_level": m, "y_level": 0.9 * m + _uniform(rng, n)})


def _direct(x, y, n=2000, seed=4, covariates=0):
    rng = np.random.default_rng(seed)
    first = _uniform(rng, n)
    frame = pd.DataFrame({x: first, y: 0.9 * first + _uniform(rng, n)})
    for index in range(covariates):
        frame[f"a_long_covariate_name_{index:02d}"] = rng.uniform(-1, 1, n) ** 3
    return frame


def test_a_cause_through_another_variable_is_a_causal_relation_whatever_columns_are_in_the_graph():
    frame = _chain()
    for columns in (["x_level", "y_level"], ["x_level", "m_level", "y_level"]):
        effect = causal_directions(frame, columns, {"focus": ["x_level", "y_level"]})[0]["effect"]
        assert effect["causal_relation"] == "x_level causes y_level" and effect["causal_relation_determined"] is True
        assert sum(effect["causal_relation_share"].values()) == pytest.approx(1.0)


def test_the_total_effect_is_the_product_of_the_coefficients_along_the_path():
    effect = causal_directions(_chain(), ["x_level", "m_level", "y_level"], {"focus": ["x_level", "y_level"]})
    row = effect[0]["effect"]
    mediated = causal_directions(_chain(), ["x_level", "m_level", "y_level"], {})
    by_pair = {tuple(item["variables"]): item["effect"]["coefficient"] for item in mediated}
    direct = row["coefficient"] if row["direct_edge"] else 0.0
    path = by_pair[("x_level", "m_level")] * by_pair[("m_level", "y_level")]
    assert row["total_effect"] == pytest.approx(direct + path, rel=1e-9)
    assert "causal relation: x_level causes y_level (a directed path) in 100% of resamples, determined" in row["conclusion"]


def test_the_conclusion_leads_with_the_most_supported_direct_edge():
    effect = causal_directions(_direct("x_level", "y_level"), ["x_level", "y_level"], {})[0]["effect"]
    assert effect["most_supported_edge"] == "x_level -> y_level" and effect["most_supported_edge_determined"] is True
    assert effect["conclusion"].startswith("most supported direct edge: x_level -> y_level in ")
    assert effect["bootstrap_share"][effect["most_supported_edge"]] == max(effect["bootstrap_share"].values())


def test_prose_sorted_before_a_name_cannot_spend_the_budget_the_name_needs():
    from workbench.agent.context_tools_support.summaries_public_values import (
        _bounded_public_result_value, _PublicResultBudget)

    row = {"conclusion": "a" * 300, "definition": "b" * 300, "variables": ["x_level", "y_level"], "estimate": 0.5}
    shown = _bounded_public_result_value(row, budget=_PublicResultBudget(remaining_string_characters=320))
    assert shown["variables"] == ["x_level", "y_level"] and shown["estimate"] == 0.5
    assert list(shown)[:4] == ["conclusion", "definition", "estimate", "variables"]
    assert shown["definition"] == "b" * 6 and shown["_omitted_item_count"] == 1


def _graph_frame(n=600):
    rng = np.random.default_rng(21)
    c = _uniform(rng, n)
    frame = pd.DataFrame({"a_level": 0.9 * c + _uniform(rng, n), "b_level": 0.9 * c + _uniform(rng, n), "c_level": c})
    return frame.assign(flag=[0, 1] * (n // 2), label=["u", "v", "w"] * (n // 3), on=[True, False] * (n // 2),
                        d_level=rng.uniform(-1, 1, n) ** 3)


def test_the_workflow_step_states_the_continuous_columns_its_graph_leaves_out():
    from workbench.agent.workflow_capability_adapters import get_workflow_capability_adapter

    adapter = get_workflow_capability_adapter("statistical_test")
    raw = {"operation_id": "test.causal_direction", "input_mode": "frame",
           "column_bindings": {"columns": ["a_level", "b_level"]}, "options": {"bootstrap_replications": 50}}
    payload = adapter.execute(_graph_frame(), adapter.validate_request("test.causal_direction", raw)).payload
    [row] = payload["result"]["results"]
    assert row["effect"]["left_out_columns"] == ["c_level", "d_level"]
    assert row["effect"]["left_out_count"] == 2 and row["effect"]["graph_room"] == 18
    full = {**raw, "column_bindings": {"columns": ["a_level", "b_level", "c_level", "d_level"]}}
    [row] = adapter.execute(_graph_frame(), adapter.validate_request("test.causal_direction", full)).payload[
        "result"]["results"][:1]
    assert row["effect"]["left_out_columns"] == [] and row["effect"]["left_out_count"] == 0


def test_a_named_run_on_the_whole_table_states_the_same():
    from workbench.statistical_tests import run_named_statistical_test

    payload = run_named_statistical_test(_graph_frame(), family="causal_direction",
                                         analysis_columns=["a_level", "b_level"], bootstrap_replications=50)
    assert payload["results"][0]["effect"]["left_out_columns"] == ["c_level", "d_level"]




@pytest.mark.parametrize("family", ["causal_direction", "discrete_causal_graph", "proportions"])
def test_explicit_roles_do_not_trigger_the_automatic_matrix_scan(family, monkeypatch):
    from workbench import statistical_tests as workbench

    def unexpected(*args):
        pytest.fail("an explicitly bound analysis should use its own eligibility check")

    monkeypatch.setattr(workbench, "_statistical_columns", unexpected)
    options = {"bootstrap_replications": 50, "seed": 0}
    data = _chain(150)
    if family == "discrete_causal_graph":
        data = (data > 0).astype(int)
    if family == "proportions":
        data = pd.DataFrame({"arm": ["a", "b"] * 50, "y": [0, 1, 1, 0] * 25})
        options = {"group_column": "arm", "outcome_column": "y"}
    result = workbench.run_named_statistical_test(data, family=family, analysis_columns=list(data), **options)
    assert result["results"] and result["test_type"] == family
    if "seed" in options:
        assert result["results"][0]["effect"]["bootstrap"]["seed"] == 0


@pytest.mark.parametrize("family", ["causal_direction", "discrete_causal_graph"])
@pytest.mark.parametrize("field,value", [("bootstrap_replications", 0), ("bootstrap_replications", 49),
                                         ("bootstrap_replications", 50.5), ("seed", -1), ("seed", False),
                                         ("confidence_level", 0), ("confidence_level", 0.05),
                                         ("confidence_level", float("nan"))])
def test_graph_options_are_checked_before_execution_in_both_entry_points(family, field, value):
    from workbench.statistical_tests import TEST_FAMILIES, run_named_statistical_test
    from workbench.statistical_test_values import StatisticalTestContractError

    frame = _chain(150)
    if family == "discrete_causal_graph":
        frame = (frame > 0).astype(int)
    options = {"bootstrap_replications": 50, field: value}
    with pytest.raises(StatisticalTestContractError, match=field):
        run_named_statistical_test(frame, family=family, analysis_columns=list(frame), **options)
    with pytest.raises(ValueError, match=field):
        TEST_FAMILIES[family].request.validate_options("test." + family, list(frame), options)

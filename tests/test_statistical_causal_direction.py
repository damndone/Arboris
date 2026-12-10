"""test.causal_direction: pairwise LiNGAM likelihood ratio (Hyvarinen and Smith 2013).

Fixed-panel rounds asked which of two variables more likely causes the other; with no way to orient
a dependence, the Agent ran correlations and answered that no causal relationship exists.
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest
from scipy import integrate

from workbench.statistical_test_causal_direction import GAMMA, K1, K2, _negentropies, _ratio
from workbench.statistical_test_values import StatisticalTestContractError
from workbench.statistical_tests import TEST_FAMILIES, run_named_statistical_test


def _run(frame, columns, **options):
    return run_named_statistical_test(frame, family="causal_direction", analysis_columns=columns, **options)["results"]


def _linear(cause, noise, slope=0.8):
    return pd.DataFrame({"cause": cause, "effect": slope * cause + noise})


def test_the_entropy_constants_are_hyvarinens():
    gaussian = integrate.quad(lambda u: (np.logaddexp(u, -u) - math.log(2)) * math.exp(-u * u / 2)
                              / math.sqrt(2 * math.pi), -40, 40)[0]
    assert GAMMA == pytest.approx(gaussian, abs=5e-6)
    assert K2 == pytest.approx(36 / (8 * math.sqrt(3) - 9), abs=5e-5)
    assert K1 == 79.047


def test_negentropy_is_near_zero_for_gaussian_and_positive_otherwise():
    rng = np.random.default_rng(1)
    gaussian, uniform, laplace = rng.normal(size=200_000), rng.uniform(-1, 1, 200_000), rng.laplace(size=200_000)
    columns = np.column_stack([(values - values.mean()) / values.std() for values in (gaussian, uniform, laplace)])
    negentropy = _negentropies(columns)
    assert abs(negentropy[0]) < 1e-3 and negentropy[1] > 0.01 and negentropy[2] > 0.01


def test_the_ratio_equals_the_entropy_form_of_the_paper():
    rng = np.random.default_rng(2)
    x = rng.uniform(-1, 1, 3000)
    y = 0.7 * x + rng.uniform(-1, 1, 3000)

    def entropy(u):
        u = (u - u.mean()) / u.std()
        return ((1 + math.log(2 * math.pi)) / 2 - K1 * (np.mean(np.log(np.cosh(u))) - GAMMA) ** 2
                - K2 * np.mean(u * np.exp(-u * u / 2)) ** 2)

    sx, sy = (x - x.mean()) / x.std(), (y - y.mean()) / y.std()
    rho = np.mean(sx * sy)
    expected = entropy(sy) + entropy(sx - rho * sy) - entropy(sx) - entropy(sy - rho * sx)
    assert _ratio(x, y)[1] == pytest.approx(expected, rel=1e-10)


@pytest.mark.parametrize("draw", [
    lambda rng, n: rng.uniform(-1, 1, n),
    lambda rng, n: rng.laplace(size=n),
    lambda rng, n: rng.exponential(size=n),
])
@pytest.mark.parametrize("seed", [3, 4, 5])
def test_a_known_direction_is_recovered_under_non_gaussian_disturbances(draw, seed):
    rng = np.random.default_rng(seed)
    frame = _linear(draw(rng, 2000), draw(rng, 2000))
    forward = _run(frame, ["cause", "effect"])[0]
    assert forward["effect"]["favored_direction"] == "cause -> effect"
    assert forward["effect"]["direction_determined"] is True and forward["effect"]["ci_lower"] > 0
    backward = _run(frame, ["effect", "cause"])[0]
    assert backward["effect"]["favored_direction"] == "cause -> effect"
    assert backward["statistic"] == pytest.approx(-forward["statistic"], rel=1e-12)


def test_gaussian_disturbances_leave_the_direction_undetermined():
    undetermined = 0
    for seed in range(10):
        rng = np.random.default_rng(100 + seed)
        row = _run(_linear(rng.normal(size=1500), rng.normal(size=1500)), ["cause", "effect"])[0]
        undetermined += not row["effect"]["direction_determined"]
        assert "not determined" in row["effect"]["conclusion"] or row["effect"]["direction_determined"]
    assert undetermined >= 8


def test_the_result_is_reproducible_and_reports_its_parts():
    rng = np.random.default_rng(6)
    frame = _linear(rng.uniform(-1, 1, 500), rng.uniform(-1, 1, 500))
    frame.loc[[3, 7], "effect"] = np.nan
    first = _run(frame, ["cause", "effect"], bootstrap_replications=300, seed=11, confidence_level=0.9)[0]
    assert first == _run(frame, ["cause", "effect"], bootstrap_replications=300, seed=11, confidence_level=0.9)[0]
    effect = first["effect"]
    assert first["nobs"] == 498 and first["rows_dropped_missing"] == 2
    assert effect["bootstrap"]["replications"] == 300 and effect["confidence_level"] == 0.9
    assert effect["dependence"]["pearson_r"] == pytest.approx(frame.dropna().corr().iloc[0, 1], rel=1e-9)
    assert set(effect["negentropy"]) >= {"cause", "effect", "residual of effect on cause", "residual of cause on effect"}
    assert len(first["assumptions"]) == 4 and 0 < first["p_value"] <= 1


def test_every_pair_of_the_named_columns_is_oriented():
    rng = np.random.default_rng(7)
    a = rng.uniform(-1, 1, 800)
    frame = pd.DataFrame({"a": a, "b": a + rng.uniform(-1, 1, 800), "c": rng.uniform(-1, 1, 800)})
    rows = _run(frame, ["a", "b", "c"], bootstrap_replications=200)
    assert [row["variables"] for row in rows] == [["a", "b"], ["a", "c"], ["b", "c"]]


@pytest.mark.parametrize("frame,columns,message", [
    (pd.DataFrame({"x": range(20), "y": range(20)}), ["x", "y"], "at least 30 complete rows"),
    (pd.DataFrame({"x": np.arange(40.0), "y": np.ones(40)}), ["x", "y"], "constant column: y"),
    (pd.DataFrame({"x": np.arange(40.0), "y": 2 * np.arange(40.0) + 1}), ["x", "y"], "exact linear function"),
    (pd.DataFrame({"x": np.arange(40.0), "y": ["a", "b"] * 20}), ["x", "y"], "not numeric: y"),
    (pd.DataFrame({name: np.arange(40.0) for name in "abcdefghi"}), list("abcdefghi"), "2 to 8"),
])
def test_refusals_name_the_cause(frame, columns, message):
    with pytest.raises(StatisticalTestContractError, match=message):
        _run(frame, columns)


def test_the_automatic_matrix_does_not_run_it():
    from workbench.statistical_tests import run_statistical_tests

    assert TEST_FAMILIES["causal_direction"].automatic is False
    rng = np.random.default_rng(8)
    results = run_statistical_tests(_linear(rng.uniform(size=100), rng.uniform(size=100)),
                                    analysis_columns=["cause", "effect"])
    assert "causal_direction" not in results


def test_the_workflow_step_runs_it_and_preflight_refuses_a_text_column():
    from workbench.agent.workflow_capability_adapters import (
        WorkflowCapabilityAdapterError, get_workflow_capability_adapter, preflight_statistical,
        workflow_capability_request_schema)

    adapter = get_workflow_capability_adapter("statistical_test")
    rng = np.random.default_rng(9)
    frame = _linear(rng.laplace(size=1000), rng.laplace(size=1000)).assign(label=["u", "v"] * 500)
    raw = {"operation_id": "test.causal_direction", "input_mode": "frame",
           "column_bindings": {"columns": ["effect", "cause"]}, "options": {"bootstrap_replications": 200}}
    request = adapter.validate_request("test.causal_direction", raw)
    payload = adapter.execute(frame, request).payload
    row = payload["result"]["results"][0]
    assert payload["family"] == "causal_direction" and row["effect"]["favored_direction"] == "cause -> effect"
    with pytest.raises(WorkflowCapabilityAdapterError, match="not numeric: label"):
        preflight_statistical(frame, {**raw, "column_bindings": {"columns": ["cause", "label"]}})
    options = workflow_capability_request_schema("statistical_test", operation_id="test.causal_direction")[
        "properties"]["options"]["properties"]
    assert set(options) == {"bootstrap_replications", "seed", "confidence_level"}


def test_large_samples_use_a_scaled_m_out_of_n_bootstrap_that_matches_the_full_one(monkeypatch):
    import workbench.statistical_test_causal_direction as module

    rng = np.random.default_rng(10)
    frame = _linear(rng.uniform(-1, 1, 20_000), rng.uniform(-1, 1, 20_000), slope=0.5)
    full = _run(frame, ["cause", "effect"], bootstrap_replications=400)[0]["effect"]
    monkeypatch.setattr(module, "MAX_RESAMPLE_ROWS", 4_000)
    scaled = _run(frame, ["cause", "effect"], bootstrap_replications=400)[0]["effect"]
    assert full["bootstrap"]["method"] == "percentile bootstrap"
    assert scaled["bootstrap"]["resample_rows"] == 4_000 and "sqrt(4000/20000)" in scaled["bootstrap"]["method"]
    assert scaled["likelihood_ratio"] == full["likelihood_ratio"]
    width = full["ci_upper"] - full["ci_lower"]
    assert scaled["ci_upper"] - scaled["ci_lower"] == pytest.approx(width, rel=0.25)


def test_resamples_that_leave_a_column_constant_are_refused():
    frame = pd.DataFrame({"x": [1.0] + [0.0] * 39, "y": np.linspace(0, 1, 40)})
    with pytest.raises(StatisticalTestContractError, match="too few distinct values"):
        _run(frame, ["x", "y"])

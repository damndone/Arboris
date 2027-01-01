"""test.causal_direction: DirectLiNGAM over every named variable (Shimizu et al. 2011).

Fixed-panel rounds asked which of two variables more likely causes the other. With no way to orient a
dependence the Agent answered that no causal relationship exists; a first, pairwise version then called
a dependence through a common cause an effect, and oriented binary symptoms (panel qr55-ask-1e934f04).
"""
from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest
from scipy import integrate
from statsmodels.stats.multitest import multipletests

from workbench.statistical_test_causal_direction import GAMMA, K1, K2, _edges, _holm, _negentropies, causal_order
from workbench.statistical_test_values import StatisticalTestContractError
from workbench.statistical_tests import TEST_FAMILIES, run_named_statistical_test


def _run(frame, columns, **options):
    return run_named_statistical_test(frame, family="causal_direction", analysis_columns=columns, **options)["results"]


def _uniform(rng, n):
    return rng.uniform(-1, 1, n)


def _confounded(seed, n=3000):
    rng = np.random.default_rng(seed)
    common = _uniform(rng, n)
    x = 0.8 * common + _uniform(rng, n)
    y = 0.7 * common + _uniform(rng, n)
    return pd.DataFrame({"x": x, "y": y, "z": 0.9 * y + _uniform(rng, n), "c": common})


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


@pytest.mark.parametrize("draw", [_uniform, lambda rng, n: rng.laplace(size=n), lambda rng, n: rng.exponential(size=n)])
@pytest.mark.parametrize("permutation", [(0, 1, 2), (2, 0, 1), (1, 2, 0)])
def test_the_causal_order_of_a_chain_is_recovered_whatever_the_column_order(draw, permutation):
    rng = np.random.default_rng(3)
    x = draw(rng, 3000)
    y = 0.8 * x + draw(rng, 3000)
    z = -0.6 * y + draw(rng, 3000)
    data = np.column_stack((x, y, z))[:, list(permutation)]
    assert [permutation[index] for index in causal_order(data)] == [0, 1, 2]


def test_a_common_cause_gives_no_direct_edge_and_true_edges_are_determined():
    rows = {tuple(row["variables"]): row["effect"] for row in _run(_confounded(4), ["x", "y", "z", "c"])}
    assert rows[("x", "y")]["direct_edge"] is None and rows[("x", "y")]["direction_determined"] is True
    assert "runs through the other variables" in rows[("x", "y")]["conclusion"]
    assert rows[("x", "c")]["direct_edge"] == "c -> x" and rows[("x", "c")]["direction_determined"] is True
    assert rows[("y", "z")]["direct_edge"] == "y -> z" and rows[("y", "z")]["direction_determined"] is True
    assert rows[("y", "c")]["direct_edge"] == "c -> y"


def test_without_the_common_cause_the_pair_is_oriented_and_its_assumption_is_stated():
    row = _run(_confounded(4), ["x", "y"])[0]
    assert row["effect"]["direct_edge"] is not None and row["effect"]["conditioned_on"] == []
    assert any("common cause must be among the analysis columns" in text for text in row["assumptions"])


def test_independent_variables_have_no_direct_edge():
    rng = np.random.default_rng(5)
    row = _run(pd.DataFrame({"a": _uniform(rng, 2000), "b": _uniform(rng, 2000)}), ["a", "b"])[0]
    assert row["effect"]["direct_edge"] is None and row["effect"]["dependence"]["p_value"] > 0.01


def test_gaussian_disturbances_leave_the_direction_undetermined():
    undetermined = 0
    for seed in range(8):
        rng = np.random.default_rng(100 + seed)
        x = rng.normal(size=1500)
        row = _run(pd.DataFrame({"x": x, "y": 0.8 * x + rng.normal(size=1500)}), ["x", "y"])[0]
        assert row["effect"]["direct_edge"] is not None
        undetermined += not row["effect"]["direction_determined"]
    assert undetermined >= 6


def test_edges_are_ols_on_causal_predecessors_with_holm_p_values():
    import statsmodels.api as sm

    frame = _confounded(6, n=800)
    data = frame.to_numpy()
    order = [3, 0, 1, 2]
    coefficient, p_value = _edges(data, order)
    raw, cells = [], []
    for position in range(1, 4):
        target, causes = order[position], order[:position]
        fit = sm.OLS(data[:, target], sm.add_constant(data[:, causes])).fit()
        for slot, cause in enumerate(causes, start=1):
            assert coefficient[target, cause] == pytest.approx(fit.params[slot], rel=1e-9, abs=1e-12)
            raw.append(fit.pvalues[slot])
            cells.append((target, cause))
    holm = multipletests(raw, method="holm")[1]
    assert [p_value[cell] for cell in cells] == pytest.approx(list(holm), rel=1e-9, abs=1e-300)
    assert list(_holm(np.asarray(raw))) == pytest.approx(list(holm), rel=1e-12, abs=1e-300)


def test_focus_reports_one_pair_and_the_result_is_reproducible():
    frame = _confounded(7, n=600)
    frame.loc[[3, 7], "z"] = np.nan
    first = _run(frame, ["x", "y", "z", "c"], focus=["y", "x"], bootstrap_replications=60, seed=11)
    assert first == _run(frame, ["x", "y", "z", "c"], focus=["y", "x"], bootstrap_replications=60, seed=11)
    [row] = first
    effect = row["effect"]
    assert row["variables"] == ["y", "x"] and row["nobs"] == 598 and row["rows_dropped_missing"] == 2
    assert effect["graph_context"] == ["z", "c"] and sorted(effect["causal_order"]) == ["c", "x", "y", "z"]
    order = effect["causal_order"]
    end = max(order.index("x"), order.index("y"))
    assert effect["conditioned_on"] == [name for name in order[:end] if name not in {"x", "y"}]
    assert effect["bootstrap"]["replications"] == 60
    assert sum(effect["bootstrap_share"].values()) == pytest.approx(1.0)
    assert len(_run(frame, ["x", "y", "z", "c"], bootstrap_replications=60)) == 6


def test_large_samples_say_the_bootstrap_draws_fewer_rows(monkeypatch):
    import workbench.statistical_test_causal_direction as module

    monkeypatch.setattr(module, "MAX_RESAMPLE_ROWS", 500)
    effect = _run(_confounded(8, n=2000), ["x", "y"], bootstrap_replications=50)[0]["effect"]
    assert effect["bootstrap"]["resample_rows"] == 500 and "500 of the 2000 rows" in effect["bootstrap"]["method"]


def test_resamples_that_cannot_be_fitted_are_refused(monkeypatch):
    import workbench.statistical_test_causal_direction as module

    real = module._graph
    calls = []

    def failing(data, alpha):
        calls.append(1)
        if len(calls) > 1:
            raise np.linalg.LinAlgError("singular")
        return real(data, alpha)

    monkeypatch.setattr(module, "_graph", failing)
    with pytest.raises(StatisticalTestContractError, match="cannot bootstrap the graph"):
        module.causal_directions(_confounded(9, n=300), ["x", "y"], {"bootstrap_replications": 50})


@pytest.mark.parametrize("frame,columns,options,message", [
    (pd.DataFrame({"x": np.arange(20.0), "y": np.arange(20.0) ** 2}), ["x", "y"], {}, "at least 30 rows"),
    (pd.DataFrame({"x": np.arange(40.0), "y": np.ones(40)}), ["x", "y"], {}, r"constant \(one value in every row\): y"),
    (pd.DataFrame({"x": np.arange(40.0), "y": [0, 1] * 20}), ["x", "y"], {}, r"binary \(two distinct values\): y"),
    (pd.DataFrame({"x": np.arange(40.0), "y": 2 * np.arange(40.0) + 1}), ["x", "y"], {}, "exact linear function"),
    (pd.DataFrame({"x": np.arange(40.0), "y": ["a", "b", "c", "d"] * 10}), ["x", "y"], {}, "not numeric: y"),
    (pd.DataFrame({f"c{index}": np.arange(40.0) * (index + 1) for index in range(21)}), [f"c{index}" for index in range(21)],
     {}, "2 to 20"),
    (pd.DataFrame({"x": np.arange(40.0), "y": np.arange(40.0) ** 2}), ["x", "y"], {"focus": ["x", "x"]},
     "focus names two different"),
])
def test_refusals_name_the_cause(frame, columns, options, message):
    from workbench.statistical_test_causal_direction import DiscreteInputs, causal_directions

    with pytest.raises(StatisticalTestContractError, match=message) as exc:
        causal_directions(frame, columns, options)
    if isinstance(exc.value, DiscreteInputs):
        assert _run(frame, columns, **options)[0]["status"] == "refused"
    else:
        with pytest.raises(StatisticalTestContractError, match=message):
            _run(frame, columns, **options)


def test_the_automatic_matrix_does_not_run_it():
    from workbench.statistical_tests import run_statistical_tests

    assert TEST_FAMILIES["causal_direction"].automatic is False
    results = run_statistical_tests(_confounded(10, n=100), analysis_columns=["x", "y"])
    assert "causal_direction" not in results


@pytest.mark.parametrize("second,blocked,alternatives", [
    ([False, False, True, True], ["a", "b"], ["test.discrete_causal_graph", "test.chi_square", "test.fisher_exact"]),
    (["red", "blue", "green", "red"], ["a", "b"], ["test.discrete_causal_graph", "test.chi_square"]),
    (range(40), ["a"], ["test.t_tests", "test.nonparametric"]),
])
def test_discrete_direction_returns_no_edge_or_estimate(second, blocked, alternatives):
    from workbench.agent.workflow_capability_adapters import get_workflow_capability_adapter, preflight_statistical

    frame = pd.DataFrame({"a": [0, 1] * 20, "b": list(second) * (40 // len(second))})
    raw = {"operation_id": "test.causal_direction", "input_mode": "frame",
           "column_bindings": {"columns": ["a", "b"]}, "options": {}}
    adapter = get_workflow_capability_adapter("statistical_test")
    preflight_statistical(frame, raw)
    result = adapter.execute(frame, adapter.validate_request(raw["operation_id"], raw)).payload["result"]
    [row] = result["results"]
    assert row["status"] == "refused" and set(row["incompatible_columns"]) == set(blocked)
    assert row["alternatives"] == alternatives and all(name[5:] in TEST_FAMILIES for name in alternatives)
    assert "binary (two distinct values): a" in row["reason"] and "cannot identify direction" in row["warnings"][0]
    assert not {"effect", "statistic", "p_value"} & row.keys() and result["correction_method"] == "not_applicable"


def test_the_workflow_step_runs_it_and_preflight_checks_focus():
    from workbench.agent.workflow_capability_adapters import (
        WorkflowCapabilityAdapterError, get_workflow_capability_adapter, preflight_statistical,
        workflow_capability_request_schema)

    adapter = get_workflow_capability_adapter("statistical_test")
    frame = _confounded(11, n=1000).assign(flag=[0, 1] * 500)
    raw = {"operation_id": "test.causal_direction", "input_mode": "frame",
           "column_bindings": {"columns": ["x", "y", "c"]}, "options": {"focus": ["x", "y"], "bootstrap_replications": 50}}
    request = adapter.validate_request("test.causal_direction", raw)
    payload = adapter.execute(frame, request).payload
    [row] = payload["result"]["results"]
    assert payload["family"] == "causal_direction"
    assert row["effect"]["direct_edge"] is None or row["effect"]["direction_determined"] is False
    with pytest.raises(WorkflowCapabilityAdapterError, match="focus"):
        preflight_statistical(frame, {**raw, "column_bindings": {"columns": ["x", "flag"]},
                                     "options": {"focus": ["x", "x"]}})
    options = workflow_capability_request_schema("statistical_test", operation_id="test.causal_direction")[
        "properties"]["options"]["properties"]
    assert set(options) == {"focus", "bootstrap_replications", "seed", "confidence_level"}


def test_original_sample_has_one_predecessor_fit_and_bootstrap_keeps_its_seed(monkeypatch):
    from workbench import statistical_test_causal_direction as subject

    frame = _confounded(8, 160)
    original = subject._edges
    calls = []

    def record(data, order):
        calls.append(len(data))
        return original(data, order)

    monkeypatch.setattr(subject, "_edges", record)
    row = _run(frame, list(frame), seed=43, focus=["y", "x"], bootstrap_replications=53)[0]
    assert row["effect"]["bootstrap"]["replications"] == 53
    assert len(calls) == 54, "Reuse the observed graph coefficients instead of fitting the sample twice"


@pytest.mark.parametrize("width", [2, 3, 6, 20])
def test_native_order_matches_direct_lingam_without_mutating_rows(width):
    from workbench.native_causal_graph import direct_lingam_order

    rng = np.random.default_rng(101 + width)
    data = rng.exponential(size=(321, width))
    for j in range(1, width):
        data[:, j] += 0.6 * data[:, j - 1]
    original = data.copy()
    for case in data, data[::-1], np.asfortranarray(data), data[:, ::-1]:
        assert direct_lingam_order(case) == causal_order(case)
    np.testing.assert_array_equal(data, original)


def test_native_order_rejects_unsupported_or_undefined_designs():
    from workbench.native_causal_graph import direct_lingam_order

    x = np.arange(50.0)
    for case in (x, x[:, None], np.ones((50, 21)), np.column_stack((x, x + 3)), np.column_stack((x, x * 0)),
                 np.column_stack((x, x ** 2))[:29], np.column_stack((x, np.full_like(x, np.inf)))):
        with pytest.raises(ValueError):
            direct_lingam_order(case)


def test_all_predecessors_share_one_tail_probability_call(monkeypatch):
    from workbench import statistical_test_causal_direction as subject

    data = np.random.default_rng(99).normal(size=(120, 20))
    order = list(reversed(range(20)))
    sf = subject.stats.t.sf
    calls = []

    def record(statistic, df):
        calls.append(np.size(statistic))
        return sf(statistic, df)

    monkeypatch.setattr(subject.stats.t, "sf", record)
    coefficients, adjusted = _edges(data, order)
    assert np.isfinite(coefficients).all() and np.isfinite(adjusted).all()
    assert calls == [190]


@pytest.mark.parametrize("width", [2, 3, 6])
def test_native_order_refuses_unresolved_contenders_at_any_step(width):
    from workbench.native_causal_graph import direct_lingam_order

    rng = np.random.default_rng(91)
    sample = rng.exponential(size=(67, width))
    sample[:, 1:] += 0.6 * sample[:, :1] if width > 2 else 0
    both = np.vstack((sample, sample[:, [*range(width - 2), width - 1, width - 2]]))
    for data in both, both[::-1, ::-1], both[rng.permutation(len(both))], np.ldexp(both, np.arange(width) * 200 - 600):
        with pytest.raises(ValueError, match="no unique causal order"):
            direct_lingam_order(data)


def test_native_order_does_not_manufacture_direction_from_a_rounding_step():
    from workbench.native_causal_graph import direct_lingam_order

    a = np.random.default_rng(31).standard_t(5, size=(70, 2))
    data = np.vstack((a, a[:, ::-1]))
    data[0, 0] = np.nextafter(data[0, 0], np.inf)
    with pytest.raises(ValueError, match="no unique causal order"):
        direct_lingam_order(data)


@pytest.mark.parametrize("width", [2, 5, 12])
def test_native_order_is_equivariant_under_row_order_column_order_and_units(width):
    from workbench.native_causal_graph import direct_lingam_order

    rng = np.random.default_rng(800 + width)
    data = rng.exponential(size=(384, width))
    for i in range(1, width):
        data[:, i] += 0.7 * data[:, i - 1]
    expected = causal_order(data)
    before = data.copy()
    for _ in range(4):
        column = rng.permutation(width)
        units = np.linspace(-950, 950, width, dtype=int)
        x = np.ldexp(data[rng.permutation(len(data))][:, column], units)
        assert column[direct_lingam_order(x)].tolist() == expected
    np.testing.assert_array_equal(data, before)


def test_native_order_near_ties_match_independent_high_precision_residuals():
    import mpmath as mp
    from workbench.native_causal_graph import direct_lingam_order

    def entropy(values):
        centered = values - mp.ones(n, 1) * (mp.fsum(values) / n)
        z = centered / mp.sqrt(mp.fdot(centered, centered) / n)
        first = mp.fsum(mp.log(mp.cosh(u)) for u in z) / n - mp.mpf("0.37457")
        second = mp.fsum(u * mp.exp(-u**2 / 2) for u in z) / n
        return -mp.mpf("79.047") * first**2 - mp.mpf("7.4129") * second**2

    def residue(x, y):
        design = mp.matrix([[1, a] for a in x])
        beta, _ = mp.qr_solve(design, y)
        return y - design * beta

    with mp.workdps(70):
        rng = np.random.default_rng(107)
        for noise in (rng.exponential, rng.laplace, rng.normal):
            a = noise(size=(40, 2))
            data = np.vstack((a, a[:, ::-1]))
            n = len(data)
            data[0, 0] += 2.0**-22
            x, y = (mp.matrix(column) for column in data.T)
            contrast = entropy(y) + entropy(residue(y, x)) - entropy(x) - entropy(residue(x, y))
            assert contrast
            expected = [0, 1] if contrast > 0 else [1, 0]
            assert direct_lingam_order(data) == direct_lingam_order(data[::-1]) == expected
            assert direct_lingam_order(data[:, ::-1]) == expected[::-1]


@pytest.mark.parametrize("width", [2, 3, 8, 20])
def test_legacy_order_residuals_share_one_workspace_without_changing_any_bits(width, monkeypatch):
    from workbench import statistical_test_causal_direction as subject

    data = np.random.default_rng(177).normal(size=(513, width))
    data[:, -1] += 1e4 * data[:, 0]
    original = subject._negentropies
    for array in data, np.asfortranarray(data), data[::-2, ::-1]:
        standardized = subject._standardized(array)
        rho = np.clip(standardized.T @ standardized / len(array), -1.0, 1.0)
        seen = []

        def compare(block):
            if block.shape[1] != width:
                i = len(seen)
                others = [j for j in range(width) if j != i]
                scale = np.sqrt(1 - rho[i, others] ** 2)
                expected = (standardized[:, [i]] - rho[i, others] * standardized[:, others]) / scale
                assert block.flags.f_contiguous and not block.flags.writeable
                assert block.tobytes() == expected.tobytes()
                seen.append(block)
            return original(block)

        monkeypatch.setattr(subject, "_negentropies", compare)
        subject._scores(array)
        assert len(seen) == width and all(buffer is seen[0] for buffer in seen)


def test_legacy_residual_binding_rejects_mismatched_input_before_native_access():
    from workbench.native_causal_graph import legacy_residual_entropies

    x = np.ones((45, 3))
    for invalid in (np.ones((2, 2)), np.ones(3), np.ones((4, 3)), 1j * np.eye(3)):
        with pytest.raises(ValueError):
            legacy_residual_entropies(x, invalid, _negentropies)
    with pytest.raises(ValueError):
        legacy_residual_entropies(1j * x, np.eye(3), _negentropies)


def test_native_independent_margins_have_no_order_even_if_rescaling_rounds_differently():
    from workbench.native_causal_graph import direct_lingam_order

    rng = np.random.default_rng(0)
    for _ in range(256):
        left, right = rng.exponential(size=(2, 6))
        data = np.array(np.meshgrid(left, right)).reshape(2, -1).T
        with pytest.raises(ValueError, match="no unique causal order"):
            direct_lingam_order(data)


def test_native_unresolved_last_step_does_not_publish_a_partial_order():
    from workbench import native_causal_graph as native

    rng = np.random.default_rng(13)
    root, x, y = rng.exponential(size=(3, 120))
    children = np.column_stack((root, root + x, root + y))
    data = np.asfortranarray(np.vstack((children, children[:, [0, 2, 1]])))
    assert causal_order(data)[0] == 0
    sentinel = np.full(3, 99, dtype=np.uintp)
    status = native._library().arboris_direct_lingam_order(
        data.ctypes.data_as(native._DOUBLE), *data.shape, sentinel.ctypes.data_as(native._INDICES))
    assert status == 4
    assert sentinel.tolist() == [99, 99, 99]

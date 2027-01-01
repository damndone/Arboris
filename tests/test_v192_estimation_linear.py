"""Named OLS and analytic WLS against an independent 60-digit moment solve.

Compare all OLS HC3 entries with a 60-decimal-digit reference."""

import json
from pathlib import Path

import mpmath as mp
import numpy as np
import pandas as pd
import pytest


@pytest.mark.parametrize("weighted", [False, True])
def test_named_linear_coefficients_and_sample(weighted):
    from workbench.estimation_v2.linear import fit_linear_frame

    data = pd.DataFrame({"z": [4, 0, 7, 2, 3, 9, 1], "x": [2, 8, 5, 1, 6, 3, 9],
                         "y": [1, 5, 2, np.nan, 7, 4, -3], "w": [.5, 3, 0, 1, 2, 7, 4],
                         "unused": np.nan}, index=[10] * 7)
    rows = [0, 1, 4, 5, 6] if weighted else [0, 1, 2, 4, 5, 6]
    selected = data.iloc[rows]
    with mp.workdps(60):
        design = mp.matrix([[1, float(z), float(x)] for z, x in zip(selected.z, selected.x)])
        weights = mp.diag(selected.w.tolist() if weighted else [1] * len(rows))
        expected = mp.lu_solve(design.T * weights * design,
                               design.T * weights * mp.matrix(selected.y.tolist()))
    fit = fit_linear_frame(data, y="y", regressors=["z", "x"],
                           analytic_weight="w" if weighted else None)
    assert fit.names == ("Intercept", "z", "x")
    assert fit.residual_df == len(rows) - 3
    np.testing.assert_array_equal(fit.row_positions, rows)
    np.testing.assert_allclose(fit.coefficients, [float(v) for v in expected], rtol=1e-12, atol=0)


def test_linear_refuses_numerically_dependent_regressors():
    from workbench.estimation_v2.linear import fit_linear_frame

    x = np.arange(10.)
    data = pd.DataFrame({"x": x, "almost_x": np.nextafter(x, np.inf), "y": x**2})
    with pytest.raises(ValueError, match="rank deficient"):
        fit_linear_frame(data, y="y", regressors=["almost_x", "x"])


@pytest.mark.parametrize("weight", [-1., np.inf])
def test_linear_refuses_invalid_analytic_weights(weight):
    from workbench.estimation_v2.linear import fit_linear_frame

    data = pd.DataFrame({"x": [1, 2, 3], "y": [3, 2, 4], "w": [1, weight, 2]})
    with pytest.raises(ValueError, match="weight"):
        fit_linear_frame(data, y="y", regressors=["x"], analytic_weight="w")


def test_linear_weight_and_predictor_units_and_row_order():
    from workbench.estimation_v2.linear import fit_linear_frame

    data = pd.DataFrame({"x": [-2., 0., 5., 4., -1.], "y": [3., 5., 6., 2., 8.],
                         "w": [.25, 2., .5, 4., 8.]})
    def estimate(frame):
        return fit_linear_frame(frame, y="y", regressors=["x"], analytic_weight="w").coefficients

    coefficients = estimate(data)
    scaled = data.iloc[::-1].assign(x=lambda d: d.x * 1e-20, w=lambda d: d.w * 1e200)
    np.testing.assert_allclose(estimate(scaled) * [1, 1e-20], coefficients, rtol=1e-12, atol=0)


def test_named_ols_hc3_in_original_units_and_column_order(monkeypatch):
    from workbench.estimation_v2.linear import fit_ols_inference_frame

    data = pd.DataFrame({"z": [200, 0, 400, 100, -500, 300, 0, 200],
                         "x": [.25, -.5, .75, .25, -.25, .5, 1, -.75],
                         "y": [2, 4, 1, np.nan, 3, 7, -2, 5],
                         "irrelevant": np.nan}, index=[2] * 8)
    complete = data.dropna(subset=["y"])
    fit = fit_ols_inference_frame(data, y="y", regressors=["z", "x"])
    assert fit.names == ("Intercept", "z", "x")
    np.testing.assert_array_equal(fit.row_positions, [0, 1, 2, 4, 5, 6, 7])
    with mp.workdps(60):
        x = mp.matrix([[1, a, b] for a, b in zip(complete.z, complete.x)])
        y = mp.matrix(complete.y.tolist())
        bread = (x.T * x) ** -1
        projection = bread * x.T
        hat = x * projection
        residual = y - hat * y
        adjusted = mp.diag([(residual[i] / (1 - hat[i, i])) ** 2 for i in range(x.rows)])
        expected = bread * x.T * adjusted * x * bread
        hats = [float(hat[i, i]) for i in range(x.rows)]
    from workbench.estimation_v2.linear import fit_robust_ols
    import statsmodels.formula.api as smf

    model = smf.ols("y ~ z + x", data)
    empty = np.empty

    def reject_dense_scores(shape, *args, **kwargs):
        assert not isinstance(shape, tuple) or shape != model.exog.shape
        return empty(shape, *args, **kwargs)

    with monkeypatch.context() as guard:
        guard.setattr(np, "empty", reject_dense_scores)
        plain, reported = fit_robust_ols(model)
    from workbench.inference import sandwich_covariance
    dense = sandwich_covariance(fit.scores, fit.inverse_bread, "HC1")
    np.testing.assert_array_equal(reported.cov_params().view(np.uint64), dense.view(np.uint64))
    np.testing.assert_allclose(model.pinv_wexog, np.array(projection.tolist(), float), rtol=1e-12, atol=0)
    np.testing.assert_array_equal(plain.params, reported.params)
    np.testing.assert_allclose(fit.leverage, hats, rtol=1e-12, atol=0)
    np.testing.assert_allclose(fit.hc3_covariance(), np.array(expected.tolist(), float),
                               rtol=1e-12, atol=0)


def test_ols_hc3_undefined_unit_leverage_keeps_point_estimate():
    from workbench.estimation_v2.linear import fit_ols_inference_frame

    data = pd.DataFrame({"singleton": [0, 0, 0, 1], "y": [1, 3, 2, 7]})
    fit = fit_ols_inference_frame(data, y="y", regressors=["singleton"])
    np.testing.assert_allclose(fit.coefficients, [2, 5], rtol=1e-12)
    with pytest.raises(ValueError, match="leverage"):
        fit.hc3_covariance()


def test_ols_inference_refuses_rank_deficient_design():
    from workbench.estimation_v2.linear import fit_ols_inference_frame

    data = pd.DataFrame({"x": [0, 1, 2, 3], "z": [3, 5, 7, 9], "y": [2, 3, 2, 7]})
    with pytest.raises(ValueError, match="rank deficient"):
        fit_ols_inference_frame(data, y="y", regressors=["x", "z"])


def test_named_ols_hc3_against_archived_r_and_stata():
    import statsmodels.formula.api as smf
    from workbench.estimation_v2.linear import fit_robust_ols
    from workbench.estimation_v2.linear import fit_ols_inference_frame

    fixture = Path(__file__).parents[1] / "docs/superpowers/evaluations/2026-11-21-v1.9.2-inference-validation-ols.json"
    expected = json.loads(fixture.read_text())
    i = np.arange(1, 18)
    data = pd.DataFrame({"x": (7*i) % 13 - 6, "y": (3*i*i + 2*i) % 19 - 8})
    covariance = fit_ols_inference_frame(data, y="y", regressors=["x"]).hc3_covariance()
    _, robust = fit_robust_ols(smf.ols("y ~ x", data))
    for source in ("R", "Stata"):
        np.testing.assert_allclose(robust.cov_params(), np.array(expected[source]["HC1"], float).reshape(2, 2),
                                   rtol=1e-10, atol=0)
        np.testing.assert_allclose(covariance, np.array(expected[source]["HC3"], float).reshape(2, 2),
                                   rtol=1e-10, atol=0)


def test_product_fit_rejects_numerically_perfect_data_before_reporting_hc1():
    import statsmodels.formula.api as smf
    from workbench.estimation_v2.linear import fit_robust_ols

    with pytest.raises(ValueError, match="residual variation"):
        fit_robust_ols(smf.ols("y ~ x", pd.DataFrame({"x": range(20), "y": np.arange(20) * 2 + 1})))

"""Compare all OLS HC3 entries with a 60-decimal-digit reference."""
import json
from pathlib import Path

import mpmath as mp
import numpy as np
import pandas as pd
import pytest


def test_named_ols_hc3_in_original_units_and_column_order():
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
        hat = x * bread * x.T
        residual = y - hat * y
        adjusted = mp.diag([(residual[i] / (1 - hat[i, i])) ** 2 for i in range(x.rows)])
        expected = bread * x.T * adjusted * x * bread
        hats = [float(hat[i, i]) for i in range(x.rows)]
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
    from workbench.estimation_v2.linear import fit_ols_inference_frame

    fixture = Path(__file__).parents[1] / "docs/superpowers/evaluations/2026-11-21-v1.9.2-inference-validation-ols.json"
    expected = json.loads(fixture.read_text())
    i = np.arange(1, 18)
    data = pd.DataFrame({"x": (7*i) % 13 - 6, "y": (3*i*i + 2*i) % 19 - 8})
    covariance = fit_ols_inference_frame(data, y="y", regressors=["x"]).hc3_covariance()
    for source in ("R", "Stata"):
        np.testing.assert_allclose(covariance, np.array(expected[source]["HC3"], float).reshape(2, 2),
                                   rtol=1e-10, atol=0)

"""Named OLS and analytic WLS against an independent 60-digit moment solve."""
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

"""Covariance version 2 is accurate on ill-conditioned designs; version 1 keeps its released bits."""
from fractions import Fraction
from types import SimpleNamespace

import mpmath
import numpy as np
import pandas as pd
import pytest
import statsmodels.api as sm

from test_native_ols_chain import exact_hc1, exact_inverse
from workbench.estimation_v2 import poisson_product
from workbench.estimation_v2.iv import first_stages_frame
from workbench.estimation_v2.linear import design_projection, fit_robust_ols
from workbench.inference import hc_covariance_from_design, hc_covariance_from_projection

ROWS = 80
RNG = np.random.default_rng(608)
SIGNAL, OTHER, SHOCK, ERROR = RNG.normal(size=(4, ROWS))
COUNTS = RNG.poisson(np.exp(1 + 0.3 * SIGNAL)).astype(float)
GAPS = pytest.mark.parametrize("gap", [1.0, 1e-3, 1e-6])
MODEL = SimpleNamespace(checkpoint=lambda: None)


def overlapping(gap):
    return np.column_stack([np.ones(ROWS), SIGNAL, SIGNAL + gap * OTHER])


@GAPS
def test_ols_version_two_matches_exact_arithmetic(gap):
    design = overlapping(gap)
    outcome = design @ [1.0, 2.0, 3.0] + ERROR * (1 + np.abs(SIGNAL))
    _, errors = exact_hc1(design, outcome)
    _, reported = fit_robust_ols(sm.OLS(outcome, design), covariance_version=2)
    np.testing.assert_allclose(reported.bse, errors, rtol=1e-9)


def exact_first_stage(design, target):
    x = [[Fraction(float(value)) for value in row] for row in design]
    y = [Fraction(float(value)) for value in target]
    k = range(len(x[0]))
    bread = exact_inverse([[sum(row[i] * row[j] for row in x) for j in k] for i in k])
    moment = [sum(row[i] * value for row, value in zip(x, y, strict=True)) for i in k]
    beta = [sum(bread[i][j] * moment[j] for j in k) for i in k]
    influence = [[(value - sum(a * b for a, b in zip(row, beta, strict=True)))
                  * sum(bread[i][j] * row[j] for j in k) for i in k] for row, value in zip(x, y, strict=True)]
    return np.sqrt([float(sum(row[i] ** 2 for row in influence)) for i in k])


@GAPS
def test_iv_first_stage_version_two_matches_exact_arithmetic(gap):
    frame = pd.DataFrame({"z1": SIGNAL, "z2": SIGNAL + gap * OTHER, "endogenous": SIGNAL + OTHER + SHOCK})
    frame["y"] = frame["endogenous"] + ERROR
    roles = {"y": "y", "exog": [], "endog": ["endogenous"], "instruments": ["z1", "z2"]}
    stage, = first_stages_frame(frame, **roles, covariance_version=2).first_stages
    design = np.column_stack([np.ones(ROWS), frame["z1"], frame["z2"]])
    np.testing.assert_allclose(stage.standard_errors, exact_first_stage(design, frame["endogenous"]), rtol=1e-9)


def fit_poisson(gap, version):
    frame = pd.DataFrame(overlapping(gap)[:, 1:], columns=["a", "b"]).assign(y=COUNTS)
    context = SimpleNamespace(requested_model_type="poisson", exposure_col=None, data=SimpleNamespace(frame=frame),
                              artifacts={"_covariance": "robust", "_normalized_y": "y", "_poisson_x": ["a", "b"]})
    return poisson_product.fit_poisson(context, MODEL, covariance_version=version)[2]


def precise_poisson_errors(design, counts, start):
    with mpmath.workdps(60):
        rows = [[mpmath.mpf(float(value)) for value in row] for row in design]
        k = range(len(rows[0]))
        beta = mpmath.matrix([mpmath.mpf(float(value)) for value in start])
        for _ in range(6):
            means = [mpmath.exp(mpmath.fsum(row[j] * beta[j] for j in k)) for row in rows]
            score = mpmath.matrix([mpmath.fsum(row[j] * (count - mean) for row, count, mean
                                               in zip(rows, counts, means, strict=True)) for j in k])
            information = mpmath.matrix([[mpmath.fsum(mean * row[i] * row[j] for row, mean
                                                      in zip(rows, means, strict=True)) for j in k] for i in k])
            beta += mpmath.lu_solve(information, score)
        bread = information ** -1
        influence = [[(count - mean) * mpmath.fsum(bread[i, j] * row[j] for j in k) for i in k]
                     for row, count, mean in zip(rows, counts, means, strict=True)]
        return [float(mpmath.sqrt(mpmath.fsum(row[i] ** 2 for row in influence))) for i in k]


@pytest.mark.parametrize("gap", [1.0, 1e-3, 1e-5])
def test_poisson_version_two_matches_high_precision(gap):
    fitted = fit_poisson(gap, 2)
    np.testing.assert_allclose(fitted.bse, precise_poisson_errors(overlapping(gap), COUNTS, fitted.params), rtol=1e-8)


def test_versions_agree_on_a_well_conditioned_design():
    design = overlapping(1.0)
    outcome = design @ [1.0, 2.0, 3.0] + ERROR
    first, second = (fit_robust_ols(sm.OLS(outcome, design), covariance_version=version)[1] for version in (1, 2))
    assert first.params.tobytes() == second.params.tobytes()
    np.testing.assert_allclose(second.cov_params(), first.cov_params(), rtol=1e-11)


def test_omitting_the_version_replays_version_one_bit_for_bit():
    design = overlapping(1e-3)
    outcome = design @ [1.0, 2.0, 3.0] + ERROR
    omitted = fit_robust_ols(sm.OLS(outcome, design))[1]
    explicit = fit_robust_ols(sm.OLS(outcome, design), covariance_version=1)[1]
    assert omitted.cov_params().tobytes() == explicit.cov_params().tobytes()
    assert fit_poisson(1e-3, 1).bse.tobytes() != fit_poisson(1e-3, 2).bse.tobytes()


@pytest.mark.parametrize("version", [0, 3, True, "2", None])
def test_unknown_versions_are_refused_everywhere(version):
    design = overlapping(1.0)
    frame = pd.DataFrame({"y": ERROR, "x": OTHER, "z": SIGNAL})
    calls = [lambda: fit_robust_ols(sm.OLS(ERROR, design), covariance_version=version),
             lambda: first_stages_frame(frame, y="y", exog=[], endog=["x"], instruments=["z"],
                                        covariance_version=version),
             lambda: fit_poisson(1.0, version)]
    for call in calls:
        with pytest.raises(ValueError, match="covariance version"):
            call()


def test_projection_covariance_is_symmetric_and_scaled_by_method():
    projection = design_projection(np.ascontiguousarray(overlapping(1e-3).T))
    first, second = (hc_covariance_from_projection(projection, ERROR, method) for method in ("HC0", "HC1"))
    assert first.tobytes() == first.T.copy().tobytes()
    np.testing.assert_allclose(second, first * ROWS / (ROWS - 3), rtol=1e-15)


@pytest.mark.parametrize("projection,residuals,method,message", [
    (np.ones((2, 7)), np.ones(7), "HC3", "HC0 or HC1"),
    (np.ones((2, 7)), np.ones(6), "HC0", "inconsistent"),
    (np.ones((7, 7)), np.ones(7), "HC0", "inconsistent"),
    (np.ones(7), np.ones(7), "HC0", "parameter-by-observation"),
    (np.ones((2, 7), order="F"), np.ones(7), "HC0", "C-contiguous"),
    (np.full((2, 7), np.nan), np.ones(7), "HC0", "nonfinite projection"),
    (np.ones((2, 7)), np.full(7, np.inf), "HC0", "nonfinite projection or residual"),
    (np.full((2, 7), 1e200), np.ones(7), "HC0", "nonfinite result"),
])
def test_invalid_projection_inputs_are_refused(projection, residuals, method, message):
    with pytest.raises(ValueError, match=message):
        hc_covariance_from_projection(projection, residuals, method)


@pytest.mark.parametrize("design,message", [
    (np.vstack([np.ones(7), 2 * np.ones(7)]), "rank deficient"),
    (np.full((2, 7), np.nan), "nonfinite design"),
    (np.ones((3, 2)), "invalid dimensions")])
def test_invalid_designs_have_no_projection(design, message):
    with pytest.raises(ValueError, match=message):
        design_projection(design)


def test_version_one_entry_point_is_unchanged():
    design = np.ascontiguousarray(overlapping(1.0).T)
    bread = np.linalg.inv(design @ design.T)
    meat = (design * ERROR ** 2) @ design.T
    np.testing.assert_allclose(hc_covariance_from_design(design, ERROR, bread, "HC0"), bread @ meat @ bread, rtol=1e-11)

"""The v2 OLS chain factorizes the design once and agrees with exact arithmetic on hard inputs."""
from fractions import Fraction

import numpy as np
import pandas as pd
import pytest
import statsmodels.api as sm

from workbench.estimation_v2.linear import fit_ols_inference_frame, fit_robust_ols

ROWS = 60
RNG = np.random.default_rng(603)
BASE = RNG.normal(size=(ROWS, 2))
NOISE = RNG.normal(size=ROWS)


def exact_inverse(matrix):
    size = len(matrix)
    rows = [list(row) + [Fraction(int(i == j)) for j in range(size)] for i, row in enumerate(matrix)]
    for pivot in range(size):
        swap = next(i for i in range(pivot, size) if rows[i][pivot] != 0)
        rows[pivot], rows[swap] = rows[swap], rows[pivot]
        rows[pivot] = [value / rows[pivot][pivot] for value in rows[pivot]]
        for other in range(size):
            if other != pivot:
                factor = rows[other][pivot]
                rows[other] = [a - factor * b for a, b in zip(rows[other], rows[pivot], strict=True)]
    return [row[size:] for row in rows]


def exact_hc1(design, outcome):
    x = [[Fraction(float(value)) for value in row] for row in design]
    y = [Fraction(float(value)) for value in outcome]
    k = len(x[0])
    bread = exact_inverse([[sum(row[i] * row[j] for row in x) for j in range(k)] for i in range(k)])
    moment = [sum(row[i] * value for row, value in zip(x, y, strict=True)) for i in range(k)]
    beta = [sum(bread[i][j] * moment[j] for j in range(k)) for i in range(k)]
    residuals = [value - sum(a * b for a, b in zip(row, beta, strict=True)) for row, value in zip(x, y, strict=True)]
    meat = [[sum(row[i] * row[j] * e * e for row, e in zip(x, residuals, strict=True)) for j in range(k)]
            for i in range(k)]
    scale = Fraction(len(y), len(y) - k)
    variance = [scale * sum(bread[i][a] * meat[a][b] * bread[b][i] for a in range(k) for b in range(k))
                for i in range(k)]
    return np.array([float(value) for value in beta]), np.sqrt([float(value) for value in variance])


def outcome_for():
    return 1 + BASE @ [2.0, 3.0] + NOISE * (1 + np.abs(BASE[:, 0]))


ORDINARY = {"ordinary": BASE, "units_far_apart": BASE * [1e-8, 1e8]}
ILL_CONDITIONED = {
    "far_from_zero": BASE + [1e6, 0],
    "near_collinear": np.column_stack([BASE[:, 0], BASE[:, 0] + 1e-6 * BASE[:, 1]]),
}


def reported_and_exact(predictors):
    design = sm.add_constant(predictors)
    _, reported = fit_robust_ols(sm.OLS(outcome_for(), design))
    return reported, *exact_hc1(design, outcome_for())


@pytest.mark.parametrize("name", ORDINARY)
def test_coefficients_and_hc1_match_exact_arithmetic(name):
    reported, beta, errors = reported_and_exact(ORDINARY[name])
    np.testing.assert_allclose(reported.params, beta, rtol=1e-12)
    np.testing.assert_allclose(reported.bse, errors, rtol=1e-12)


@pytest.mark.parametrize("name", ILL_CONDITIONED)
def test_coefficients_match_exact_arithmetic_on_ill_conditioned_designs(name):
    reported, beta, _ = reported_and_exact(ILL_CONDITIONED[name])
    np.testing.assert_allclose(reported.params, beta, rtol=1e-8)


@pytest.mark.xfail(strict=True, raises=AssertionError,
                   reason="Covariance version 1 cancels and keeps its released bits; version 2 is accurate")
@pytest.mark.parametrize("name", ILL_CONDITIONED)
def test_hc1_matches_exact_arithmetic_on_ill_conditioned_designs(name):
    reported, _, errors = reported_and_exact(ILL_CONDITIONED[name])
    np.testing.assert_allclose(reported.bse, errors, rtol=1e-8)


def test_reported_statistics_need_no_second_factorization_of_the_design(monkeypatch):
    design = sm.add_constant(BASE)
    model = sm.OLS(outcome_for(), design)
    _, reported = fit_robust_ols(model)
    for name in ("pinv", "qr", "svd", "lstsq"):
        original = getattr(np.linalg, name)

        def guarded(matrix, *args, _original=original, _name=name, **kwargs):
            assert max(np.shape(matrix)) < ROWS, f"{_name} factorizes the design again"
            return _original(matrix, *args, **kwargs)

        monkeypatch.setattr(np.linalg, name, guarded)
    for name in ("resid", "fittedvalues", "bse", "pvalues", "rsquared_adj", "fvalue", "llf", "aic", "bic"):
        assert np.isfinite(getattr(reported, name)).all(), name
    assert np.isfinite(reported.conf_int()).all()
    assert np.isfinite(reported.get_influence().cooks_distance[0]).all()


def test_repeated_fits_are_bit_identical_and_leave_the_inputs_alone():
    design = sm.add_constant(BASE)
    outcome = outcome_for()
    before = design.tobytes(), outcome.tobytes()
    first, second = (fit_robust_ols(sm.OLS(outcome, design))[1] for _ in range(2))
    assert first.params.tobytes() == second.params.tobytes()
    assert first.cov_params().tobytes() == second.cov_params().tobytes()
    assert (design.tobytes(), outcome.tobytes()) == before


@pytest.mark.parametrize("value", [np.nan, np.inf, -np.inf])
@pytest.mark.parametrize("target", ["design", "outcome"])
def test_nonfinite_input_is_refused(target, value):
    design = sm.add_constant(BASE)
    model = sm.OLS(outcome_for(), design)
    (model.exog if target == "design" else model.endog)[(3, 1) if target == "design" else 3] = value
    with pytest.raises(ValueError, match="nonfinite linear input"):
        fit_robust_ols(model)


def test_exact_collinearity_and_too_few_rows_are_refused():
    collinear = sm.add_constant(np.column_stack([BASE[:, 0], 2 * BASE[:, 0]]))
    with pytest.raises(ValueError, match="rank deficient"):
        fit_robust_ols(sm.OLS(outcome_for(), collinear))
    square = sm.add_constant(BASE)[:3]
    with pytest.raises(ValueError, match="positive residual degrees of freedom"):
        fit_robust_ols(sm.OLS(NOISE[:3], square))


def test_missing_rows_are_dropped_by_position_without_changing_the_fit():
    frame = pd.DataFrame(BASE, columns=["a", "b"]).assign(y=outcome_for())
    frame.loc[[4, 17], ["a", "y"]] = np.nan
    fit = fit_ols_inference_frame(frame, y="y", regressors=["a", "b"])
    complete = fit_ols_inference_frame(frame.dropna(), y="y", regressors=["a", "b"])
    np.testing.assert_array_equal(fit.row_positions, np.delete(np.arange(ROWS), [4, 17]))
    assert fit.coefficients.tobytes() == complete.coefficients.tobytes()
    assert fit.hc3_covariance().tobytes() == complete.hc3_covariance().tobytes()

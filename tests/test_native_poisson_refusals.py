"""A Poisson refusal names its cause, and inputs that converge keep their estimates."""
import json

import numpy as np
import pandas as pd
import pytest

from workbench.estimation_v2.poisson import fit_poisson_frame, fit_poisson_inference_frame
from workbench.orchestrator import run_workflow
from workbench.projects import create_project

COUNTS = np.array([1, 0, 2, 1, 3, 2, 1, 4] * 5, dtype=float)
SPREAD = np.linspace(-1, 1, COUNTS.size)
FITS = pytest.mark.parametrize("fit", [fit_poisson_frame, fit_poisson_inference_frame])


def fitted(fit, counts, predictor):
    return fit(pd.DataFrame({"y": counts, "x": predictor}), y="y", regressors=["x"])


def with_count(position, count):
    counts = COUNTS.copy()
    counts[position] = count
    return counts


@FITS
@pytest.mark.parametrize("offset", [1e6, 1e8])
def test_predictor_far_from_zero_names_the_remedy_that_works(fit, offset):
    shifted = offset + SPREAD
    with pytest.raises(ArithmeticError, match="far from zero relative to its spread.*subtract the predictor's mean"):
        fitted(fit, COUNTS, shifted)
    centered = fitted(fit, COUNTS, shifted - shifted.mean())
    reference = fitted(fit, COUNTS, SPREAD)
    np.testing.assert_allclose(centered.coefficients[1], reference.coefficients[1], rtol=1e-6)


@FITS
@pytest.mark.parametrize("count", [1e4, 1e8])
def test_large_count_at_the_end_of_a_predictor_points_to_the_largest_counts(fit, count):
    with pytest.raises(ArithmeticError, match="spanning many orders of magnitude.*largest counts"):
        fitted(fit, with_count(-1, count), SPREAD)


@FITS
@pytest.mark.parametrize("count", [1e4, 1e8, 1e12])
def test_large_count_inside_the_predictor_range_still_converges(fit, count):
    counts = with_count(COUNTS.size // 2, count)
    result = fitted(fit, counts, SPREAD)
    means = np.exp(result.coefficients[0] + result.coefficients[1] * SPREAD)
    np.testing.assert_allclose([means.sum(), means @ SPREAD], [counts.sum(), counts @ SPREAD], rtol=1e-9)


@FITS
def test_fitted_mean_outside_double_range_is_named(fit):
    counts = [1, 1, 1, 1, 1, 1, 1, 1e12]
    with pytest.raises(ArithmeticError, match="fitted mean left the range of double precision.*largest counts"):
        fitted(fit, counts, np.arange(8.0))


@FITS
def test_full_rank_design_is_not_called_rank_deficient(fit):
    counts = [1, 0, 2, 1, 3, 2, 1, 1e10]
    with pytest.raises(ArithmeticError, match="finite converged estimate"):
        fitted(fit, counts, np.linspace(-1, 1, 8))


@FITS
@pytest.mark.parametrize("gap", [1e-8, 1e-12])
def test_nearly_collinear_predictors_are_named(fit, gap):
    overlap = SPREAD + gap * np.cos(37 * SPREAD)
    frame = pd.DataFrame({"y": COUNTS, "x": SPREAD, "z": overlap})
    with pytest.raises(ArithmeticError, match="Nearly collinear predictors.*overlapping predictors"):
        fit(frame, y="y", regressors=["x", "z"])


@FITS
def test_collinear_positive_counts_stay_rank_deficient(fit):
    frame = pd.DataFrame({"y": [1, 2, 1, 3, 5], "x": [1, 2, 3, 4, 5], "z": [2, 4, 6, 8, 10]})
    with pytest.raises(ValueError, match="rank deficient"):
        fit(frame, y="y", regressors=["x", "z"])


@pytest.mark.parametrize("covariance", ["unadjusted", "robust"])
def test_workflow_reports_the_cause_and_writes_no_model(tmp_path, covariance):
    source = tmp_path / "counts.csv"
    pd.DataFrame({"x": 1e6 + SPREAD, "y": COUNTS.astype(int)}).to_csv(source, index=False)
    project = create_project(tmp_path, "far-predictor")
    with pytest.raises(ArithmeticError, match="subtract the predictor's mean"):
        run_workflow(project.root, [source], mode="auto", model_type="poisson",
                     y="y", x=["x"], estimation_engine="v2", covariance=covariance)
    (run,) = (project.root / "runs").iterdir()
    assert "subtract the predictor's mean" in json.dumps(json.loads((run / "errors.json").read_text()))
    assert not (run / "model_results/poisson_1.json").exists()

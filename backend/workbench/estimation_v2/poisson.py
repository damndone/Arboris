"""Unweighted, intercept-inclusive Poisson estimates and estimating equations with a log link."""
import ctypes
from dataclasses import dataclass

import numpy as np

from ._native import library
from .linear import LinearPointEstimate, _prepare_frame


@dataclass(frozen=True)
class PoissonPointEstimate(LinearPointEstimate):
    iterations: int


@dataclass(frozen=True)
class PoissonEstimatingEquations(PoissonPointEstimate):
    scores: np.ndarray
    inverse_bread: np.ndarray

    def model_covariance(self):
        """Inverse Poisson information, with dispersion fixed at one."""
        return self.inverse_bread

    def hc0_covariance(self):
        """Unadjusted sandwich using per-observation Poisson scores."""
        from ..inference import sandwich_covariance

        return sandwich_covariance(self.scores, self.inverse_bread, "HC0")


def fit_poisson_inference_frame(data, *, y, regressors):
    """Return point estimates, scores and inverse total information for the same fit."""
    return _fit_frame(data, y, regressors, moments=True)


def fit_poisson_frame(data, *, y, regressors):
    """Fit on complete model rows with a certified finite coefficient solution."""
    return _fit_frame(data, y, regressors, moments=False)


def _fit_frame(data, y, regressors, *, moments):
    names, positions, outcome, design, _ = _prepare_frame(data, y, regressors)
    if moments:
        return _fit_moments(names, positions, outcome, design)
    k, n = design.shape
    beta, iterations = _fit_arrays(outcome, design)
    return PoissonPointEstimate(names, positions, beta, n - k, iterations)


def _fit_moments(names, positions, outcome, design):
    k, n = design.shape
    scores = np.empty((n, k))
    bread = np.empty((k, k))
    beta, iterations = _fit_arrays(outcome, design, scores=scores, bread=bread)
    return PoissonEstimatingEquations(names, positions, beta, n - k, iterations, scores, bread)


def _fit_arrays(outcome, design, *, scores=None, bread=None):
    k, n = design.shape
    coefficients = np.empty(k)
    iterations = ctypes.c_size_t()
    pointer = ctypes.POINTER(ctypes.c_double)
    args = (
        n, k, outcome.ctypes.data_as(pointer), design.ctypes.data_as(pointer),
        coefficients.ctypes.data_as(pointer), ctypes.byref(iterations))
    if scores is not None:
        status = library().arboris_estimation_poisson_moments(
            *args, scores.ctypes.data_as(pointer), bread.ctypes.data_as(pointer))
    elif bread is not None:
        status = library().arboris_estimation_poisson_information(*args, bread.ctypes.data_as(pointer))
    else:
        status = library().arboris_estimation_poisson(*args)
    if status == 1:
        raise ValueError("Poisson requires nonnegative integer counts and finite predictors")
    if status == 2:
        raise ValueError("Poisson design is rank deficient")
    if status == 4:
        raise ValueError("positive-count design cannot certify a finite maximum")
    if status == 5:
        raise ArithmeticError(
            "Poisson scoring failed to reach a finite converged estimate: no step improved the likelihood in "
            "double precision, or 100 steps were not enough. Nearly collinear predictors, a predictor far from "
            "zero relative to its spread, or fitted means spanning many orders of magnitude can cause this. Check "
            "for overlapping predictors, subtract the predictor's mean and check the rows with the largest counts")
    if status == 6:
        raise ArithmeticError(
            "Poisson scoring failed to reach a finite converged estimate because a fitted mean left the range of "
            "double precision. A very large count at one end of a predictor can cause this. Check the rows with "
            "the largest counts")
    if status:
        raise ArithmeticError("Poisson scoring failed to reach a finite converged estimate")
    return coefficients, iterations.value

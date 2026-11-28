"""Unweighted, intercept-inclusive Poisson point estimates with a log link."""
import ctypes
from dataclasses import dataclass

import numpy as np

from ._native import library
from .linear import LinearPointEstimate, _prepare_frame


@dataclass(frozen=True)
class PoissonPointEstimate(LinearPointEstimate):
    iterations: int


def fit_poisson_frame(data, *, y, regressors):
    """Fit on complete model rows with a certified finite coefficient solution."""
    names, positions, outcome, design, _ = _prepare_frame(data, y, regressors)
    k, n = design.shape
    coefficients = np.empty(k)
    iterations = ctypes.c_size_t()
    pointer = ctypes.POINTER(ctypes.c_double)
    status = library().arboris_estimation_poisson(
        n, k, outcome.ctypes.data_as(pointer), design.ctypes.data_as(pointer),
        coefficients.ctypes.data_as(pointer), ctypes.byref(iterations))
    if status == 1:
        raise ValueError("Poisson requires nonnegative integer counts and finite predictors")
    if status == 2:
        raise ValueError("Poisson design is rank deficient")
    if status == 4:
        raise ValueError("positive-count design cannot certify a finite maximum")
    if status:
        raise ArithmeticError("Poisson scoring failed to reach a finite converged estimate")
    return PoissonPointEstimate(names, positions, coefficients, n - k, iterations.value)

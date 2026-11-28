"""Named, intercept-inclusive OLS and analytic WLS point estimates."""
import ctypes
from dataclasses import dataclass

import numpy as np
from pandas.api.types import is_float_dtype, is_integer_dtype

from ._native import library


@dataclass(frozen=True)
class LinearPointEstimate:
    names: tuple[str, ...]
    row_positions: np.ndarray
    coefficients: np.ndarray
    residual_df: int


@dataclass(frozen=True)
class OlsEstimatingEquations(LinearPointEstimate):
    scores: np.ndarray
    inverse_bread: np.ndarray
    leverage: np.ndarray

    def hc3_covariance(self):
        from ..inference import sandwich_covariance

        return sandwich_covariance(self.scores, self.inverse_bread, "HC3", leverage=self.leverage)


def fit_ols_inference_frame(data, *, y, regressors):
    """Fit unweighted OLS and return same-QR inputs for B11 HC3."""
    return _fit_frame(data, y, regressors, None, moments=True)


def fit_linear_frame(data, *, y, regressors, analytic_weight=None):
    """Use complete model rows, dropping zero analytic weights before fitting."""
    return _fit_frame(data, y, regressors, analytic_weight, moments=False)


def _prepare_frame(data, y, regressors, analytic_weight=None):
    if isinstance(regressors, str):
        raise ValueError("regressors must be a sequence of column names")
    regressors = tuple(regressors)
    roles = [y, *regressors]
    if analytic_weight is not None:
        roles.append(analytic_weight)
    if not all(isinstance(s, str) and s for s in roles):
        raise ValueError("model roles require nonempty column names")
    if len(set(roles)) != len(roles) or "Intercept" in regressors or not data.columns.is_unique:
        raise ValueError("model roles and coefficient names must be unique")
    selected = data.loc[:, roles]
    if any(not (is_float_dtype(t) or is_integer_dtype(t)) for t in selected.dtypes):
        raise ValueError("linear input must use real numeric storage")
    values = selected.to_numpy(dtype=np.float64, na_value=np.nan)
    valid = ~np.isnan(values).any(axis=1)
    if analytic_weight is not None:
        weights = values[:, -1]
        if np.any(weights < 0) or np.isinf(weights).any():
            raise ValueError("analytic weights must be finite and nonnegative")
        valid &= weights > 0
    positions = np.flatnonzero(valid)
    if len(positions) != len(values):
        values = values[positions]
    names = ("Intercept", *regressors)
    k = len(names)
    if len(values) < k:
        raise ValueError("insufficient complete positive-weight rows")
    design = np.empty((k, len(values)))
    design[0] = 1.
    design[1:] = values[:, 1:k].T
    outcome = np.ascontiguousarray(values[:, 0])
    weights = np.ascontiguousarray(values[:, -1]) if analytic_weight is not None else None
    return names, positions, outcome, design, weights


def _fit_frame(data, y, regressors, analytic_weight, *, moments):
    names, positions, outcome, design, weights = _prepare_frame(data, y, regressors, analytic_weight)
    k, n = design.shape
    pointer = ctypes.POINTER(ctypes.c_double)
    beta = np.empty(k)
    args = (n, k, outcome.ctypes.data_as(pointer), design.ctypes.data_as(pointer))
    if moments:
        scores = np.empty((n, k))
        bread = np.empty((k, k))
        leverage = np.empty(n)
        status = library().arboris_estimation_ols_moments(
            *args, *(array.ctypes.data_as(pointer) for array in (beta, scores, bread, leverage)))
    else:
        status = library().arboris_estimation_linear(
            *args, weights.ctypes.data_as(pointer) if weights is not None else None, beta.ctypes.data_as(pointer))
    if status == 1:
        raise ValueError("invalid dimensions or nonfinite linear input")
    if status == 2:
        raise ValueError("linear design is rank deficient")
    if status:
        raise ArithmeticError("linear calculation produced a nonfinite result")
    result = (names, positions, beta, n - k)
    if moments:
        return OlsEstimatingEquations(*result, scores, bread, leverage)
    return LinearPointEstimate(*result)

"""Named, intercept-inclusive OLS and analytic WLS point estimates."""
import ctypes
from dataclasses import dataclass

import numpy as np
from pandas.api.types import is_float_dtype, is_integer_dtype

from ..data_v2 import borrow_design_columns, complete_numeric_design
from ._native import library

COVARIANCE_VERSIONS = (1, 2)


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
    selected = borrow_design_columns(data, roles)
    if any(not (is_float_dtype(t) or is_integer_dtype(t)) for t in selected.dtypes):
        raise ValueError("linear input must use real numeric storage")
    positions, sample = complete_numeric_design(selected, weighted=analytic_weight is not None)
    names = ("Intercept", *regressors)
    k = len(names)
    if len(positions) < k:
        raise ValueError("insufficient complete positive-weight rows")
    outcome, design = sample[0], sample[1:k + 1]
    weights = sample[-1] if analytic_weight is not None else None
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
        buffers = (beta, scores, bread, leverage)
        status = library().arboris_estimation_ols_moments(
            *args, *(array.ctypes.data_as(pointer) for array in buffers))
    else:
        status = library().arboris_estimation_linear(
            *args, weights.ctypes.data_as(pointer) if weights is not None else None, beta.ctypes.data_as(pointer))
    _check_linear_status(status)
    result = (names, positions, beta, n - k)
    if moments:
        return OlsEstimatingEquations(*result, scores, bread, leverage)
    return LinearPointEstimate(*result)


def _check_linear_status(status):
    if status == 1:
        raise ValueError("invalid dimensions or nonfinite linear input")
    if status == 2:
        raise ValueError("linear design is rank deficient")
    if status == 4:
        raise ValueError("Linear inference requires nonzero residual variation")
    if status:
        raise ArithmeticError("linear calculation produced a nonfinite result")


def fit_robust_ols(model, *, covariance_version=1):
    """Use the exact formula sample for the Rust QR, HC1 and influence diagnostics."""
    from statsmodels.regression.linear_model import OLSResults, RegressionResultsWrapper

    check_covariance_version(covariance_version)

    x = np.require(model.exog.T, dtype=np.float64, requirements=["C", "A"])
    y = np.require(model.endog, dtype=np.float64, requirements=["C", "A"])
    k, n = x.shape
    if y.shape != (n,) or n <= k or not k:
        raise ValueError("OLS inference needs one numeric response and positive residual degrees of freedom")
    beta, residuals = np.empty(k), np.empty(n)
    bread, projection = np.empty((k, k)), np.empty((k, n))
    pointer = ctypes.POINTER(ctypes.c_double)
    buffers = (y, x, beta, residuals, bread, projection)
    _check_linear_status(library().arboris_estimation_ols_projection(
        n, k, *(array.ctypes.data_as(pointer) for array in buffers)))
    hc1 = hc_covariance(x, residuals, bread, "HC1", covariance_version, projection=projection)
    model.rank = k
    model.pinv_wexog = projection
    plain = OLSResults(model, beta, normalized_cov_params=bread, use_t=True)
    reported = OLSResults(model, beta, normalized_cov_params=bread, use_t=True)
    reported.cov_type = "HC1"
    reported.cov_params_default = hc1
    reported.cov_kwds = {"use_t": True, "description": "HC1 with residual degrees of freedom"}
    return RegressionResultsWrapper(plain), reported


def check_covariance_version(version):
    if type(version) is not int or version not in COVARIANCE_VERSIONS:
        raise ValueError(f"covariance version must be one of {COVARIANCE_VERSIONS}")


def design_projection(design):
    """(X'X)^-1 X' for a C-contiguous parameter-by-observation design."""
    k, n = design.shape
    pointer = ctypes.POINTER(ctypes.c_double)
    projection = np.empty((k, n))
    status = library().arboris_estimation_projection(
        n, k, design.ctypes.data_as(pointer), projection.ctypes.data_as(pointer))
    if status == 1:
        raise ValueError("invalid dimensions or nonfinite design")
    if status == 2:
        raise ValueError("design is rank deficient")
    if status:
        raise ArithmeticError("design projection produced a nonfinite result")
    return projection


def hc_covariance(design, residuals, inverse_bread, method, version, *, projection=None, weights=None):
    """HC0 or HC1 under one covariance version.

    Version 1 multiplies bread, meat and bread; saved results replay it bit for bit.
    Version 2 squares each row's influence on the coefficients, taken from the QR
    projection, and stays accurate when predictors are nearly collinear.

    ``projection`` reuses the fit's own QR projection. ``weights`` are the working
    weights of a generalized linear fit; the bread already contains them.
    """
    from .. import inference

    check_covariance_version(version)
    if version == 1:
        if method == "HC0":
            return inference.hc0_covariance_from_design(design, residuals, inverse_bread)
        return inference.hc_covariance_from_design(design, residuals, inverse_bread, method)
    if weights is not None:
        root = np.sqrt(weights)
        design, residuals = design * root, residuals / root
    if projection is None:
        projection = design_projection(design)
    return inference.hc_covariance_from_projection(projection, residuals, method)

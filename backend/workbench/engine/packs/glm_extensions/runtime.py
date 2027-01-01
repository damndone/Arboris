"""Statsmodels-backed GLM extension kernels with explicit estimand layers.

The public functions accept arrays/data frames, but every normal result is
wrapped in the closed request/result contract.  The pack never infers a zero
process, link, missing-data policy, or formula from the data.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
import math
from typing import Any
import warnings

import numpy as np
import pandas as pd
from scipy.linalg import solve_triangular
from scipy.special import expit, gammaln
from scipy.stats import norm
import statsmodels.api as sm
from statsmodels.discrete.count_model import ZeroInflatedNegativeBinomialP, ZeroInflatedPoisson
from statsmodels.othermod.betareg import BetaModel

from workbench.checks.fit_checks import (
    COMBINE_COUNTS, NoFiniteEstimates, binary_rows, floor_rows, refuse_separated, refuse_separated_binary, refuse_separated_counts,
)
from workbench.contracts.model.glm_extensions import GLM_EXTENSION_REASON_CODES, HURDLE_INFERENCE, GLMExtensionRequest, GLMExtensionResultEnvelope
from workbench.contracts.model.term_names import require_unique_terms
from workbench.engine.packs.p7_common import make_p7_scope


class GLMExtensionPackError(ValueError):
    def __init__(self, reason_code: str, message: str) -> None:
        self.reason_code = reason_code
        super().__init__(f"{reason_code}: {message}")


def _fail(reason_code: str, message: str) -> None:
    raise GLMExtensionPackError(reason_code, message)


METHOD_VERSION = 2
_SUMMED_COUNTS = 1 << 12
_DISPERSION_STARTS = (0.1, 1.0, 10.0)
_LARGEST_DISPERSION = 1e6


def _defaults(operation_id: str, predictor_columns: Sequence[str], **overrides: Any) -> GLMExtensionRequest:
    if operation_id == "glm.beta":
        response = "strict_unit_interval_v1"
        zero_process = "not_applicable_v1"
        count_link = zero_link = positive_link = "not_applicable"
        mean_link, precision_link = "logit", "log"
    elif operation_id.startswith("glm.zero_inflated"):
        response = "nonnegative_integer_count_v1"
        zero_process = "mixture_structural_zero_v1"
        count_link, zero_link = "log", "logit"
        positive_link = mean_link = precision_link = "not_applicable"
    else:
        response = "nonnegative_integer_count_v1"
        zero_process = "separate_zero_gate_truncated_count_v1"
        count_link, positive_link, mean_link, precision_link = "not_applicable", "log", "not_applicable", "not_applicable"
        zero_link = "logit"
        overrides = {"optimizer": "newton", **overrides}
    value: dict[str, Any] = {
        "operation_id": operation_id,
        "predictor_columns": list(predictor_columns),
        "zero_predictor_columns": None,
        "positive_predictor_columns": None,
        "precision_predictor_columns": None,
        "matrix_semantics": "rows_are_observations_columns_are_predictors_v1",
        "response_semantics": response,
        "zero_process_semantics": zero_process,
        "count_link": count_link,
        "zero_link": zero_link,
        "positive_count_link": positive_link,
        "mean_link": mean_link,
        "precision_link": precision_link,
        "intercept": True,
        "missing_policy": "reject_nonfinite_v1",
        "offset_policy": "none_v1",
        "optimizer": "bfgs",
        "maxiter": 300,
        "tolerance": 1e-8,
        "max_abs_linear_predictor": 30.0,
    }
    value.update(overrides)
    try:
        return GLMExtensionRequest.from_dict(value)
    except Exception as exc:
        if isinstance(exc, GLMExtensionPackError):
            raise
        _fail("GLM_BAD_INPUT", str(exc))


def _numeric_response(value: Any, *, kind: str) -> np.ndarray:
    if isinstance(value, (str, bytes)):
        _fail("GLM_BAD_INPUT", "response must be a one-dimensional numeric sequence")
    try:
        array = np.asarray(value, dtype=float)
    except (TypeError, ValueError, OverflowError) as exc:
        raise GLMExtensionPackError("GLM_BAD_INPUT", "response must be numeric") from exc
    if array.ndim != 1 or array.size < 2:
        _fail("GLM_BAD_INPUT", "response must contain at least two observations")
    if not np.isfinite(array).all():
        _fail("GLM_NONFINITE_INPUT", "response must be finite")
    if kind == "count":
        if np.any(array < 0.0) or np.any(array != np.floor(array)):
            _fail("GLM_INVALID_COUNT", "count responses must be nonnegative integers")
    else:
        if np.any(array <= 0.0) or np.any(array >= 1.0):
            _fail("GLM_BETA_BOUNDARY_RESPONSE", "Beta responses must be strictly inside (0, 1)")
    if array.size > 100_000:
        _fail("GLM_OUTPUT_TOO_LARGE", "response exceeds the supported observation bound")
    return array


def prepare_glm_response(operation_id: str, y: Any, predictor_columns: Sequence[str],
                         **options: Any) -> tuple[GLMExtensionRequest, np.ndarray]:
    request = _defaults(operation_id, predictor_columns, **options)
    kinds = {"nonnegative_integer_count_v1": "count", "strict_unit_interval_v1": "beta"}
    return request, _numeric_response(y, kind=kinds[request.response_semantics])


def _frame_and_design(X: Any, request: GLMExtensionRequest, columns: Sequence[str] | None = None) -> tuple[pd.DataFrame, np.ndarray, list[str]]:
    if not isinstance(X, pd.DataFrame):
        _fail("GLM_BAD_INPUT", "predictors must be a pandas DataFrame with named columns")
    selected = list(columns or request.predictor_columns)
    if not selected or any(column not in X.columns for column in selected):
        _fail("GLM_MISSING_PREDICTOR", "every declared predictor column must exist")
    if X[selected].isna().any().any():
        _fail("GLM_NONFINITE_INPUT", "predictors must be finite")
    try:
        matrix = X[selected].to_numpy(dtype=float)
    except (TypeError, ValueError, OverflowError) as exc:
        raise GLMExtensionPackError("GLM_NON_NUMERIC_PREDICTOR", "predictors must be numeric") from exc
    if not np.isfinite(matrix).all():
        _fail("GLM_NONFINITE_INPUT", "predictors must be finite")
    if request.intercept:
        matrix = sm.add_constant(matrix, has_constant="add")
        names = ["const", *selected]
    else:
        names = selected
    require_unique_terms(names, error=lambda message: GLMExtensionPackError("GLM_BAD_INPUT", message))
    if np.linalg.matrix_rank(matrix) < matrix.shape[1]:
        _fail("GLM_SINGULAR_DESIGN", "declared predictor design is rank deficient")
    return X, matrix, names


def _process_columns(request: GLMExtensionRequest, field: str) -> tuple[str, ...]:
    value = getattr(request, field)
    return tuple(value or request.predictor_columns)


def _fit_kwargs(request: GLMExtensionRequest) -> dict[str, Any]:
    return {"method": request.optimizer, "maxiter": request.maxiter, "disp": False}


def _check_linear_predictor(value: np.ndarray, request: GLMExtensionRequest, label: str) -> None:
    if not np.isfinite(value).all() or np.max(np.abs(value)) > request.max_abs_linear_predictor:
        _fail("GLM_LINEAR_PREDICTOR_BOUND", f"{label} exceeds max_abs_linear_predictor")


def _coefficient_map(params: Any, bse: Any, pvalues: Any, cov: Any, names: Sequence[str]) -> dict[str, dict[str, Any]]:
    values = np.asarray(params, dtype=float)
    errors = np.asarray(bse, dtype=float)
    probabilities = np.asarray(pvalues, dtype=float)
    covariance = np.asarray(cov, dtype=float)
    output: dict[str, dict[str, Any]] = {}
    for index, name in enumerate(names):
        estimate = float(values[index])
        se = float(errors[index])
        p_value = float(probabilities[index])
        if not all(math.isfinite(value) for value in (estimate, se, p_value)):
            _fail("GLM_NUMERICAL_FAILURE", "coefficient evidence is non-finite")
        output[str(name)] = {
            "estimate": estimate,
            "standard_error": se,
            "p_value": p_value,
            "ci_lower": estimate - 1.959963984540054 * se,
            "ci_upper": estimate + 1.959963984540054 * se,
        }
    return output


def _scope(model_family: str, *, count: bool) -> dict[str, Any]:
    if count:
        assumptions = [
            "the declared count and zero-process semantics match the scientific data-generating question",
            "the supplied predictor design and maximum linear-predictor policy are adequate",
        ]
        limitations = [
            "zero-process and count-process parameters are conditional model quantities, not causal effects",
            "finite-sample convergence, separation, and overdispersion diagnostics remain model-dependent",
        ]
        unsupported = ["automatic model selection, offsets, exposure, formula parsing, and random effects"]
    else:
        assumptions = [
            "the response is a continuous proportion strictly inside (0, 1)",
            "the logit mean and log precision links are appropriate for the declared design",
        ]
        limitations = [
            "Beta regression does not represent exact zero/one mass or causal identification",
            "precision is a separate distributional parameter and is not a second mean effect",
        ]
        unsupported = ["zero/one-inflated Beta models, formula parsing, and automatic model selection"]
    return make_p7_scope(
        estimand=f"{model_family} parameter layers and predicted response summaries",
        input_semantics="finite named predictor matrix with explicit response, link, and optimizer policies",
        assumptions=assumptions,
        limitations=limitations,
        not_claimed=["a fitted coefficient is not an unconditional causal effect", "successful optimization does not prove model adequacy"],
        unsupported_extensions=unsupported,
    )


def _base_result(request: GLMExtensionRequest, *, family: str, y: np.ndarray, fit: Mapping[str, Any], coefficients: Mapping[str, Any], mean: Mapping[str, Any], zero: Mapping[str, Any], diagnostics: Mapping[str, Any], inference: Mapping[str, Any] | None = None, method_version: int | None = None) -> dict[str, Any]:
    result = {
        "status": "completed",
        "reason_code": "ANALYSIS_COMPLETED",
        "model_family": family,
        "n_observations": int(y.size),
        "predictor_columns": list(request.predictor_columns),
        "policy": request.to_dict(),
        "fit": dict(fit),
        "coefficient_estimands": dict(coefficients),
        "mean_estimands": dict(mean),
        "zero_probability_estimands": dict(zero),
        "scope": _scope(family, count=request.operation_id != "glm.beta"),
        "diagnostics": dict(diagnostics),
    }
    if inference is not None:
        result["inference"] = dict(inference)
    if method_version is not None:
        result["method_version"] = method_version
    return result


def _packet(operation_id: str, result: Mapping[str, Any]) -> dict[str, Any]:
    return GLMExtensionResultEnvelope(operation_id=operation_id, result=result).to_dict()


def _inverse(information: np.ndarray, what: str) -> np.ndarray:
    """The covariance matrix that an information matrix gives at a maximum of the likelihood."""
    if not np.isfinite(information).all():
        _fail("GLM_NUMERICAL_FAILURE", f"{what} information matrix is non-finite")
    scale = np.sqrt(np.abs(np.diag(information)))
    scale[scale == 0] = 1.0
    try:
        root = np.linalg.cholesky(information / np.outer(scale, scale))
    except np.linalg.LinAlgError:
        _fail("GLM_NUMERICAL_FAILURE", f"{what} estimates are not at a maximum of the likelihood")
    inverse = solve_triangular(root, np.eye(len(root)), lower=True)
    return inverse.T @ inverse / np.outer(scale, scale)


def _reported_covariance(fitted: Any, what: str) -> np.ndarray:
    if fitted.normalized_cov_params is None:
        _fail("GLM_NUMERICAL_FAILURE", f"{what} estimates are not at a maximum of the likelihood")
    return np.asarray(fitted.cov_params(), dtype=float)


def _zero_inflated_poisson_covariance(response: np.ndarray, zero_design: np.ndarray, count_design: np.ndarray,
                                      params: np.ndarray) -> np.ndarray:
    """Invert the whole observed information. statsmodels sets the block between the two parts to zero.

    A zero comes from the zero part with probability q, which rises with both linear predictors, so the two parts
    share information in every observed zero.
    """
    split = zero_design.shape[1]
    zero_predictor = zero_design @ params[:split]
    mean = np.exp(count_design @ params[split:])
    zero = response == 0
    structural = expit(zero_predictor + mean)
    share = expit(zero_predictor)
    mixed = np.where(zero, structural * (1.0 - structural), 0.0)
    weights = (share * (1.0 - share) - mixed, -mixed * mean,
               np.where(zero, (1.0 - structural) * mean, mean) - mixed * mean**2)
    zero_block, between, count_block = (
        left.T @ (right * weight[:, None])
        for left, right, weight in zip((zero_design, zero_design, count_design), (zero_design, count_design, count_design), weights)
    )
    return _inverse(np.block([[zero_block, between], [between.T, count_block]]), "zero-inflated")


def _fit_zero_inflated(y: Any, X: Any, *, operation_id: str, predictor_columns: Sequence[str], **options: Any) -> dict[str, Any]:
    request, response = prepare_glm_response(operation_id, y, predictor_columns, **options)
    _, main_design, main_names = _frame_and_design(X, request)
    zero_columns = _process_columns(request, "zero_predictor_columns")
    _, zero_design, zero_names = _frame_and_design(X, request, zero_columns)
    try:
        refuse_separated("The zero part of the zero-inflated model", binary_rows, zero_design, zero_names, response == 0,
                         remedy=COMBINE_COUNTS)
        refuse_separated_counts("The count part of the zero-inflated model", response, main_design, main_names)
    except NoFiniteEstimates as error:
        _fail("GLM_SEPARATED", str(error))
    if operation_id == "glm.zero_inflated_poisson":
        model = ZeroInflatedPoisson(response, main_design, exog_infl=zero_design, inflation="logit")
    else:
        model = ZeroInflatedNegativeBinomialP(response, main_design, exog_infl=zero_design, inflation="logit")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            fitted = model.fit(**_fit_kwargs(request))
    except (ArithmeticError, FloatingPointError, ValueError, np.linalg.LinAlgError) as exc:
        _fail("GLM_NUMERICAL_FAILURE", f"zero-inflated fit failed: {exc}")
    converged = bool(getattr(fitted, "mle_retvals", {}).get("converged", True))
    if not converged:
        _fail("GLM_NONCONVERGENCE", "zero-inflated optimizer did not converge")
    params = np.asarray(fitted.params, dtype=float)
    if operation_id == "glm.zero_inflated_poisson":
        covariance = _zero_inflated_poisson_covariance(response, zero_design, main_design, params)
        errors = np.sqrt(np.diag(covariance))
        probabilities = 2.0 * norm.sf(np.abs(params / errors))
    else:
        covariance = _reported_covariance(fitted, "zero-inflated")
        errors, probabilities = fitted.bse, fitted.pvalues
    covariance_finite = bool(np.isfinite(covariance).all())
    if not covariance_finite:
        _fail("GLM_NUMERICAL_FAILURE", "zero-inflated covariance is non-finite")
    p = len(main_names)
    _check_linear_predictor(zero_design @ np.asarray(fitted.params[:len(zero_names)], dtype=float), request, "zero process")
    _check_linear_predictor(main_design @ np.asarray(fitted.params[len(zero_names):len(zero_names) + p], dtype=float), request, "count process")
    zero_coefficients = _coefficient_map(fitted.params[:len(zero_names)], errors[:len(zero_names)], probabilities[:len(zero_names)], covariance[:len(zero_names), :len(zero_names)], zero_names)
    count_coefficients = _coefficient_map(fitted.params[len(zero_names):len(zero_names) + p], errors[len(zero_names):len(zero_names) + p], probabilities[len(zero_names):len(zero_names) + p], covariance[len(zero_names):len(zero_names) + p, len(zero_names):len(zero_names) + p], main_names)
    coefficients: dict[str, Any] = {"zero": zero_coefficients, "count": count_coefficients}
    if operation_id.endswith("negative_binomial"):
        alpha = float(fitted.params[-1])
        if not math.isfinite(alpha):
            _fail("GLM_NUMERICAL_FAILURE", "negative-binomial dispersion is non-finite")
        coefficients["dispersion"] = {"alpha": {"estimate": alpha}}
    predicted_mean = np.asarray(fitted.predict(which="mean"), dtype=float)
    predicted_zero = np.asarray(fitted.predict(which="prob-zero"), dtype=float)
    if not np.isfinite(predicted_mean).all() or not np.isfinite(predicted_zero).all():
        _fail("GLM_NUMERICAL_FAILURE", "predicted GLM summaries are non-finite")
    result = _base_result(
        request,
        family=operation_id.removeprefix("glm."),
        y=response,
        fit={"converged": converged, "optimizer": request.optimizer, "iterations": int(getattr(fitted, "mle_retvals", {}).get("iterations", 0) or 0)},
        coefficients=coefficients,
        mean={
            "conditional_count_mean": {"sample_mean": float(np.mean(np.asarray(fitted.predict(which="mean-main"), dtype=float)))},
            "unconditional_mean": {"sample_mean": float(predicted_mean.mean())},
        },
        zero={"observed_zero_probability": {"sample_mean": float(predicted_zero.mean())}},
        diagnostics={"covariance_finite": covariance_finite, "zero_design_columns": zero_names, "count_design_columns": main_names},
        method_version=METHOD_VERSION if operation_id == "glm.zero_inflated_poisson" else None,
    )
    return _packet(operation_id, result)


def _gate_fit(response: np.ndarray, design: np.ndarray, names: Sequence[str], request: GLMExtensionRequest) -> Any:
    positive = (response > 0).astype(float)
    if positive.min() == positive.max():
        _fail("GLM_DEGENERATE_ZERO_PROCESS", "both zero and positive observations are required")
    try:
        refuse_separated_binary("The zero part of the hurdle model", positive, design, names)
    except NoFiniteEstimates as error:
        _fail("GLM_SEPARATED", str(error))
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            fitted = sm.GLM(positive, design, family=sm.families.Binomial()).fit(maxiter=request.maxiter, tol=request.tolerance, disp=0)
    except (ArithmeticError, FloatingPointError, ValueError, np.linalg.LinAlgError) as exc:
        _fail("GLM_NUMERICAL_FAILURE", f"zero gate fit failed: {exc}")
    if not bool(getattr(fitted, "converged", True)):
        _fail("GLM_NONCONVERGENCE", "zero gate optimizer did not converge")
    if not np.isfinite(np.asarray(fitted.cov_params(), dtype=float)).all():
        _fail("GLM_NUMERICAL_FAILURE", "zero gate covariance is non-finite")
    return fitted


def _summed_rising(top: np.ndarray, dispersion: float) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """The Euler-Maclaurin sum of log(1 + dispersion * j) up to ``top``, with two derivatives in the dispersion.

    Only the difference between two tops is meant. From 4,096 on it is exact to rounding.
    """
    scaled = dispersion * top
    spread, logged, near = 1.0 + scaled, np.log1p(scaled), scaled < 0.05
    order = np.arange(16.0)
    powers = (-np.where(near, scaled, 0.0)[:, None]) ** order
    first, second = top**2 * (powers @ (1.0 / (order + 2.0))), -(top**3) * (powers @ ((order + 1.0) / (order + 3.0)))
    area = top * logged
    if dispersion > 0.0:
        area = area + (logged - scaled) / dispersion
        first = np.where(near, first, (scaled - logged) / dispersion**2)
        second = np.where(near, second, top**2 / (dispersion * spread) - 2.0 * (scaled - logged) / dispersion**3)
    return (area - logged / 2.0 + dispersion / (12.0 * spread),
            first - top / (2.0 * spread) + 1.0 / (12.0 * spread**2),
            second + (top / spread) ** 2 / 2.0 - top / (6.0 * spread**3))


class _TruncatedCounts:
    """The log likelihood of positive counts, given that each is above zero, with its exact derivatives.

    The variance is mean + dispersion * mean**2, and dispersion zero is the Poisson. Written in
    g = log(1 + dispersion * mean) / dispersion, minus the log probability of a zero, both are one formula that
    keeps its accuracy as the dispersion goes to zero.
    """

    def __init__(self, counts: np.ndarray, design: np.ndarray) -> None:
        self.counts, self.design = counts, design
        self.constant = float(gammaln(counts + 1.0).sum())
        self.below = np.arange(min(int(counts.max()), _SUMMED_COUNTS), dtype=float)
        self.above = len(counts) - np.searchsorted(np.sort(counts), self.below, side="right")
        self.beyond = counts[counts > _SUMMED_COUNTS]
        self.rounding = 1e-15 * (abs(self.constant) + float(counts @ np.log1p(counts)) + len(counts))

    def _rising(self, dispersion: float) -> tuple[float, float, float]:
        """The sum of log(1 + dispersion * j) over every j below each count, and its two derivatives."""
        ratio = self.below / (1.0 + dispersion * self.below)
        value = float(self.above @ np.log1p(dispersion * self.below))
        first, second = float(self.above @ ratio), -float(self.above @ ratio**2)
        if self.beyond.size:
            ends = _summed_rising(self.beyond, dispersion)
            starts = _summed_rising(np.array([float(_SUMMED_COUNTS)]), dispersion)
            value, first, second = (
                total + float((end - start).sum()) for total, end, start in zip((value, first, second), ends, starts))
        return value, first, second

    def _zero_exponent(self, mean: np.ndarray, dispersion: float) -> tuple[np.ndarray, ...]:
        """g with its first and second derivatives in the dispersion, by series where the closed form cancels."""
        scaled = dispersion * mean
        near = scaled < 0.05
        with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
            logged = np.log1p(scaled)
            bend = scaled / (1.0 + scaled) - logged
            closed = (logged / dispersion, bend / dispersion**2,
                      -(mean**2) / (dispersion * (1.0 + scaled) ** 2) - 2.0 * bend / dispersion**3) if dispersion else (mean,) * 3
        order = np.arange(16.0)
        powers = (-np.where(near, scaled, 0.0)[:, None]) ** order
        series = (mean * (powers @ (1.0 / (order + 1.0))), -(mean**2) * (powers @ ((order + 1.0) / (order + 2.0))),
                  mean**3 * (powers @ ((order + 1.0) * (order + 2.0) / (order + 3.0))))
        return tuple(np.where(near, small, large) for small, large in zip(series, closed))

    def at(self, coefficients: np.ndarray, dispersion: float) -> tuple[float, np.ndarray, np.ndarray]:
        """The log likelihood, its gradient and minus its second derivatives in the coefficients and the dispersion."""
        predictor = self.design @ coefficients
        mean = np.exp(predictor)
        spread = 1.0 + dispersion * mean
        g, g_a, g_aa = self._zero_exponent(mean, dispersion)
        g_m, g_mm, g_ma = mean / spread, mean / spread**2, -((mean / spread) ** 2)
        positive = -np.expm1(-g)
        rising, rising_a, rising_aa = self._rising(dispersion)
        value = float((self.counts * (predictor - np.log1p(dispersion * mean)) - g - np.log(positive)).sum()) + rising - self.constant
        slope = 1.0 / positive
        curve = slope * (1.0 - slope)
        by_mean = self.counts / spread - slope * g_m
        by_dispersion = -self.counts * g_m - slope * g_a
        weight = self.counts * dispersion * g_mm + curve * g_m**2 + slope * g_mm
        cross = self.design.T @ (self.counts * g_mm + curve * g_m * g_a + slope * g_ma)
        last = -float((self.counts * g_m**2 - curve * g_a**2 - slope * g_aa).sum()) - rising_aa
        gradient = np.r_[self.design.T @ by_mean, float(by_dispersion.sum()) + rising_a]
        information = np.block([[self.design.T @ (self.design * weight[:, None]), cross[:, None]], [cross[None, :], np.array([[last]])]])
        return value, gradient, information

    def poisson(self, theta: np.ndarray) -> tuple[float, np.ndarray, np.ndarray]:
        value, gradient, information = self.at(theta, 0.0)
        return value, gradient[:-1], information[:-1, :-1]

    def most_dispersed(self, theta: np.ndarray) -> tuple[float, np.ndarray, np.ndarray]:
        value, gradient, information = self.at(theta, _LARGEST_DISPERSION)
        return value, gradient[:-1], information[:-1, :-1]

    def negative_binomial(self, theta: np.ndarray) -> tuple[float, np.ndarray, np.ndarray]:
        """The same in the log of the dispersion, the last element of ``theta``."""
        dispersion = float(np.exp(theta[-1]))
        value, gradient, information = self.at(theta[:-1], dispersion)
        scale = np.r_[np.ones(len(theta) - 1), dispersion]
        information = information * np.outer(scale, scale)
        information[-1, -1] -= dispersion * gradient[-1]
        return value, gradient * scale, information


def _maximise(likelihood: Callable[[np.ndarray], tuple[float, np.ndarray, np.ndarray]], start: np.ndarray, *,
              maxiter: int, tolerance: float, rounding: float, highest: float = math.inf) -> tuple[np.ndarray, float, int] | None:
    """Newton steps that never lower the likelihood, or None when no maximum is found.

    They stop when the next step would move no combination of the parameters by more than ``tolerance`` of its own
    standard error, and give up when the last parameter passes ``highest``. Where the likelihood is not concave the
    step follows the size of each curvature instead. ``rounding`` is how far the likelihood itself may be off.
    """
    theta = start
    with np.errstate(all="ignore"):
        value, gradient, information = likelihood(theta)
        for iteration in range(maxiter + 1):
            if not (math.isfinite(value) and np.isfinite(gradient).all() and np.isfinite(information).all()):
                return None
            curvature, axes = np.linalg.eigh(information)
            largest = np.abs(curvature).max()
            if largest == 0.0:
                return None
            along = axes.T @ gradient
            step = axes @ (along / np.maximum(np.abs(curvature), 1e-12 * largest))
            gain = float(step @ gradient)
            if curvature[0] > 0.0 and math.sqrt(max(gain, 0.0)) <= tolerance:
                return theta, value, iteration
            length = min(1.0, 5.0 / float(np.abs(step).max()))
            while True:
                trial = theta + length * step
                following = likelihood(trial)
                if following[0] >= value + 1e-4 * length * gain - rounding:
                    break
                length /= 2.0
                if length < 1e-12:
                    return None
            theta, (value, gradient, information) = trial, following
            if theta[-1] > highest:
                return None
    return None


def _fit_truncated(response: np.ndarray, design: np.ndarray, names: Sequence[str], *, family: str, request: GLMExtensionRequest) -> tuple[np.ndarray, np.ndarray, float | None, int]:
    """The coefficients of the positive counts with their covariance, the dispersion and the number of iterations."""
    positive = response > 0
    counts, rows = response[positive], design[positive]
    if counts.size < max(5, design.shape[1] + 2):
        _fail("GLM_TOO_FEW_POSITIVE", "the positive truncated process needs more observations than parameters")
    if counts.max() == 1.0:
        _fail("GLM_SEPARATED", "every positive count is one, so their mean has no finite estimate; use a logit for zero against one")
    if np.linalg.matrix_rank(rows) < rows.shape[1]:
        _fail("GLM_SINGULAR_DESIGN", "the predictors are collinear among the positive counts")
    label = "The positive part of the hurdle model"
    try:
        refuse_separated(label, floor_rows, rows, names, counts > 1.0, remedy=COMBINE_COUNTS)
    except NoFiniteEstimates as error:
        _fail("GLM_SEPARATED", str(error))
    basis, triangle = np.linalg.qr(rows)
    basis, triangle = basis * math.sqrt(len(rows)), triangle / math.sqrt(len(rows))
    model = _TruncatedCounts(counts, basis)
    limits = {"maxiter": request.maxiter, "tolerance": request.tolerance, "rounding": model.rounding}
    start = basis.T @ np.log(counts) / len(rows)
    found = _maximise(model.poisson, start, **limits)
    if found is None:
        _fail("GLM_NONCONVERGENCE", "truncated count optimizer did not converge")
    solution, value, iterations = found
    dispersion = None
    if family == "negative_binomial":
        solution, dispersion, more = _dispersed(model, solution, value, limits)
        iterations += more
        information = model.negative_binomial(np.r_[solution, math.log(dispersion)])[2]
    else:
        information = model.poisson(solution)[2]
    back = solve_triangular(triangle, np.eye(len(triangle)))
    width = len(names)
    covariance = _inverse(information, "positive count")[:width, :width]
    return back @ solution, back @ covariance @ back.T, dispersion, iterations


def _dispersed(model: _TruncatedCounts, poisson: np.ndarray, at_poisson: float,
               limits: Mapping[str, Any]) -> tuple[np.ndarray, float, int]:
    """The negative binomial with the highest likelihood among several starts, since it can have more than one peak."""
    peaks = [peak for dispersion in _DISPERSION_STARTS
             if (peak := _maximise(model.negative_binomial, np.r_[poisson, math.log(dispersion)],
                                   highest=math.log(_LARGEST_DISPERSION), **limits))]
    solution, value, iterations = max(peaks, key=lambda peak: peak[1], default=(poisson, at_poisson, 0))
    edge = _maximise(model.most_dispersed, poisson, **limits)
    if edge is not None and edge[1] > max(value, at_poisson):
        _fail("GLM_DISPERSION_UNBOUNDED", "the positive counts are so dispersed that the likelihood keeps rising with the "
              "dispersion, so it has no finite estimate; report the hurdle Poisson, or collect more counts above one")
    if value > at_poisson:
        return solution[:-1], float(np.exp(solution[-1])), iterations
    if model.at(poisson, 0.0)[1][-1] <= 0.0:
        _fail("GLM_NOT_OVERDISPERSED", "the positive counts vary no more than a Poisson allows, so the dispersion has no "
              "estimate above zero; use the hurdle Poisson")
    _fail("GLM_NONCONVERGENCE", "truncated count optimizer did not converge")


def _fit_hurdle(y: Any, X: Any, *, operation_id: str, predictor_columns: Sequence[str], **options: Any) -> dict[str, Any]:
    request, response = prepare_glm_response(operation_id, y, predictor_columns, **options)
    _, gate_design, gate_names = _frame_and_design(X, request, _process_columns(request, "zero_predictor_columns"))
    _, positive_design, positive_names = _frame_and_design(X, request, _process_columns(request, "positive_predictor_columns"))
    gate_fit = _gate_fit(response, gate_design, gate_names, request)
    _check_linear_predictor(gate_design @ np.asarray(gate_fit.params, dtype=float), request, "zero gate")
    positive_probability = np.asarray(gate_fit.predict(gate_design), dtype=float)
    zero_probability = 1.0 - positive_probability
    coefficients: dict[str, Any] = {
        "zero": _coefficient_map(gate_fit.params, gate_fit.bse, gate_fit.pvalues, gate_fit.cov_params(), gate_names),
    }
    family = "poisson" if operation_id.endswith("poisson") else "negative_binomial"
    count_params, count_covariance, alpha, iterations = _fit_truncated(response, positive_design, positive_names, family=family, request=request)
    _check_linear_predictor(positive_design @ count_params, request, "positive count process")
    count_se = np.sqrt(np.diag(count_covariance))
    count_p = 2.0 * norm.sf(np.abs(count_params / count_se))
    coefficients["positive_count"] = _coefficient_map(count_params, count_se, count_p, count_covariance, positive_names)
    if alpha is not None:
        coefficients["dispersion"] = {"alpha": {"estimate": alpha}}
    mu = np.exp(np.clip(positive_design @ count_params, -30.0, 30.0))
    if family == "poisson":
        positive_mean = mu / (-np.expm1(-mu))
    else:
        positive_mean = mu / (1.0 - np.exp(-(1.0 / alpha) * np.log1p(alpha * mu)))
    unconditional = positive_probability * positive_mean
    if not np.isfinite(unconditional).all() or not np.isfinite(zero_probability).all():
        _fail("GLM_NUMERICAL_FAILURE", "hurdle predicted summaries are non-finite")
    result = _base_result(
        request,
        family=operation_id.removeprefix("glm."),
        y=response,
        fit={"converged": True, "optimizer": "newton", "iterations": iterations},
        coefficients=coefficients,
        mean={
            "positive_truncated_count_mean": {"sample_mean": float(positive_mean.mean())},
            "unconditional_mean": {
                "sample_mean": float(unconditional.mean()),
                "factorized_marginal_product": float((1.0 - zero_probability.mean()) * positive_mean.mean()),
            },
        },
        zero={
            "zero_gate_probability": {"sample_mean": float(zero_probability.mean())},
            "observed_zero_probability": {"sample_mean": float(zero_probability.mean())},
        },
        diagnostics={"covariance_finite": bool(np.isfinite(np.asarray(gate_fit.cov_params(), dtype=float)).all()), "zero_design_columns": gate_names, "positive_count_design_columns": positive_names},
        inference={"positive_count": HURDLE_INFERENCE[METHOD_VERSION]},
        method_version=METHOD_VERSION,
    )
    return _packet(operation_id, result)


def _fit_beta(y: Any, X: Any, *, predictor_columns: Sequence[str], **options: Any) -> dict[str, Any]:
    request, response = prepare_glm_response("glm.beta", y, predictor_columns, **options)
    _, design, names = _frame_and_design(X, request)
    model = BetaModel(response, design)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            fitted = model.fit(method=request.optimizer, maxiter=request.maxiter, disp=False, tol=request.tolerance)
    except (ArithmeticError, FloatingPointError, ValueError, np.linalg.LinAlgError) as exc:
        raise GLMExtensionPackError("GLM_NUMERICAL_FAILURE", f"Beta fit failed: {exc}") from exc
    if not bool(getattr(fitted, "mle_retvals", {}).get("converged", True)):
        _fail("GLM_NONCONVERGENCE", "Beta optimizer did not converge")
    covariance = _reported_covariance(fitted, "Beta")
    if not np.isfinite(covariance).all() or not np.isfinite(np.asarray(fitted.params, dtype=float)).all():
        _fail("GLM_NUMERICAL_FAILURE", "Beta covariance or coefficients are non-finite")
    _check_linear_predictor(design @ np.asarray(fitted.params[:len(names)], dtype=float), request, "Beta mean process")
    coefficients = {"mean": _coefficient_map(fitted.params[:len(names)], fitted.bse[:len(names)], fitted.pvalues[:len(names)], covariance[:len(names), :len(names)], names), "precision": {"precision": {"estimate": float(fitted.params[-1]), "standard_error": float(fitted.bse[-1]), "p_value": float(fitted.pvalues[-1])}}}
    predicted = np.asarray(fitted.predict(design), dtype=float)
    result = _base_result(
        request,
        family="beta",
        y=response,
        fit={"converged": True, "optimizer": request.optimizer},
        coefficients=coefficients,
        mean={"expected_response": {"sample_mean": float(predicted.mean())}},
        zero={"not_applicable": {"applicable": False}},
        diagnostics={"covariance_finite": True, "design_columns": names},
    )
    return _packet("glm.beta", result)


def fit_zero_inflated_poisson(y: Any, X: Any, *, predictor_columns: Sequence[str], **options: Any) -> dict[str, Any]:
    if "callback" in options:
        _fail("GLM_BAD_INPUT", "callbacks are not accepted by the typed GLM pack")
    return _fit_zero_inflated(y, X, operation_id="glm.zero_inflated_poisson", predictor_columns=predictor_columns, **options)


def fit_zero_inflated_negative_binomial(y: Any, X: Any, *, predictor_columns: Sequence[str], **options: Any) -> dict[str, Any]:
    if "callback" in options:
        _fail("GLM_BAD_INPUT", "callbacks are not accepted by the typed GLM pack")
    return _fit_zero_inflated(y, X, operation_id="glm.zero_inflated_negative_binomial", predictor_columns=predictor_columns, **options)


def fit_hurdle_poisson(y: Any, X: Any, *, predictor_columns: Sequence[str], **options: Any) -> dict[str, Any]:
    if options.get("zero_process_semantics") == "auto":
        _fail("GLM_ZERO_PROCESS_POLICY", "zero_process_semantics must be explicit")
    return _fit_hurdle(y, X, operation_id="glm.hurdle_poisson", predictor_columns=predictor_columns, **options)


def fit_hurdle_negative_binomial(y: Any, X: Any, *, predictor_columns: Sequence[str], **options: Any) -> dict[str, Any]:
    if options.get("zero_process_semantics") == "auto":
        _fail("GLM_ZERO_PROCESS_POLICY", "zero_process_semantics must be explicit")
    return _fit_hurdle(y, X, operation_id="glm.hurdle_negative_binomial", predictor_columns=predictor_columns, **options)


def fit_beta(y: Any, X: Any, *, predictor_columns: Sequence[str], **options: Any) -> dict[str, Any]:
    if "callback" in options:
        _fail("GLM_BAD_INPUT", "callbacks are not accepted by the typed GLM pack")
    return _fit_beta(y, X, predictor_columns=predictor_columns, **options)


def _error_packet(operation_id: str, reason_code: str, message: str, *, status: str = "rejected") -> dict[str, Any]:
    if reason_code not in GLM_EXTENSION_REASON_CODES:
        reason_code = "GLM_EXTENSION_REJECTED" if status == "rejected" else "GLM_EXTENSION_FAILED"
    return _packet(operation_id if operation_id in {"glm.zero_inflated_poisson", "glm.zero_inflated_negative_binomial", "glm.hurdle_poisson", "glm.hurdle_negative_binomial", "glm.beta"} else "glm.beta", {"status": status, "reason_code": reason_code, "error_code": reason_code, "message": message})


def run_glm_extension(operation_id: str, y: Any, X: Any, *, predictor_columns: Sequence[str], **options: Any) -> dict[str, Any]:
    dispatch = {
        "glm.zero_inflated_poisson": fit_zero_inflated_poisson,
        "glm.zero_inflated_negative_binomial": fit_zero_inflated_negative_binomial,
        "glm.hurdle_poisson": fit_hurdle_poisson,
        "glm.hurdle_negative_binomial": fit_hurdle_negative_binomial,
        "glm.beta": fit_beta,
    }
    if operation_id not in dispatch:
        return _error_packet("glm.beta", "GLM_BAD_INPUT", "operation_id is not declared")
    if not isinstance(X, pd.DataFrame):
        return _error_packet(operation_id, "GLM_BAD_INPUT", "formula strings are not accepted; pass a named design matrix")
    try:
        return dispatch[operation_id](y, X, predictor_columns=predictor_columns, **options)
    except GLMExtensionPackError as exc:
        status = "failed" if exc.reason_code in {"GLM_NONCONVERGENCE", "GLM_NUMERICAL_FAILURE"} else "rejected"
        return _error_packet(operation_id, exc.reason_code, str(exc), status=status)


__all__ = ["GLMExtensionPackError", "fit_beta", "fit_hurdle_negative_binomial", "fit_hurdle_poisson", "fit_zero_inflated_negative_binomial", "fit_zero_inflated_poisson", "run_glm_extension"]

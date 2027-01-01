"""In-process point-estimation boundary for a preselected, fully numeric IV sample."""

import ctypes
from dataclasses import dataclass

import numpy as np

from ..data_v2 import borrow_design_columns, complete_numeric_design
from ._native import library
from .linear import check_covariance_version, design_projection, hc_covariance


@dataclass(frozen=True)
class IvPointEstimate:
    coefficients: np.ndarray


def fit_2sls_arrays(y, exog, endog, instruments):
    """Fit y on [exog, endog] using [exog, instruments], in input column order."""
    y, *blocks = (np.asarray(block) for block in (y, exog, endog, instruments))
    if any(block.dtype.kind not in "iuf" for block in (y, *blocks)):
        raise ValueError("IV input must use real numeric storage")
    y = np.require(y, dtype=np.float64, requirements=["C", "A"])
    if y.ndim != 1 or not y.size or any(b.ndim != 2 or b.shape[0] != y.size for b in blocks):
        raise ValueError("IV inputs must share a nonempty sample")
    exog, endog, instruments = blocks
    if endog.shape[1] == 0 or endog.shape[1] > instruments.shape[1]:
        raise ValueError("IV requires at least one excluded instrument per endogenous regressor")
    x = np.empty((exog.shape[1] + endog.shape[1], y.size))
    z = np.empty((exog.shape[1] + instruments.shape[1], y.size))
    x[:exog.shape[1]], x[exog.shape[1]:] = exog.T, endog.T
    z[:exog.shape[1]], z[exog.shape[1]:] = exog.T, instruments.T
    beta, _, _, _, _ = _fit(y, x, z, exog.shape[1], moments=False)
    return IvPointEstimate(beta)


def _fit(y, x, z, included, *, moments, stage_labels=None, wooldridge_regression=False):
    if not y.size:
        raise ValueError("IV inputs must share a nonempty sample")
    equations = len(x) - included
    beta = np.empty(x.shape[0], dtype=np.float64)
    pointer = ctypes.POINTER(ctypes.c_double)
    args = [y.size, len(x), len(z), *(a.ctypes.data_as(pointer) for a in (y, x, z, beta))]
    scores = bread = None
    first_stages = ()
    regression = None
    if moments:
        scores = np.empty((y.size, len(x)))
        bread = np.empty((len(x), len(x)))
        args.extend(a.ctypes.data_as(pointer) for a in (scores, bread))
        need_residuals = wooldridge_regression and len(z) < y.size
        if stage_labels is None and not need_residuals:
            status = library().arboris_estimation_iv_moments(*args)
            if wooldridge_regression and status == 0:
                regression = IvExogeneityTest(None, equations, None, "rank_deficient_augmented_design")
        else:
            output = _FirstStageBuffers(equations, z)
            status = library().arboris_estimation_iv_stages(
                *args[:3], included, *args[3:], *output.pointers())
            if status == 0 and wooldridge_regression:
                regression = _wooldridge_regression(y, x, output)
            if status == 0 and stage_labels is not None:
                targets, names = stage_labels
                first_stages = output.tables(targets, names, len(z) - included, z)
    else:
        status = library().arboris_estimation_iv(*args)
    _check_status(status)
    return beta, scores, bread, first_stages, regression


def _check_status(status):
    if status == 1:
        raise ValueError("invalid dimensions or nonfinite IV input")
    if status == 2:
        raise ValueError("IV design or projected regressors are rank deficient")
    if status != 0:
        raise ArithmeticError("IV calculation produced a nonfinite result")


class _FirstStageBuffers:
    def __init__(self, equations, design):
        q, n = design.shape
        if n <= q:
            raise ValueError("first-stage HC0 requires positive residual degrees of freedom")
        self.coefficients = np.empty((equations, q))
        self.residuals = np.empty((equations, n))
        self.bread = np.empty((q, q))
        self.resolved = np.empty(equations, dtype=np.uint8)

    def pointers(self):
        pointer = ctypes.POINTER(ctypes.c_double)
        arrays = (self.coefficients, self.residuals, self.bread)
        return (*(a.ctypes.data_as(pointer) for a in arrays),
                self.resolved.ctypes.data_as(ctypes.POINTER(ctypes.c_uint8)))

    def tables(self, targets, names, excluded_count, design, *, covariance_version=1):
        projection = design_projection(design) if covariance_version == 2 else None
        return tuple(_stage_table(target, names, excluded_count, row,
                                  hc_covariance(design, residual, self.bread, "HC0", covariance_version,
                                                projection=projection), resolved)
                     for target, row, residual, resolved in
                     zip(targets, self.coefficients, self.residuals, self.resolved, strict=True))


@dataclass(frozen=True)
class IvFirstStage:
    dependent: str
    names: tuple[str, ...]
    coefficients: np.ndarray
    standard_errors: np.ndarray
    covariance: np.ndarray
    wald_statistic: float | None
    wald_df: int
    wald_pvalue: float | None


def _stage_table(target, names, excluded_count, coefficients, covariance, resolved):
    from ..inference import standard_errors

    errors = standard_errors(covariance)
    statistic, probability = _trailing_wald(coefficients, covariance, excluded_count) if resolved else (None, None)
    return IvFirstStage(target, names, coefficients, errors, covariance,
                        statistic, excluded_count, probability)


def _trailing_wald(coefficients, covariance, count):
    from scipy.special import chdtrc

    value = ctypes.c_double()
    pointer = ctypes.POINTER(ctypes.c_double)
    status = library().arboris_estimation_excluded_wald(
        len(coefficients), count, coefficients.ctypes.data_as(pointer),
        covariance.ctypes.data_as(pointer), ctypes.byref(value))
    if status == 2:
        return None, None
    if status:
        raise ArithmeticError("nonfinite Wald calculation")
    return value.value, float(chdtrc(count, value.value))


@dataclass(frozen=True)
class IvExogeneityTest:
    statistic: float | None
    df: int
    pvalue: float | None
    reason: str | None

    @property
    def reference_distribution(self):
        return f"chi2({self.df})"


def _wooldridge_regression(y, design, first):
    from ..inference import hc0_covariance_from_design

    count = len(first.resolved)
    k = len(design) + count
    if not first.resolved.all():
        return IvExogeneityTest(None, count, None, "rank_deficient_augmented_design")
    if len(y) <= k:
        return IvExogeneityTest(None, count, None, "insufficient_residual_df")
    augmented = np.vstack((design, first.residuals))
    beta, residuals, bread = np.empty(k), np.empty(len(y)), np.empty((k, k))
    pointer = ctypes.POINTER(ctypes.c_double)
    status = library().arboris_estimation_ols_residual_bread(
        len(y), k, *(a.ctypes.data_as(pointer) for a in (y, augmented, beta, residuals, bread)))
    if status in (2, 4):
        reason = "rank_deficient_augmented_design" if status == 2 else "undefined_residual_variance"
        return IvExogeneityTest(None, count, None, reason)
    _check_status(status)
    covariance = hc0_covariance_from_design(augmented, residuals, bread)
    statistic, probability = _trailing_wald(beta, covariance, count)
    reason = "singular_restriction_covariance" if statistic is None else None
    return IvExogeneityTest(statistic, count, probability, reason)


@dataclass(frozen=True)
class IvEstimatingEquations:
    names: tuple[str, ...]
    row_positions: np.ndarray
    coefficients: np.ndarray
    scores: np.ndarray
    inverse_bread: np.ndarray

    first_stages: tuple[IvFirstStage, ...] = ()
    wooldridge_regression: IvExogeneityTest | None = None

    def hc0_covariance(self):
        """Evaluate the admitted unadjusted sandwich through the B11 native builder."""
        from ..inference import sandwich_covariance

        return sandwich_covariance(self.scores, self.inverse_bread, "HC0")


def _iv_sample(data, y, exog, endog, instruments, first_stage):
    from pandas.api.types import is_float_dtype, is_integer_dtype
    from ..engine.iv_spec import validate_iv_spec

    validate_iv_spec(y, exog, endog, instruments)
    roles = [y, *exog, *instruments, *endog]
    if "Intercept" in [*exog, *endog] or not data.columns.is_unique:
        raise ValueError("IV requires unique coefficient and source column names")
    if first_stage and "Intercept" in instruments:
        raise ValueError("first-stage terms require unique coefficient names")
    selected = borrow_design_columns(data, roles)
    if any(not (is_float_dtype(t) or is_integer_dtype(t)) for t in selected.dtypes):
        raise ValueError("IV input must use real numeric storage")
    if len(selected.columns) != len(roles):
        raise ValueError("IV requires unique coefficient and source column names")
    positions, sample = complete_numeric_design(selected)
    split = 2 + len(exog) + len(instruments)
    return positions, sample[0], sample[1:split], sample[split:]


def fit_2sls_frame(data, *, y, exog, endog, instruments, first_stage=False, wooldridge_regression=False):
    """Fit unweighted IV. Optional Wooldridge inference tests joint exogeneity under HC0."""
    positions, outcome, z, endogenous = _iv_sample(data, y, exog, endog, instruments, first_stage)
    included = 1 + len(exog)
    x = np.vstack((z[:included], endogenous))
    stage_labels = (endog, ("Intercept", *exog, *instruments)) if first_stage else None
    beta, scores, bread, stages, regression = _fit(outcome, x, z, included, moments=True,
                                                  stage_labels=stage_labels,
                                                  wooldridge_regression=wooldridge_regression)
    return IvEstimatingEquations(("Intercept", *exog, *endog), positions, beta, scores, bread, stages, regression)

@dataclass(frozen=True)
class IvFirstStageResult:
    row_positions: np.ndarray
    first_stages: tuple[IvFirstStage, ...]
    outcome: np.ndarray
    included: np.ndarray
    endogenous: np.ndarray
    instruments: np.ndarray


def first_stages_frame(data, *, y, exog, endog, instruments, covariance_version=1):
    """Fit only the first-stage equations on the registered IV complete-case sample.

    The retained outcome, intercept-inclusive exogenous design, endogenous regressors
    and excluded instruments are observation-major views for design verification.
    """
    check_covariance_version(covariance_version)
    positions, outcome, z, endogenous = _iv_sample(data, y, exog, endog, instruments, True)
    if not np.isfinite(outcome).all():
        raise ValueError("nonfinite IV outcome")
    n = len(outcome)
    names = ("Intercept", *exog, *instruments)
    end_exog = 1 + len(exog)
    output = _FirstStageBuffers(len(endog), z)
    pointer = ctypes.POINTER(ctypes.c_double)
    status = library().arboris_estimation_first_stages(
        n, len(endog), len(names), endogenous.ctypes.data_as(pointer), z.ctypes.data_as(pointer),
        *output.pointers())
    _check_status(status)
    stages = output.tables(endog, names, len(instruments), z, covariance_version=covariance_version)
    return IvFirstStageResult(positions, stages, outcome[:, None], z[:end_exog].T, endogenous.T, z[end_exog:].T)

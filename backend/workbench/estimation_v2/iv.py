"""In-process point-estimation boundary for a preselected, fully numeric IV sample."""

import ctypes
from dataclasses import dataclass

import numpy as np

from ._native import library


@dataclass(frozen=True)
class IvPointEstimate:
    coefficients: np.ndarray


def fit_2sls_arrays(y, exog, endog, instruments):
    """Fit y on [exog, endog] using [exog, instruments], in input column order."""
    beta, _, _, _ = _fit(y, exog, endog, instruments, moments=False)
    return IvPointEstimate(beta)


def _fit(y, exog, endog, instruments, *, moments, stage_labels=None):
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
    beta = np.empty(x.shape[0], dtype=np.float64)
    pointer = ctypes.POINTER(ctypes.c_double)
    args = [y.size, len(x), len(z), *(a.ctypes.data_as(pointer) for a in (y, x, z, beta))]
    scores = bread = None
    first_stages = ()
    if moments:
        scores = np.empty((y.size, len(x)))
        bread = np.empty((len(x), len(x)))
        args.extend(a.ctypes.data_as(pointer) for a in (scores, bread))
        if stage_labels is None:
            status = library().arboris_estimation_iv_moments(*args)
        else:
            targets, names = stage_labels
            output = _FirstStageBuffers(len(targets), z)
            status = library().arboris_estimation_iv_stages(
                *args[:3], exog.shape[1], *args[3:], *output.pointers())
            if status == 0:
                first_stages = output.tables(targets, names, instruments.shape[1], z)
    else:
        status = library().arboris_estimation_iv(*args)
    _check_status(status)
    return beta, scores, bread, first_stages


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

    def tables(self, targets, names, excluded_count, design):
        return tuple(_stage_table(target, names, excluded_count, design, row, residual, self.bread, resolved)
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


def _stage_table(target, names, excluded_count, design, coefficients, residuals, bread, resolved):
    from scipy.special import chdtrc
    from ..inference import hc0_covariance_from_design, standard_errors

    covariance = hc0_covariance_from_design(design, residuals, bread)
    errors = standard_errors(covariance)
    statistic = probability = None
    if resolved:
        value = ctypes.c_double()
        pointer = ctypes.POINTER(ctypes.c_double)
        status = library().arboris_estimation_excluded_wald(
            len(names), excluded_count, coefficients.ctypes.data_as(pointer),
            covariance.ctypes.data_as(pointer), ctypes.byref(value))
        if status == 0:
            statistic = value.value
            probability = float(chdtrc(excluded_count, statistic))
        elif status != 2:
            raise ArithmeticError("nonfinite first-stage Wald calculation")
    return IvFirstStage(target, names, coefficients, errors, covariance,
                        statistic, excluded_count, probability)


@dataclass(frozen=True)
class IvEstimatingEquations:
    names: tuple[str, ...]
    row_positions: np.ndarray
    coefficients: np.ndarray
    scores: np.ndarray
    inverse_bread: np.ndarray

    first_stages: tuple[IvFirstStage, ...] = ()

    def hc0_covariance(self):
        """Evaluate the admitted unadjusted sandwich through the B11 native builder."""
        from ..inference import sandwich_covariance

        return sandwich_covariance(self.scores, self.inverse_bread, "HC0")


def _iv_sample(data, y, exog, endog, instruments, first_stage):
    from pandas.api.types import is_float_dtype, is_integer_dtype
    from ..engine.iv_spec import validate_iv_spec

    validate_iv_spec(y, exog, endog, instruments)
    roles = [y, *exog, *endog, *instruments]
    if "Intercept" in [*exog, *endog] or not data.columns.is_unique:
        raise ValueError("IV requires unique coefficient and source column names")
    if first_stage and "Intercept" in instruments:
        raise ValueError("first-stage terms require unique coefficient names")
    selected = data.loc[:, roles]
    if any(not (is_float_dtype(t) or is_integer_dtype(t)) for t in selected.dtypes):
        raise ValueError("IV input must use real numeric storage")
    values = selected.to_numpy(dtype=np.float64, na_value=np.nan)
    positions = np.flatnonzero(~np.isnan(values).any(axis=1))
    if positions.size != len(values):
        values = values[positions]
    end_exog = 1 + len(exog)
    end_endog = end_exog + len(endog)
    return positions, values, end_exog, end_endog


def fit_2sls_frame(data, *, y, exog, endog, instruments, first_stage=False):
    """Fit an unweighted IV with an intercept and return total-bread B11 inputs."""
    positions, values, end_exog, end_endog = _iv_sample(data, y, exog, endog, instruments, first_stage)
    included = np.column_stack((np.ones(len(values)), values[:, 1:end_exog]))
    stage_labels = (endog, ("Intercept", *exog, *instruments)) if first_stage else None
    beta, scores, bread, stages = _fit(values[:, 0], included, values[:, end_exog:end_endog],
                                       values[:, end_endog:], moments=True, stage_labels=stage_labels)
    return IvEstimatingEquations(("Intercept", *exog, *endog), positions, beta, scores, bread, stages)

@dataclass(frozen=True)
class IvFirstStageResult:
    row_positions: np.ndarray
    first_stages: tuple[IvFirstStage, ...]
    outcome: np.ndarray
    included: np.ndarray
    endogenous: np.ndarray
    instruments: np.ndarray


def first_stages_frame(data, *, y, exog, endog, instruments):
    """Fit only the first-stage equations on the registered IV complete-case sample.

    The retained outcome, intercept-inclusive exogenous design, endogenous regressors
    and excluded instruments are observation-major views for design verification.
    """
    positions, values, end_exog, end_endog = _iv_sample(data, y, exog, endog, instruments, True)
    outcome = values[:, :1]
    if not np.isfinite(outcome).all():
        raise ValueError("nonfinite IV outcome")
    n = len(values)
    names = ("Intercept", *exog, *instruments)
    z = np.empty((len(names), n))
    z[0] = 1.
    z[1:end_exog] = values[:, 1:end_exog].T
    z[end_exog:] = values[:, end_endog:].T
    endogenous = np.ascontiguousarray(values[:, end_exog:end_endog].T)
    output = _FirstStageBuffers(len(endog), z)
    pointer = ctypes.POINTER(ctypes.c_double)
    status = library().arboris_estimation_first_stages(
        n, len(endog), len(names), endogenous.ctypes.data_as(pointer), z.ctypes.data_as(pointer),
        *output.pointers())
    _check_status(status)
    stages = output.tables(endog, names, len(instruments), z)
    return IvFirstStageResult(positions, stages, outcome, z[:end_exog].T, endogenous.T, z[end_exog:].T)

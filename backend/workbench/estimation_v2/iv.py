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
            m, q = endog.shape[1], len(z)
            if y.size <= q:
                raise ValueError("first-stage HC0 requires positive residual degrees of freedom")
            coefficients = np.empty((m, q))
            residuals = np.empty((m, y.size))
            instrument_bread = np.empty((q, q))
            resolved = np.empty(m, dtype=np.uint8)
            status = library().arboris_estimation_iv_stages(
                *args[:3], exog.shape[1], *args[3:],
                *(a.ctypes.data_as(pointer) for a in (coefficients, residuals, instrument_bread)),
                resolved.ctypes.data_as(ctypes.POINTER(ctypes.c_uint8)))
            if status == 0:
                targets, names = stage_labels
                first_stages = tuple(_stage_table(target, names, instruments.shape[1], z, row,
                                                  errors, instrument_bread, identified)
                                     for target, row, errors, identified in
                                     zip(targets, coefficients, residuals, resolved, strict=True))
    else:
        status = library().arboris_estimation_iv(*args)
    if status == 1:
        raise ValueError("invalid dimensions or nonfinite IV input")
    if status == 2:
        raise ValueError("IV design or projected regressors are rank deficient")
    if status != 0:
        raise ArithmeticError("IV calculation produced a nonfinite result")
    return beta, scores, bread, first_stages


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


def fit_2sls_frame(data, *, y, exog, endog, instruments, first_stage=False):
    """Fit an unweighted IV with an intercept and return total-bread B11 inputs."""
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
    included = np.column_stack((np.ones(len(values)), values[:, 1:end_exog]))
    stage_labels = (endog, ("Intercept", *exog, *instruments)) if first_stage else None
    beta, scores, bread, stages = _fit(values[:, 0], included, values[:, end_exog:end_endog],
                                       values[:, end_endog:], moments=True, stage_labels=stage_labels)
    return IvEstimatingEquations(("Intercept", *exog, *endog), positions, beta, scores, bread, stages)

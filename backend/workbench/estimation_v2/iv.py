"""In-process point-estimation boundary for a preselected, fully numeric IV sample."""

import ctypes
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import numpy as np

from .. import native_build


@dataclass(frozen=True)
class IvPointEstimate:
    coefficients: np.ndarray


@lru_cache(maxsize=1)
def _library():
    module = Path(__file__).resolve().parents[3] / "native" / "estimation"
    out = native_build.default_output(module)
    library_path = out / native_build.artifact_names(module)[0]
    before = library_path.stat()
    native_build.verify_build(module, out)
    lib = ctypes.CDLL(str(library_path))
    after = library_path.stat()
    if (before.st_dev, before.st_ino, before.st_ctime_ns) != (after.st_dev, after.st_ino, after.st_ctime_ns):
        raise native_build.NativeBuildError("estimation library changed during admission")
    lib.arboris_estimation_abi.argtypes = []
    lib.arboris_estimation_abi.restype = ctypes.c_uint32
    if lib.arboris_estimation_abi() != 1:
        raise native_build.NativeBuildError("unsupported estimation ABI")
    double = ctypes.POINTER(ctypes.c_double)
    lib.arboris_estimation_iv.argtypes = [ctypes.c_size_t] * 3 + [double] * 4
    lib.arboris_estimation_iv.restype = ctypes.c_int32
    lib.arboris_estimation_iv_moments.argtypes = [ctypes.c_size_t] * 3 + [double] * 6
    lib.arboris_estimation_iv_moments.restype = ctypes.c_int32
    return lib


def fit_2sls_arrays(y, exog, endog, instruments):
    """Fit y on [exog, endog] using [exog, instruments], in input column order."""
    beta, _, _ = _fit(y, exog, endog, instruments, moments=False)
    return IvPointEstimate(beta)


def _fit(y, exog, endog, instruments, *, moments):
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
    if moments:
        scores = np.empty((y.size, len(x)))
        bread = np.empty((len(x), len(x)))
        status = _library().arboris_estimation_iv_moments(
            *args, scores.ctypes.data_as(pointer), bread.ctypes.data_as(pointer))
    else:
        status = _library().arboris_estimation_iv(*args)
    if status == 1:
        raise ValueError("invalid dimensions or nonfinite IV input")
    if status == 2:
        raise ValueError("IV design or projected regressors are rank deficient")
    if status != 0:
        raise ArithmeticError("IV calculation produced a nonfinite result")
    return beta, scores, bread


@dataclass(frozen=True)
class IvEstimatingEquations:
    names: tuple[str, ...]
    row_positions: np.ndarray
    coefficients: np.ndarray
    scores: np.ndarray
    inverse_bread: np.ndarray

    def hc0_covariance(self):
        """Evaluate the admitted unadjusted sandwich through the B11 native builder."""
        from ..inference import sandwich_covariance

        return sandwich_covariance(self.scores, self.inverse_bread, "HC0")


def fit_2sls_frame(data, *, y, exog, endog, instruments):
    """Fit an unweighted IV with an intercept and return total-bread B11 inputs."""
    from pandas.api.types import is_float_dtype, is_integer_dtype
    from ..engine.iv_spec import validate_iv_spec

    validate_iv_spec(y, exog, endog, instruments)
    roles = [y, *exog, *endog, *instruments]
    if "Intercept" in [*exog, *endog] or not data.columns.is_unique:
        raise ValueError("IV requires unique coefficient and source column names")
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
    beta, scores, bread = _fit(values[:, 0], included, values[:, end_exog:end_endog],
                               values[:, end_endog:], moments=True)
    return IvEstimatingEquations(("Intercept", *exog, *endog), positions, beta, scores, bread)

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
    return lib


def fit_2sls_arrays(y, exog, endog, instruments):
    """Fit y on [exog, endog] using [exog, instruments], in input column order."""
    y, *blocks = (np.asarray(block) for block in (y, exog, endog, instruments))
    if any(block.dtype.kind not in "iuf" for block in (y, *blocks)):
        raise ValueError("IV input must use real numeric storage")
    y = np.ascontiguousarray(y, dtype=np.float64)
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
    status = _library().arboris_estimation_iv(
        y.size, len(x), len(z), *(a.ctypes.data_as(pointer) for a in (y, x, z, beta)))
    if status == 1:
        raise ValueError("invalid dimensions or nonfinite IV input")
    if status == 2:
        raise ValueError("IV design or projected regressors are rank deficient")
    if status != 0:
        raise ArithmeticError("IV calculation produced a nonfinite result")
    return IvPointEstimate(beta)

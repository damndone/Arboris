"""Validated in-process boundary to the sum-score sandwich covariance kernel."""
import ctypes
from functools import lru_cache
from operator import index
from pathlib import Path

import numpy as np

from .. import native_build


_METHODS = {"HC0": 0, "HC1": 1, "HC2": 2, "HC3": 3, "CR1": 4, "CR1S": 5, "HAC": 6}
_DOUBLE = ctypes.POINTER(ctypes.c_double)
_INT64 = ctypes.POINTER(ctypes.c_int64)


class _ClusterSizes(ctypes.Structure):
    _fields_ = [
        ("minimum", ctypes.c_size_t),
        ("maximum", ctypes.c_size_t),
        ("bins", ctypes.c_size_t * (8 * ctypes.sizeof(ctypes.c_size_t))),
    ]


@lru_cache(maxsize=1)
def _library():
    module = Path(__file__).resolve().parents[3] / "native" / "inference"
    out = native_build.default_output(module)
    path = out / native_build.artifact_names(module)[0]
    before = path.stat()
    native_build.verify_build(module, out)
    lib = ctypes.CDLL(str(path))
    after = path.stat()
    if (before.st_dev, before.st_ino, before.st_ctime_ns) != (after.st_dev, after.st_ino, after.st_ctime_ns):
        raise native_build.NativeBuildError("inference library changed during admission")
    lib.arboris_inference_abi.argtypes = []
    lib.arboris_inference_abi.restype = ctypes.c_uint32
    if lib.arboris_inference_abi() != 1:
        raise native_build.NativeBuildError("unsupported inference ABI")
    lib.arboris_inference_covariance.argtypes = [
        ctypes.c_size_t, ctypes.c_size_t, ctypes.c_uint32, ctypes.c_size_t,
        _DOUBLE, _DOUBLE, _DOUBLE, _INT64, _DOUBLE,
    ]
    lib.arboris_inference_hc_from_design.argtypes = [
        ctypes.c_size_t, ctypes.c_size_t, ctypes.c_uint32, _DOUBLE, _DOUBLE, _DOUBLE, _DOUBLE,
    ]
    lib.arboris_inference_hc_from_design.restype = ctypes.c_int32
    lib.arboris_inference_hc_from_projection.argtypes = [
        ctypes.c_size_t, ctypes.c_size_t, ctypes.c_uint32, _DOUBLE, _DOUBLE, _DOUBLE,
    ]
    lib.arboris_inference_hc_from_projection.restype = ctypes.c_int32
    lib.arboris_inference_covariance.restype = ctypes.c_int32
    lib.arboris_inference_cluster_qr.argtypes = [
        ctypes.c_size_t, ctypes.c_size_t, ctypes.c_size_t, ctypes.c_int32,
        _DOUBLE, _DOUBLE, _DOUBLE, _INT64, _DOUBLE, _DOUBLE,
    ]
    lib.arboris_inference_cluster_qr_diagnostics.argtypes = [
        *lib.arboris_inference_cluster_qr.argtypes, _DOUBLE, ctypes.POINTER(ctypes.c_size_t),
    ]
    lib.arboris_inference_cluster_qr_diagnostics.restype = ctypes.c_int32
    lib.arboris_inference_cluster_qr_summary.argtypes = [
        *lib.arboris_inference_cluster_qr_diagnostics.argtypes, ctypes.POINTER(_ClusterSizes),
    ]
    lib.arboris_inference_cluster_qr_summary.restype = ctypes.c_int32
    lib.arboris_inference_cluster_qr.restype = ctypes.c_int32
    lib.arboris_inference_standard_errors.argtypes = [ctypes.c_size_t, _DOUBLE, _DOUBLE]
    lib.arboris_inference_standard_errors.restype = ctypes.c_int32
    return lib


def _numeric(values, name):
    array = np.asarray(values)
    if array.dtype.kind not in "iuf":
        raise ValueError(f"{name} requires real numeric storage")
    return np.require(array, dtype=np.float64, requirements=["C", "A"])


def _identifiers(values, n):
    labels = np.asarray(values)
    if labels.shape != (n,) or labels.dtype.kind not in "iu":
        raise ValueError("cluster and time identifiers must be integer vectors matching score rows")
    if labels.dtype.kind == "u" and int(labels.max()) > np.iinfo(np.int64).max:
        raise ValueError("identifiers must fit in signed 64-bit storage")
    return np.require(labels, dtype=np.int64, requirements=["C", "A"])


def sandwich_covariance(scores, inverse_bread, method, *, leverage=None, clusters=None, time=None, bandwidth=None):
    """Return A^-1 M A^-T in estimator order. Inputs must describe the same full-rank fit.

    scores are per-row, already weighted estimating equations with n rows and k parameters.
    inverse_bread inverts the total negative score derivative. HC2/3 use design leverage.
    CR1 uses G/(G-1); CR1S also scales by (n-1)/(n-k). Bartlett HAC takes an explicitly
    ascending regular integer time grid and nonnegative lag count, without prewhitening.
    """
    if method not in _METHODS:
        raise ValueError(f"unsupported covariance method {method!r}")
    scores = _numeric(scores, "scores")
    if scores.ndim != 2:
        raise ValueError("scores must be a matrix")
    n, k = scores.shape
    bread = _numeric(inverse_bread, "inverse bread")
    if not 0 < k < n or bread.shape != (k, k):
        raise ValueError("scores and inverse bread must describe the same nonempty full-rank fit")
    if (leverage is not None) != (method in {"HC2", "HC3"}):
        raise ValueError("supply leverage only and always for HC2 and HC3")
    hats = None
    if leverage is not None:
        hats = _numeric(leverage, "leverage")
        if hats.shape != (n,):
            raise ValueError("leverage must match score rows")
    if (clusters is not None) != (method in {"CR1", "CR1S"}):
        raise ValueError("supply cluster labels only and always for clustered covariance")
    if (time is not None) != (method == "HAC") or (bandwidth is not None) != (method == "HAC"):
        raise ValueError("HAC requires both time and bandwidth")
    lag = 0
    if method == "HAC":
        lag = index(bandwidth)
        if isinstance(bandwidth, (bool, np.bool_)) or not 0 <= lag < n:
            raise ValueError("bandwidth must be an integer from zero through n-1")
    labels = None
    if clusters is not None or time is not None:
        labels = _identifiers(clusters if clusters is not None else time, n)
    result = np.empty((k, k))
    status = _library().arboris_inference_covariance(
        n, k, _METHODS[method], lag, scores.ctypes.data_as(_DOUBLE), bread.ctypes.data_as(_DOUBLE),
        hats.ctypes.data_as(_DOUBLE) if hats is not None else None,
        labels.ctypes.data_as(_INT64) if labels is not None else None, result.ctypes.data_as(_DOUBLE),
    )
    if status:
        raise ValueError({
            1: "invalid dimensions or nonfinite score or bread",
            2: "HC leverage correction is undefined",
            3: "cluster covariance needs at least two distinct clusters",
            4: "Bartlett HAC requires strictly increasing equally spaced time",
            5: "sandwich calculation produced a nonfinite covariance",
        }.get(status, "unknown inference error"))
    return result


def hc0_covariance_from_design(design, residuals, inverse_bread):
    return hc_covariance_from_design(design, residuals, inverse_bread, "HC0")


def _require_native_storage(values, name):
    if not (isinstance(values, np.ndarray) and values.dtype == np.float64
            and values.flags.c_contiguous and values.flags.aligned):
        raise ValueError(f"{name} requires aligned C-contiguous float64 storage")


def hc_covariance_from_projection(projection, residuals, method):
    """HC0 or HC1 from (X'X)^-1 X' with shape (k,n) and the fit's n residuals.

    Squaring each row's influence avoids the cancellation of a bread-meat-bread
    product on nearly collinear designs.
    """
    if method not in ("HC0", "HC1"):
        raise ValueError("projection covariance requires HC0 or HC1")
    _require_native_storage(projection, "projection")
    _require_native_storage(residuals, "residuals")
    if projection.ndim != 2:
        raise ValueError("projection must be a parameter-by-observation matrix")
    k, n = projection.shape
    if not 0 < k < n or residuals.shape != (n,):
        raise ValueError("inconsistent projection or residual dimensions")
    result = np.empty((k, k))
    status = _library().arboris_inference_hc_from_projection(
        n, k, _METHODS[method], projection.ctypes.data_as(_DOUBLE), residuals.ctypes.data_as(_DOUBLE),
        result.ctypes.data_as(_DOUBLE))
    if status:
        raise ValueError({
            1: "invalid dimensions or nonfinite projection or residual",
            5: "projection covariance produced a nonfinite result",
        }.get(status, "unknown inference error"))
    return result


def hc_covariance_from_design(design, residuals, inverse_bread, method):
    """HC0 or HC1 for score_i = residual_i * x_i, in the fit's original row order.

    Supply aligned, C-contiguous float64 arrays with shapes (k,n), (n,) and
    (k,k). Each design row is one fitted parameter's observation vector.
    """
    if method not in ("HC0", "HC1"):
        raise ValueError("design-only covariance requires HC0 or HC1")
    for values, name in ((design, "design"), (residuals, "residuals"), (inverse_bread, "inverse bread")):
        _require_native_storage(values, name)
    if design.ndim != 2:
        raise ValueError("design must be a parameter-by-observation matrix")
    k, n = design.shape
    if not 0 < k < n or residuals.shape != (n,) or inverse_bread.shape != (k, k):
        raise ValueError("inconsistent design, residual or inverse bread dimensions")
    result = np.empty((k, k))
    status = _library().arboris_inference_hc_from_design(
        n, k, _METHODS[method], design.ctypes.data_as(_DOUBLE), residuals.ctypes.data_as(_DOUBLE),
        inverse_bread.ctypes.data_as(_DOUBLE), result.ctypes.data_as(_DOUBLE),
    )
    if status:
        raise ValueError({
            1: "invalid dimensions or nonfinite score or bread",
            5: "sandwich calculation produced a nonfinite covariance",
        }.get(status, "unknown inference error"))
    return result


def cluster_covariance_qr(q, contrast_map, residual, clusters, method, *, return_diagnostics=False):
    """OLS CR2/CR3 given a thin orthonormal fit basis and rows of C R^-1.

    For X=QR and a linear contrast C beta, pass C @ inverse(R) in the same
    column order as Q. Return its covariance and, for CR2, one identity-target
    Satterthwaite df per row of C. Each input refers to the same ordered sample.
    Set return_diagnostics for a third result with the distinct cluster count
    and identity-target effective cluster counts in contrast_map row order.
    Cluster sizes count rows in this fit. The summary gives the minimum, maximum,
    singleton count and nonempty power-of-two bins with inclusive bounds.
    """
    if method not in {"CR2", "CR3"}:
        raise ValueError("cluster QR adjustment requires CR2 or CR3")
    q = _numeric(q, "QR basis")
    transform = _numeric(contrast_map, "contrast map")
    e = _numeric(residual, "residual")
    if q.ndim != 2:
        raise ValueError("QR basis must be a matrix")
    n, k = q.shape
    if not 0 < k < n or transform.ndim != 2 or transform.shape[1] != k or not len(transform) or e.shape != (n,):
        raise ValueError("inconsistent fit, contrast or residual dimensions")
    ids = _identifiers(clusters, n)
    count = len(transform)
    covariance = np.empty((count, count))
    df = np.empty(count) if method == "CR2" else None
    effective = np.empty(count) if return_diagnostics else None
    cluster_count = ctypes.c_size_t()
    sizes = _ClusterSizes() if return_diagnostics else None
    status = _library().arboris_inference_cluster_qr_summary(
        n, k, count, 2 if method == "CR2" else 3,
        q.ctypes.data_as(_DOUBLE), transform.ctypes.data_as(_DOUBLE),
        e.ctypes.data_as(_DOUBLE), ids.ctypes.data_as(_INT64), covariance.ctypes.data_as(_DOUBLE),
        df.ctypes.data_as(_DOUBLE) if df is not None else None,
        effective.ctypes.data_as(_DOUBLE) if return_diagnostics else None,
        ctypes.byref(cluster_count) if return_diagnostics else None,
        ctypes.byref(sizes) if sizes is not None else None,
    )
    if status:
        raise ValueError({
            1: "invalid dimensions or nonfinite cluster fit",
            3: "cluster covariance needs at least two distinct clusters",
            5: "nonfinite cluster covariance",
            6: "cluster leverage adjustment or contrast degrees of freedom undefined",
            7: "cluster covariance needs an orthonormal QR basis",
            8: "effective cluster count is undefined for this contrast",
        }.get(status, "unknown cluster inference error"))
    if return_diagnostics:
        return covariance, df, {
            "n_clusters": cluster_count.value, "working_target": "identity",
            "effective_clusters": effective.tolist(),
            "singleton_clusters": sizes.bins[0],
            "cluster_sizes": {
                "min": sizes.minimum, "max": sizes.maximum,
                "bins": [
                    {"lower": 1 << j, "upper": (1 << (j + 1)) - 1, "n_clusters": count}
                    for j, count in enumerate(sizes.bins) if count
                ],
            },
        }
    return covariance, df


def standard_errors(covariance):
    """Return square roots of the covariance diagonal in coefficient or contrast order."""
    matrix = _numeric(covariance, "covariance")
    if matrix.ndim != 2 or not len(matrix) or matrix.shape[0] != matrix.shape[1]:
        raise ValueError("covariance must be a nonempty square matrix")
    result = np.empty(len(matrix))
    status = _library().arboris_inference_standard_errors(
        len(matrix), matrix.ctypes.data_as(_DOUBLE), result.ctypes.data_as(_DOUBLE),
    )
    if status:
        raise ValueError("standard errors require finite nonnegative variances")
    return result

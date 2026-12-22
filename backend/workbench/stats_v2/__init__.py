"""Verified Rust rank and percentile kernels over finite, one-dimensional float64 samples."""

import ctypes
from functools import lru_cache
import math
from pathlib import Path

import numpy as np
from scipy.special import gammaincc, stdtr

from workbench.native_build import artifact_names, default_output, verify_build

_DOUBLE = ctypes.POINTER(ctypes.c_double)
_SIZE = ctypes.c_size_t
_COUNT = ctypes.POINTER(ctypes.c_uint64)
_BYTE = ctypes.POINTER(ctypes.c_uint8)


@lru_cache(maxsize=1)
def _library():
    module = Path(__file__).resolve().parents[3] / "native/stats_core"
    directory = default_output(module)
    verify_build(module, directory)
    lib = ctypes.CDLL(str(directory / artifact_names(module)[0]))
    lib.arboris_stats_core_abi.argtypes = []
    lib.arboris_stats_core_abi.restype = ctypes.c_int32
    if lib.arboris_stats_core_abi() != 1:
        raise RuntimeError("Rust statistics ABI mismatch")
    lib.arboris_type2_percentiles.argtypes = [_DOUBLE, _SIZE, _BYTE, _SIZE, _DOUBLE]
    lib.arboris_rank_correlations.argtypes = [_DOUBLE, _DOUBLE, _SIZE, _DOUBLE]
    lib.arboris_rank_correlations.restype = ctypes.c_int32
    lib.arboris_group_rank_test.argtypes = [_DOUBLE, _SIZE, ctypes.POINTER(_SIZE), _SIZE, _DOUBLE]
    lib.arboris_kruskal_wallis.argtypes = lib.arboris_group_rank_test.argtypes
    lib.arboris_kruskal_wallis.restype = ctypes.c_int32
    lib.arboris_type2_percentiles.restype = lib.arboris_group_rank_test.restype = ctypes.c_int32
    lib.arboris_chi_square.argtypes = [_COUNT, _SIZE, _SIZE, _DOUBLE]
    lib.arboris_chi_square.restype = ctypes.c_int32
    return lib


def _sample(values):
    source = np.asarray(values)
    if source.ndim != 1 or source.dtype.kind not in "biuf" or source.dtype.itemsize > 8:
        raise ValueError("numeric vector of at most 64-bit elements required")
    if source.dtype.kind in "iu" and source.size and (
        int(source.min()) < -(2**53) or int(source.max()) > 2**53
    ):
        raise ValueError("integer sample exceeds the exact float64 range")
    return np.require(source, dtype=np.float64, requirements=["C", "A"])


def type2_percentiles(values, percentages):
    """R type-2 quantiles at integer percentages in request order, including endpoints."""
    data = _sample(values)
    requested = np.asarray(percentages)
    if requested.ndim != 1 or requested.dtype.kind not in "iu" or np.any((requested < 0) | (requested > 100)):
        raise ValueError("integer percentages from 0 through 100 required")
    probs = np.ascontiguousarray(requested, dtype=np.uint8)
    result = np.empty(probs.size)
    status = _library().arboris_type2_percentiles(
        data.ctypes.data_as(_DOUBLE), data.size, probs.ctypes.data_as(_BYTE), probs.size, result.ctypes.data_as(_DOUBLE)
    )
    if status:
        raise ValueError("percentiles require a nonempty finite sample")
    return result


def rank_test(samples, *, kruskal_wallis=False):
    """Use Kruskal–Wallis when requested or for three or more groups, else Mann–Whitney U."""
    groups = [_sample(sample) for sample in samples]
    sizes = np.array([group.size for group in groups], dtype=np.uintp)
    if len(groups) < 2 or not sizes.all() or int(sizes.sum()) > 1_000_000:
        raise ValueError("rank tests require nonempty groups and at most one million observations")
    data = np.concatenate(groups)
    result = np.empty(3)
    lib = _library()
    kernel = lib.arboris_kruskal_wallis if kruskal_wallis else lib.arboris_group_rank_test
    status = kernel(
        data.ctypes.data_as(_DOUBLE), data.size, sizes.ctypes.data_as(ctypes.POINTER(_SIZE)),
        len(groups), result.ctypes.data_as(_DOUBLE)
    )
    if status == 2:
        raise ValueError("Kruskal-Wallis is undefined when all observations are identical")
    if status == 3:
        raise ValueError("exact Mann-Whitney exceeds the supported group-size product of 65536")
    if status:
        raise ValueError("rank tests require finite samples")
    statistic, tail, kind = result
    if kind == 1:
        tail = math.erfc(tail / math.sqrt(2.))
    elif kind == 2:
        tail = gammaincc((len(groups) - 1) / 2., tail / 2.)
    return float(statistic), float(tail)


def rank_correlations(x, y):
    """Spearman rho (asymptotic t) and Kendall tau-b (auto exact/normal)."""
    x, y = _sample(x), _sample(y)
    if x.size != y.size:
        raise ValueError("rank correlations require matched observations")
    result = np.empty(4)
    status = _library().arboris_rank_correlations(
        x.ctypes.data_as(_DOUBLE), y.ctypes.data_as(_DOUBLE), x.size, result.ctypes.data_as(_DOUBLE)
    )
    if status == 2:
        raise ValueError("rank correlation is undefined for constant inputs")
    if status:
        raise ValueError("rank correlations require 3 to 1,000,000 finite observation pairs")
    rho, tau, kendall_arg, normal = result
    df = x.size - 2
    if abs(rho) == 1.:
        spearman_p = 0.
    else:
        t = abs(rho) * math.sqrt(df / ((1. - rho) * (1. + rho)))
        spearman_p = 2. * stdtr(df, -t)
    kendall_p = math.erfc(kendall_arg / math.sqrt(2.)) if normal else kendall_arg
    return (float(rho), float(spearman_p)), (float(tau), float(kendall_p))


def chi_square(counts):
    """Pearson independence test over integer counts; correct 2-by-2 tables for continuity."""
    table = np.asarray(counts)
    if table.ndim != 2 or min(table.shape) < 2 or table.dtype.kind not in "iu":
        raise ValueError("an integer contingency table with at least two rows and columns is required")
    if table.dtype.kind == "i" and table.min() < 0:
        raise ValueError("contingency counts must be nonnegative")
    table = np.require(table, dtype=np.uint64, requirements=["C", "A"])
    result = ctypes.c_double()
    rows, columns = table.shape
    status = _library().arboris_chi_square(table.ctypes.data_as(_COUNT), rows, columns, ctypes.byref(result))
    if status == 2:
        raise ValueError("chi-square requires positive row and column margins")
    if status:
        raise ValueError("chi-square requires a total count no greater than 2**53")
    df = (rows - 1) * (columns - 1)
    return result.value, float(gammaincc(df / 2., result.value / 2.)), df

"""Verified Rust rank and percentile kernels over finite, one-dimensional float64 samples."""

import ctypes
from functools import lru_cache
import math
from pathlib import Path

import numpy as np
from scipy.special import fdtrc, gammaincc, stdtr, stdtrit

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
    lib.arboris_adjust_probabilities.argtypes = [_DOUBLE, _SIZE, ctypes.c_uint8, _DOUBLE]
    lib.arboris_adjust_probabilities.restype = ctypes.c_int32
    lib.arboris_type2_percentiles.argtypes = [_DOUBLE, _SIZE, _BYTE, _SIZE, _DOUBLE]
    lib.arboris_rank_correlations.argtypes = [_DOUBLE, _DOUBLE, _SIZE, _DOUBLE]
    lib.arboris_rank_correlations.restype = ctypes.c_int32
    lib.arboris_group_rank_test.argtypes = [_DOUBLE, _SIZE, ctypes.POINTER(_SIZE), _SIZE, _DOUBLE]
    lib.arboris_kruskal_wallis.argtypes = lib.arboris_group_rank_test.argtypes
    lib.arboris_kruskal_wallis.restype = ctypes.c_int32
    lib.arboris_type2_percentiles.restype = lib.arboris_group_rank_test.restype = ctypes.c_int32
    lib.arboris_chi_square.argtypes = [_COUNT, _SIZE, _SIZE, _DOUBLE]
    lib.arboris_chi_square.restype = ctypes.c_int32
    lib.arboris_group_moments.argtypes = lib.arboris_group_rank_test.argtypes
    lib.arboris_group_moments.restype = ctypes.c_int32
    lib.arboris_centred_products.argtypes = lib.arboris_rank_correlations.argtypes
    lib.arboris_centred_products.restype = ctypes.c_int32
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


def adjust_probabilities(values, method="holm"):
    """Keep group multiplication order and scan division, including NumPy's signed-zero ties."""
    code = {"holm": 0, "fdr_bh": 1, "holm_bh": 2}.get(method)
    if code is None:
        raise ValueError("unknown multiple-testing adjustment")
    data = _sample(values)
    result = np.empty((2, data.size) if method == "holm_bh" else data.size)
    if _library().arboris_adjust_probabilities(
        data.ctypes.data_as(_DOUBLE), data.size, code, result.ctypes.data_as(_DOUBLE)
    ):
        raise ValueError("multiple testing requires finite probabilities in [0, 1]")
    if method == "fdr_bh" and np.signbit(data).any():
        order = np.argsort(data)[::-1]
        result[order] = np.minimum.accumulate(np.copysign(result[order], data[order]))
    return result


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


def _moments(samples, minimum):
    """Sizes and one row for each sample: its mean in two parts, a unit, and the sums of the
    second to fourth powers of the deviations in that unit."""
    groups = [_sample(sample) for sample in samples]
    sizes = np.array([group.size for group in groups], dtype=np.uintp)
    if not groups or sizes.min() < minimum:
        raise ValueError(f"every sample needs at least {minimum} observation(s)")
    data, result = np.concatenate(groups), np.empty((len(groups), 6))
    status = _library().arboris_group_moments(
        data.ctypes.data_as(_DOUBLE), data.size, sizes.ctypes.data_as(ctypes.POINTER(_SIZE)), len(groups),
        result.ctypes.data_as(_DOUBLE))
    if status == 2:
        raise ValueError("the sum of the sample exceeds the range of a double")
    if status:
        raise ValueError("moments require finite samples")
    return sizes.astype(np.float64), result


def _in_data_units(value, unit):
    """A sum of squares back in the units of the data, or None where a double cannot hold it."""
    result = float(value) * float(unit) * float(unit)
    return result if math.isfinite(result) and (result > 0) == (value > 0) else None


def summarize_moments(values):
    """Mean, sample variance, and population skewness and kurtosis as Stata's summarize, detail.

    The variance is None for one observation or beyond the range of a double.
    """
    (n,), ((mean, _, unit, second, third, fourth),) = _moments([values], 1)
    spread = second / n
    return {"n": int(n), "mean": float(mean), "variance": _in_data_units(second / (n - 1), unit) if n > 1 else None,
            "skewness": float(third / n / spread**1.5) if spread > 0 else None,
            "kurtosis": float(fourth / n / spread**2) if spread > 0 else None}


def _t_result(estimate, error, df, level):
    if not error > 0:
        raise ValueError("the t statistic is undefined when the observations do not vary")
    statistic = float(estimate / error)
    half = float(stdtrit(df, .5 + level / 2.)) * error
    return {"statistic": statistic, "p_value": float(2. * stdtr(df, -abs(statistic))), "df": float(df),
            "estimate": float(estimate), "std_error": float(error),
            "interval": (float(estimate - half), float(estimate + half))}


def _gap(left, right):
    """Difference of two means that each come in two parts."""
    return (left[0] - right[0]) + (left[1] - right[1])


def _deviation(row, divisor):
    """Square root of a sum of squared deviations over a divisor, in the units of the data."""
    return row[2] * math.sqrt(row[3] / divisor)


def mean_test(values, *, against=0., level=.95):
    """One-sample Student t test. A paired test is this test on the differences."""
    (n,), (row,) = _moments([values], 2)
    result = _t_result(_gap(row, (float(against), 0.)), _deviation(row, (n - 1.) * n), n - 1., level)
    return result | {"estimate": float(row[0]), "interval": tuple(bound + against for bound in result["interval"])}


def mean_difference_test(left, right, *, equal_variances=False, level=.95):
    """Welch's t test, or Student's when equal variances are assumed. The estimate is left minus right."""
    (n, m), (first, second) = _moments([left, right], 2)
    if equal_variances:
        df = n + m - 2.
        error = math.hypot(_deviation(first, df), _deviation(second, df)) * math.sqrt(1. / n + 1. / m)
        return _t_result(_gap(first, second), error, df, level)
    parts = _deviation(first, (n - 1.) * n), _deviation(second, (m - 1.) * m)
    error = math.hypot(*parts)
    shares = [(part / error)**4 if error else 0. for part in parts]
    df = 1. / (shares[0] / (n - 1.) + shares[1] / (m - 1.)) if error else 1.
    return _t_result(_gap(first, second), error, df, level)


def one_way_anova(samples):
    """Equality of group means, with the sums of squares between and within the groups.

    A sum of squares beyond the range of a double is None. The F statistic does not need it.
    """
    sizes, rows = _moments(samples, 1)
    count = float(sizes.sum())
    df = len(rows) - 1., count - len(rows)
    if len(rows) < 2 or df[1] < 1:
        raise ValueError("an analysis of variance needs two groups and more observations than groups")
    varying = rows[rows[:, 3] > 0]
    if not len(varying):
        raise ValueError("the F statistic is undefined when no group varies")
    unit = varying[:, 2].max()
    within = math.fsum((varying[:, 2] / unit)**2 * varying[:, 3])
    shifts = np.array([_gap(row, rows[0]) for row in rows]) / unit
    centre = math.fsum(sizes * shifts) / count
    between = math.fsum(sizes * (shifts - centre)**2)
    statistic = between / df[0] / (within / df[1])
    return {"statistic": float(statistic), "p_value": float(fdtrc(*df, statistic)), "df": df,
            "between": _in_data_units(between, unit), "within": _in_data_units(within, unit)}


def pearson_correlation(x, y):
    """Pearson's r and its two-sided t probability."""
    x, y = _sample(x), _sample(y)
    if x.size != y.size or x.size < 3:
        raise ValueError("a correlation needs at least three matched observations")
    result = np.empty(3)
    status = _library().arboris_centred_products(
        x.ctypes.data_as(_DOUBLE), y.ctypes.data_as(_DOUBLE), x.size, result.ctypes.data_as(_DOUBLE))
    if status:
        raise ValueError("a correlation needs finite observations whose sum stays in the range of a double")
    if not result[:2].min() > 0:
        raise ValueError("a correlation is undefined for constant inputs")
    r = float(np.clip(result[2] / math.sqrt(result[0]) / math.sqrt(result[1]), -1., 1.))
    df = x.size - 2.
    if abs(r) == 1.:
        return r, 0.
    return r, float(2. * stdtr(df, -abs(r) * math.sqrt(df / ((1. - r) * (1. + r)))))

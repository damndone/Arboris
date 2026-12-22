"""Rust math kernels (native/kernels), bit-identical to the NumPy code they replace.

The kernels repeat NumPy's generator and its summation order, so a result never depends on
whether they are built. An absent library selects the Python path. A broken one fails. Those
bits depend on this build of NumPy, so the library proves itself once against NumPy and stands
aside if they disagree. Negative zero selects the Python path, because partition does not
order it against zero.
"""
from __future__ import annotations

import ctypes
from functools import lru_cache
import logging
from pathlib import Path
import sys

import numpy as np

_LOG = logging.getLogger(__name__)
_NAME = 'libarboris_kernels.' + {'darwin': 'dylib', 'win32': 'dll'}.get(sys.platform, 'so')
_DOUBLE = ctypes.POINTER(ctypes.c_double)
_U64 = ctypes.POINTER(ctypes.c_uint64)
_I64 = ctypes.POINTER(ctypes.c_int64)
_SIZE = ctypes.c_size_t
_STATISTICS = {'mean': 0, 'median': 1, 'difference_in_means': 0, 'difference_in_medians': 1}


def _doubles(array):
    return array.ctypes.data_as(_DOUBLE)


def _open(path):
    library = ctypes.CDLL(str(path))
    library.arboris_kernels_abi.restype = ctypes.c_int32
    if library.arboris_kernels_abi() != 2:
        raise RuntimeError('native kernels ABI mismatch; rebuild with native/kernels/build.py')
    library.arboris_bootstrap.argtypes = [_DOUBLE, _SIZE, _U64, _SIZE, ctypes.c_int32, _DOUBLE]
    library.arboris_center_two_way.argtypes = [_DOUBLE, _SIZE, _SIZE, _I64, _SIZE, _I64, _SIZE, ctypes.c_double, _SIZE]
    library.arboris_grouped_sums.argtypes = [_DOUBLE, _SIZE, _SIZE, ctypes.c_uint8, _I64, _DOUBLE, _SIZE, _DOUBLE]
    library.arboris_jackknife.argtypes = [_DOUBLE, _SIZE, ctypes.c_int32, _DOUBLE]
    library.arboris_exact_permutation.argtypes = [_DOUBLE, _SIZE, _SIZE, _SIZE, ctypes.c_int32, _DOUBLE]
    library.arboris_permutation.argtypes = [_DOUBLE, _SIZE, _SIZE, _U64, _SIZE, ctypes.c_int32, _DOUBLE]
    library.arboris_omission_variances.argtypes = [_DOUBLE, _SIZE, _SIZE, _DOUBLE]
    library.arboris_weighted_pairs.argtypes = [_DOUBLE, _DOUBLE, _SIZE, ctypes.c_uint8, _DOUBLE]
    library.arboris_silhouette.argtypes = [_DOUBLE, _SIZE, _U64, _U64, _SIZE, _DOUBLE]
    library.arboris_norm_bounds.argtypes = [_DOUBLE, _SIZE, _SIZE, ctypes.c_uint8, _DOUBLE, _SIZE, _I64, _SIZE, _DOUBLE]
    library.arboris_min_distances.argtypes = [_DOUBLE, _SIZE, _SIZE, _DOUBLE, _SIZE, _DOUBLE]
    library.arboris_lloyd_step.argtypes = [_DOUBLE, _SIZE, _SIZE, _DOUBLE, _SIZE, _I64, _DOUBLE]
    library.arboris_ph_sweep.argtypes = [_DOUBLE, _SIZE, _SIZE, _DOUBLE, _DOUBLE, _I64,
                                         ctypes.POINTER(ctypes.c_uint8), _DOUBLE, _DOUBLE]
    library.arboris_python_sum.argtypes = [_DOUBLE, _SIZE, _DOUBLE]
    for function in (library.arboris_center_two_way, library.arboris_grouped_sums,
                     library.arboris_bootstrap, library.arboris_permutation, library.arboris_min_distances,
                     library.arboris_lloyd_step, library.arboris_ph_sweep, library.arboris_python_sum,
                     library.arboris_silhouette, library.arboris_jackknife, library.arboris_exact_permutation,
                     library.arboris_omission_variances, library.arboris_weighted_pairs, library.arboris_norm_bounds):
        function.restype = ctypes.c_int32
    return library


def _checked(status):
    if status != 0:
        raise RuntimeError('native kernel failed')


def _library_bootstrap(library, values, seeds, statistic):
    keys = np.asarray(seeds, dtype=np.uint64)
    out = np.empty(len(keys))
    _checked(library.arboris_bootstrap(_doubles(values), len(values), keys.ctypes.data_as(_U64),
                                       len(keys), _STATISTICS[statistic], _doubles(out)))
    return out


def _library_center_two_way(library, values, units, periods, n_units, n_periods, tolerance, limit):
    out = values.copy(order='C').reshape(len(values), -1)
    status = library.arboris_center_two_way(
        _doubles(out), *out.shape, units.ctypes.data_as(_I64), n_units,
        periods.ctypes.data_as(_I64), n_periods, tolerance, limit,
    )
    if status == 2:
        return None
    if status != 3:
        _checked(status)
    return out, status == 0


def _library_grouped_sums(library, values, codes, groups, weights):
    out = np.empty((groups, values.shape[1]))
    _checked(library.arboris_grouped_sums(
        _doubles(values), *values.shape, values.flags.f_contiguous, codes.ctypes.data_as(_I64),
        None if weights is None else _doubles(weights), groups, _doubles(out),
    ))
    return out


def _library_jackknife(library, values, statistic):
    out = np.empty(len(values))
    _checked(library.arboris_jackknife(_doubles(values), len(values), _STATISTICS[statistic], _doubles(out)))
    return out


def _library_exact_permutation(library, values, left, count, statistic):
    out = np.empty(count)
    _checked(library.arboris_exact_permutation(_doubles(values), len(values), left, count,
                                               _STATISTICS[statistic], _doubles(out)))
    return out


def _library_permutation(library, pooled, left, seeds, statistic):
    keys = np.asarray(seeds, dtype=np.uint64)
    out = np.empty(len(keys))
    _checked(library.arboris_permutation(_doubles(pooled), len(pooled), left, keys.ctypes.data_as(_U64),
                                         len(keys), _STATISTICS[statistic], _doubles(out)))
    return out


def _library_lloyd(library, values, centers):
    labels = np.empty(len(values), dtype=np.int64)
    updated = np.empty_like(centers)
    _checked(library.arboris_lloyd_step(_doubles(values), len(values), values.shape[1], _doubles(centers),
                                        len(centers), labels.ctypes.data_as(_I64), _doubles(updated)))
    return labels, updated


def _library_omission_variances(library, values):
    out = np.empty(values.shape[1])
    _checked(library.arboris_omission_variances(_doubles(values), *values.shape, _doubles(out)))
    return out


def _library_weighted_pairs(library, values, weights, squared):
    out = np.empty(1)
    _checked(library.arboris_weighted_pairs(_doubles(values), _doubles(weights), len(values),
                                           squared, _doubles(out)))
    return float(out[0])


def _library_silhouette(library, distances, positions, offsets):
    scores = np.empty(len(positions))
    status = library.arboris_silhouette(
        _doubles(distances), len(positions), positions.ctypes.data_as(_U64),
        offsets.ctypes.data_as(_U64), len(offsets) - 1, _doubles(scores),
    )
    if status == 2:
        return None
    _checked(status)
    return scores


def _library_norm_bounds(library, values, scales, anchor, positions):
    bounds = np.empty(len(positions))
    status = library.arboris_norm_bounds(
        _doubles(values), *values.shape, values.flags.f_contiguous, _doubles(scales), anchor,
        positions.ctypes.data_as(_I64), len(positions), _doubles(bounds),
    )
    if status == 2:
        return None
    _checked(status)
    return bounds


def _library_min(library, values, centers):
    out = np.empty(len(values))
    _checked(library.arboris_min_distances(_doubles(values), len(values), values.shape[1],
                                           _doubles(centers), len(centers), _doubles(out)))
    return out


def _library_ph_sweep(library, x, weights, g, rows, event):
    size, width = x.shape
    score, information = np.zeros(width), np.zeros((2 * width, 2 * width))
    flags = np.asarray(event, dtype=np.uint8)
    _checked(library.arboris_ph_sweep(_doubles(x), size, width, _doubles(weights), _doubles(g),
                                      rows.ctypes.data_as(_I64), flags.ctypes.data_as(ctypes.POINTER(ctypes.c_uint8)),
                                      _doubles(score), _doubles(information)))
    return score, information


def _library_python_sum(library, values):
    out = np.empty(1)
    _checked(library.arboris_python_sum(_doubles(values), len(values), _doubles(out)))
    return float(out[0])


def _same(left, right):
    return np.asarray(left, dtype=float).tobytes() == np.asarray(right, dtype=float).tobytes()


def _agrees_with_reference(library) -> bool:
    rng = np.random.default_rng(20261102)
    seeds = [0, 1, 2**31, 2**32, 2**63 - 1]
    for size in (2, 9, 130, 1001, 1002):
        values = rng.normal(size=size)
        for name, reduce in (('mean', np.mean), ('median', np.median)):
            expected = [reduce(values[np.random.default_rng(seed).integers(0, size, size=size)]) for seed in seeds]
            if not _same(_library_bootstrap(library, values, seeds, name), expected):
                return False
            if size in (9, 130):
                indices = [0, size // 2, size - 1]
                expected = [reduce(np.delete(values, index)) for index in indices]
                if not _same(_library_jackknife(library, values, name)[indices], expected):
                    return False
            left = max(1, size // 3)
            shuffled = [np.random.default_rng(seed).permutation(values) for seed in seeds]
            expected = [reduce(item[:left]) - reduce(item[left:]) for item in shuffled]
            if not _same(_library_permutation(library, values, left, seeds, name), expected):
                return False
    exact = _library_exact_permutation(library, np.array([2., 5., 8., 9.]), 2, 6, 'difference_in_means')
    if not _same(exact, [-5., -2., -1., 1., 2., 5.]):
        return False
    items = np.asfortranarray(np.random.default_rng(12).normal(size=(131, 10)))
    expected = [np.var(np.delete(items, i, axis=1).sum(axis=1), ddof=1) for i in range(items.shape[1])]
    if not _same(_library_omission_variances(library, items), expected):
        return False
    codes = np.arange(len(items), dtype=np.int64) % 7
    expected = np.zeros((7, items.shape[1]))
    np.add.at(expected, codes, items * items[:, :1])
    if not _same(_library_grouped_sums(library, items, codes, 7, items[:, 0]), expected):
        return False
    periods = np.arange(len(items), dtype=np.int64) % 5
    first = items[:, 0] - (np.bincount(codes, weights=items[:, 0]) / np.bincount(codes))[codes]
    expected = first - (np.bincount(periods, weights=first) / np.bincount(periods))[periods]
    projected = _library_center_two_way(library, items, codes, periods, 7, 5, np.inf, 1)
    if projected is None or not projected[1] or not _same(projected[0][:, 0], expected):
        return False
    positions = np.arange(1, 12, dtype=np.int64)
    scales = np.arange(1., items.shape[1] + 1.)
    lower = _library_norm_bounds(library, items, scales, 0, positions)
    if lower is None or any(bound > np.linalg.norm((items[0] - items[i]) / scales)
                            for bound, i in zip(lower, positions, strict=True)):
        return False
    vector = items[:97, 0]
    matrix = np.random.default_rng(42).uniform(size=(97, 97))
    if (not _same(_library_weighted_pairs(library, vector, matrix, False),
                  (matrix * vector[:, None] * vector[None, :]).sum())
            or not _same(_library_weighted_pairs(library, vector, matrix, True),
                         ((vector[:, None] - vector[None, :]) ** 2 * matrix).sum())):
        return False
    distances = np.abs(np.subtract.outer([0., 2., 3.], [0., 2., 3.]))
    scores = _library_silhouette(library, distances, np.array([0, 2, 1], dtype=np.uint64),
                                  np.array([0, 2, 3], dtype=np.uint64))
    if scores is None or not _same(scores, [-1 / 3, 1., -2 / 3]):
        return False
    for rows, width, clusters in ((60, 1, 3), (200, 3, 4), (300, 9, 5), (150, 20, 2)):
        values = rng.normal(size=(rows, width))
        centers = values[:clusters].copy()
        distances = np.square(values[:, None, :] - centers[None, :, :]).sum(axis=2)
        labels, updated = _library_lloyd(library, values, centers)
        if (not _same(_library_min(library, values, centers), np.min(distances, axis=1))
                or not np.array_equal(labels, np.argmin(distances, axis=1))
                or not _same(updated, [values[labels == c].mean(axis=0) for c in range(clusters)])):
            return False
    for rows, width in ((50, 1), (400, 2), (300, 5)):
        x = rng.normal(size=(rows, width))
        weights = np.exp(x @ np.full(width, .1))
        g = rng.normal(size=rows)
        order = rng.permutation(rows).astype(np.int64)
        event = rng.random(rows) < .7
        score, information = _library_ph_sweep(library, x, weights, g, order, event)
        expected = _reference_ph_sweep(x, weights, g, order, event)
        if not _same(score, expected[0]) or not _same(information, expected[1]):
            return False
    cancelling = np.concatenate([rng.normal(size=500) * 1e16, rng.normal(size=500), -rng.normal(size=500) * 1e16])
    for values in (rng.normal(size=1001), cancelling, np.array([-0.0, -0.0]), np.array([1e308, 1e308, -1.0]),
                   np.array([np.inf, 1.0, -np.inf]), np.array([2.5])):
        if not _same(_library_python_sum(library, values), sum(map(float, values))):
            return False
    return True


def _reference_ph_sweep(x, weights, g, order, event):
    """ph_score_test's loop when no two rows share a failure time."""
    p = x.shape[1]
    score, information = np.zeros(p), np.zeros((2 * p, 2 * p))
    s0, s1, s2 = 0., np.zeros(p), np.zeros((p, p))
    for row in order:
        xr, wr = x[[row]], weights[[row]]
        s0 += wr.sum()
        s1 += xr.T @ wr
        s2 += xr.T @ (xr * wr[:, None])
        if not event[row]:
            continue
        time = g[row]
        score += time * xr.sum(axis=0)
        mean = (s1 - 0. * (xr.T @ wr)) / (s0 - 0. * wr.sum())
        variance = (s2 - 0. * (xr.T @ (xr * wr[:, None]))) / (s0 - 0. * wr.sum()) - np.outer(mean, mean)
        score -= time * mean
        information[:p, :p] += variance
        information[:p, p:] += time * variance
        information[p:, :p] += time * variance
        information[p:, p:] += time * time * variance
    return score, information


@lru_cache(maxsize=1)
def _library():
    path = Path(__file__).resolve().parents[2] / 'local/native-kernels' / _NAME
    if not path.is_file():
        return None
    library = _open(path)
    if not _agrees_with_reference(library):
        _LOG.warning('native kernels differ from this NumPy; using the Python path')
        return None
    return library


def _has_negative_zero(values):
    return bool(np.any((values == 0.0) & np.signbit(values)))


def bootstrap_statistics(values, seeds, statistic):
    """One statistic per seed, or None for the Python path."""
    library = _library()
    if library is None or (statistic == 'median' and _has_negative_zero(values)):
        return None
    return _library_bootstrap(library, np.ascontiguousarray(values, dtype=float), seeds, statistic)


def center_two_way(values, units, periods, n_units, n_periods, *, tolerance, limit):
    """A fresh projected matrix and convergence flag, or None to use the caller's reference."""
    if (type(values) is not np.ndarray or values.ndim not in (1, 2) or not values.size
            or values.dtype != np.float64 or not values.flags.c_contiguous
            or any(type(a) is not np.ndarray or a.shape != (len(values),) or a.dtype != np.int64
                   or not a.flags.c_contiguous or not a.flags.aligned for a in (units, periods))
            or not 0 < min(n_units, n_periods) <= max(n_units, n_periods) <= len(values)
            or limit <= 0 or np.geterr()['under'] != 'ignore' or (library := _library()) is None):
        return None
    return _library_center_two_way(library, values, units, periods, n_units, n_periods, tolerance, limit)


def grouped_sums(values, codes, groups, *, weights=None):
    """Sum float64 rows by dense group code in source order, optionally scaling each row first."""
    if (type(values) is np.ndarray and values.dtype == np.float64 and values.ndim == 2
            and values.flags.forc and values.flags.aligned and values.size and groups > 0
            and codes.shape == (len(values),) and codes.dtype == np.int64
            and codes.flags.c_contiguous and codes.flags.aligned
            and (weights is None or (weights.shape == (len(values),) and weights.dtype == np.float64
                 and weights.flags.c_contiguous and weights.flags.aligned and np.geterr()['under'] == 'ignore'))
            and (library := _library()) is not None):
        out = _library_grouped_sums(library, values, codes, groups, weights)
        if np.isfinite(out).all():
            return out
    out = np.zeros((groups, values.shape[1]))
    np.add.at(out, codes, values if weights is None else values * weights[:, None])
    return out


def jackknife_statistics(values, statistic):
    """All leave-one-out estimates for a finite sample, or None for the NumPy path."""
    library = _library()
    if (library is None or statistic not in ('mean', 'median') or values.ndim != 1 or len(values) < 3
            or np.geterr()['under'] != 'ignore' or (statistic == 'median' and _has_negative_zero(values))):
        return None
    values = np.require(values, dtype=float, requirements=['C', 'A'])
    if not np.isfinite(values).all():
        return None
    out = _library_jackknife(library, values, statistic)
    return out if np.isfinite(out).all() else None


def exact_permutation_statistics(pooled, left, count, statistic):
    """Ordered two-sample differences for a previously bounded exact plan."""
    library = _library()
    if (library is None or pooled.ndim != 1 or not 0 < left < len(pooled)
            or np.geterr()['under'] != 'ignore' or not np.isfinite(pooled).all()
            or (statistic == 'difference_in_medians' and _has_negative_zero(pooled))):
        return None
    values = np.require(pooled, dtype=float, requirements=['C', 'A'])
    out = _library_exact_permutation(library, values, left, count, statistic)
    return out if np.isfinite(out).all() else None


def permutation_statistics(pooled, left, seeds, statistic):
    """One two-sample statistic per seed, or None for the Python path."""
    library = _library()
    if library is None or (statistic == 'difference_in_medians' and _has_negative_zero(pooled)):
        return None
    return _library_permutation(library, np.ascontiguousarray(pooled, dtype=float), left, seeds, statistic)


def lloyd_step(values, centers):
    """Labels and updated centers of one k-means iteration, or None for the Python path."""
    library = _library()
    return None if library is None else _library_lloyd(library, values, centers)


def ph_sweep(x, weights, g, rows, event):
    """Score and information of the Cox time-interaction test with distinct failure times."""
    library = _library()
    if library is None:
        return None
    return _library_ph_sweep(library, np.ascontiguousarray(x, dtype=float), weights, g, rows, event)


def python_sum(values):
    """``sum(map(float, values))`` of a nonempty 1-D float64 array, or None for the Python path."""
    library = _library()
    if (library is None or type(values) is not np.ndarray or values.dtype != np.float64
            or values.ndim != 1 or values.size == 0):
        return None
    return _library_python_sum(library, np.ascontiguousarray(values))


def omission_variances(values):
    """Sample variances of row sums with each column removed in turn, or None for NumPy."""
    if (type(values) is not np.ndarray or values.dtype != np.float64 or values.ndim != 2
            or not values.flags.f_contiguous or not values.flags.aligned or values.shape[0] < 2
            or values.shape[1] < 3 or np.geterr()['under'] != 'ignore'):
        return None
    library = _library()
    if library is None:
        return None
    variances = _library_omission_variances(library, values)
    return variances if np.isfinite(variances).all() else None


def weighted_pair_sum(values, weights, *, squared_difference):
    """Sum weighted ordered pairs in contiguous NumPy reduction order."""
    if (values.ndim != 1 or not values.size or weights.shape != (values.size, values.size)
            or any(type(a) is not np.ndarray or a.dtype != np.float64
                   or not a.flags.c_contiguous or not a.flags.aligned for a in (values, weights))
            or np.geterr()['under'] != 'ignore'):
        return None
    library = _library()
    if library is None:
        return None
    total = _library_weighted_pairs(library, values, weights, squared_difference)
    return total if np.isfinite(total) else None


def silhouette_scores(distances, codes, groups):
    """Compute ordered scores for nonempty cluster codes in a square distance matrix."""
    from .data_v2 import group_slices

    if distances.shape != (len(codes), len(codes)) or not 2 <= groups <= len(codes):
        raise ValueError("invalid silhouette dimensions")
    library = _library()
    if library is None or len(codes) > np.getbufsize():
        return None
    positions, offsets = group_slices(codes, groups)
    if np.any(offsets[1:] == offsets[:-1]):
        raise ValueError("empty silhouette cluster")
    return _library_silhouette(library, np.require(distances, dtype=float, requirements=["C", "A"]),
                               positions.astype(np.uint64, copy=False), offsets.astype(np.uint64, copy=False))


def standardized_norm_bounds(values, scales, anchor, positions):
    """Lower bounds for standardized Euclidean norms, in requested position order."""
    if (type(values) is not np.ndarray or values.ndim != 2 or not values.shape[1]
            or values.dtype != np.float64 or not values.flags.forc or not values.flags.aligned
            or scales.shape != (values.shape[1],) or scales.dtype != np.float64
            or positions.ndim != 1 or positions.dtype != np.int64
            or any(type(a) is not np.ndarray or not a.flags.c_contiguous or not a.flags.aligned
                   for a in (scales, positions)) or np.geterr()['under'] != 'ignore'):
        return None
    library = _library()
    return None if library is None else _library_norm_bounds(library, values, scales, anchor, positions)


def min_distances(values, centers):
    """Squared distance from each row to its nearest center, or None for the Python path."""
    library = _library()
    return None if library is None else _library_min(library, values, centers)

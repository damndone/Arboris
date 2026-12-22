"""Verified Rust PC-stable kernel over discrete codes (native/causal_graph); this module only loads and calls it.

The kernel decides each conditional independence as G-square at or below the chi-square critical value of its
degrees of freedom, which is p >= alpha. Critical values come from SciPy here, one per degrees of freedom a test
can reach with at least ten rows per degree of freedom; a test below that is independence (pcalg's n < 10 df rule)
and needs none.
"""

from __future__ import annotations

import ctypes
import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import numpy as np
from scipy import stats

from workbench.native_build import artifact_names, default_output, verify_build

_SIZE = ctypes.c_size_t
_BYTES = ctypes.POINTER(ctypes.c_uint8)
_SIGNED = ctypes.POINTER(ctypes.c_int8)
_LEVELS = ctypes.POINTER(ctypes.c_uint32)
_COUNTS = ctypes.POINTER(ctypes.c_uint64)
_DOUBLE = ctypes.POINTER(ctypes.c_double)
_INDICES = ctypes.POINTER(ctypes.c_size_t)
_ROWS = ctypes.POINTER(ctypes.c_uint32)
_STATUS = ctypes.POINTER(ctypes.c_int32)
MAX_THREADS = 8
RESAMPLE_BUFFER_BYTES = 256 * 2**20
MAX_NEIGHBOUR_LIMIT = 30
STATUS = {1: "invalid kernel input", 2: "a reachable degrees of freedom has no critical value",
          3: "a node of an unshielded triple has too many neighbours to check every separating set"}


class NeighbourhoodTooLarge(ValueError):
    """An unshielded triple whose end has more neighbours than the conservative check may enumerate."""

    def __init__(self, node: int, degree: int):
        super().__init__(STATUS[3])
        self.node, self.degree = node, degree


@dataclass(frozen=True)
class PcGraph:
    """pdag[i, j] = 1 and pdag[j, i] = 0 is i -> j; both 1 is i - j; both 2 is a conflict; sepsets[i, j] marks the
    set that removed i - j when i was tested against j."""

    pdag: np.ndarray
    sepsets: np.ndarray
    tests: int
    tests_below_min_rows: int
    ambiguous_triples: int
    max_order: int


@lru_cache(maxsize=1)
def _library():
    module = Path(__file__).resolve().parents[2] / "native/causal_graph"
    directory = default_output(module)
    verify_build(module, directory)
    lib = ctypes.CDLL(str(directory / artifact_names(module)[0]))
    lib.arboris_causal_graph_abi.argtypes = []
    lib.arboris_causal_graph_abi.restype = ctypes.c_int32
    if lib.arboris_causal_graph_abi() != 2:
        raise RuntimeError("Rust causal graph ABI mismatch")
    lib.arboris_pc_stable.argtypes = [_BYTES, _SIZE, _SIZE, _LEVELS, _COUNTS, _DOUBLE, _SIZE, _SIZE, _SIZE,
                                      _SIGNED, _BYTES, _COUNTS]
    lib.arboris_pc_stable.restype = ctypes.c_int32
    lib.arboris_pc_stable_resamples.argtypes = [_BYTES, _SIZE, _SIZE, _LEVELS, _COUNTS, _DOUBLE, _SIZE, _SIZE, _SIZE,
                                                _ROWS, _SIZE, _SIZE, _SIGNED, _STATUS]
    lib.arboris_pc_stable_resamples.restype = ctypes.c_int32
    lib.arboris_g_square.argtypes = [_BYTES, _SIZE, _SIZE, _LEVELS, _SIZE, _SIZE, _INDICES, _SIZE, _DOUBLE]
    lib.arboris_g_square.restype = ctypes.c_int32
    return lib


def _products(levels: list[int], size_limit: int, bound: int) -> set[int]:
    """Every product of at most size_limit of the levels (a multiset) that stays at or below bound."""
    distinct = sorted(set(levels))
    available = {level: levels.count(level) for level in distinct}
    found = set()

    def extend(position: int, product: int, used: int) -> None:
        found.add(product)
        if position == len(distinct) or used == size_limit:
            return
        level = distinct[position]
        extend(position + 1, product, used)
        value = product
        for count in range(1, min(available[level], size_limit - used) + 1):
            value *= level
            if value > bound:
                break
            extend(position + 1, value, used + count)

    extend(0, 1, 0)
    return found


def critical_values(levels: list[int], rows: int, alpha: float) -> tuple[np.ndarray, np.ndarray]:
    """Degrees of freedom a test with at least ten rows per degree of freedom can reach, and their critical values."""
    bound = rows // 10
    pairs = {(left - 1) * (right - 1) for index, left in enumerate(levels) for right in levels[index + 1:]}
    reachable = sorted({pair * product for pair in pairs if pair <= bound
                        for product in _products(levels, len(levels) - 2, bound // pair)})
    degrees = np.asarray(reachable, dtype=np.uint64)
    return degrees, np.ascontiguousarray(stats.chi2.isf(alpha, degrees.astype(np.float64)), dtype=np.float64)


def _codes(codes: np.ndarray, levels: list[int]) -> tuple[np.ndarray, np.ndarray]:
    matrix = np.asarray(codes)
    if matrix.ndim != 2 or matrix.dtype != np.uint8 or matrix.shape[1] != len(levels) or matrix.shape[0] == 0:
        raise ValueError("codes must be a nonempty uint8 matrix with one level per column")
    return np.asfortranarray(matrix), np.ascontiguousarray(levels, dtype=np.uint32)


def pc_stable(codes: np.ndarray, levels: list[int], *, alpha: float, order_limit: int | None = None,
              neighbour_limit: int = 16) -> PcGraph:
    """pcalg pc(skel.method = "stable", conservative = TRUE, solve.confl = TRUE) with disCItest."""
    if not 0 < alpha < 1 or not 0 <= neighbour_limit <= MAX_NEIGHBOUR_LIMIT:
        raise ValueError("alpha must lie in (0, 1) and the neighbour limit in [0, 30]")
    matrix, level_array = _codes(codes, levels)
    rows, cols = matrix.shape
    degrees, critical = critical_values(list(levels), rows, alpha)
    pdag = np.zeros((cols, cols), dtype=np.int8)
    sepsets = np.zeros((cols, cols, cols), dtype=np.uint8)
    counts = np.zeros(6, dtype=np.uint64)
    status = _library().arboris_pc_stable(
        matrix.ctypes.data_as(_BYTES), rows, cols, level_array.ctypes.data_as(_LEVELS),
        degrees.ctypes.data_as(_COUNTS), critical.ctypes.data_as(_DOUBLE), degrees.size,
        cols if order_limit is None else order_limit, neighbour_limit,
        pdag.ctypes.data_as(_SIGNED), sepsets.ctypes.data_as(_BYTES), counts.ctypes.data_as(_COUNTS))
    if status == 3:
        raise NeighbourhoodTooLarge(int(counts[4]), int(counts[5]))
    if status:
        raise ValueError(STATUS.get(status, f"causal graph kernel status {status}"))
    return PcGraph(pdag, sepsets.astype(bool), int(counts[0]), int(counts[1]), int(counts[2]), int(counts[3]))


def pc_stable_resamples(codes: np.ndarray, levels: list[int], indices: np.ndarray, *, alpha: float,
                        order_limit: int | None = None, neighbour_limit: int = 16) -> tuple[np.ndarray, np.ndarray]:
    """pc_stable on each resample (row i of resample r is codes[indices[r, i]]), on up to eight threads, each
    holding one resampled copy of the codes; the copies together stay within RESAMPLE_BUFFER_BYTES.

    Returns the partially directed graphs and each resample's status (0, or 3 for a neighbourhood too large);
    a resample's graph depends only on its own indices.
    """
    if not 0 < alpha < 1 or not 0 <= neighbour_limit <= MAX_NEIGHBOUR_LIMIT:
        raise ValueError("alpha must lie in (0, 1) and the neighbour limit in [0, 30]")
    matrix, level_array = _codes(codes, levels)
    rows, cols = matrix.shape
    picked = np.ascontiguousarray(indices, dtype=np.uint32)
    if picked.ndim != 2 or picked.shape[1] != rows or picked.shape[0] == 0:
        raise ValueError("indices must hold one row number per row for each resample")
    degrees, critical = critical_values(list(levels), rows, alpha)
    pdags = np.zeros((picked.shape[0], cols, cols), dtype=np.int8)
    status = np.zeros(picked.shape[0], dtype=np.int32)
    code = _library().arboris_pc_stable_resamples(
        matrix.ctypes.data_as(_BYTES), rows, cols, level_array.ctypes.data_as(_LEVELS),
        degrees.ctypes.data_as(_COUNTS), critical.ctypes.data_as(_DOUBLE), degrees.size,
        cols if order_limit is None else order_limit, neighbour_limit, picked.ctypes.data_as(_ROWS),
        picked.shape[0], min(MAX_THREADS, os.cpu_count() or 1, picked.shape[0],
                             max(1, RESAMPLE_BUFFER_BYTES // matrix.size)),
        pdags.ctypes.data_as(_SIGNED), status.ctypes.data_as(_STATUS))
    if code:
        raise ValueError(STATUS.get(code, f"causal graph kernel status {code}"))
    if np.any((status != 0) & (status != 3)):
        failed = int(status[(status != 0) & (status != 3)][0])
        raise ValueError(STATUS.get(failed, f"causal graph kernel status {failed}"))
    return pdags, status


def g_square(codes: np.ndarray, levels: list[int], x: int, y: int, given: list[int]) -> float:
    """The G-square statistic of x and y given the listed columns."""
    matrix, level_array = _codes(codes, levels)
    indices = np.ascontiguousarray(given, dtype=np.uintp)
    out = np.empty(1)
    status = _library().arboris_g_square(
        matrix.ctypes.data_as(_BYTES), matrix.shape[0], matrix.shape[1], level_array.ctypes.data_as(_LEVELS),
        x, y, indices.ctypes.data_as(_INDICES), indices.size, out.ctypes.data_as(_DOUBLE))
    if status:
        raise ValueError(STATUS.get(status, f"causal graph kernel status {status}"))
    return float(out[0])

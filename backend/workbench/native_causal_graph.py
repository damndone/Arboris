"""Verified Rust causal graph kernels (native/causal_graph); this module only loads and calls it.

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
RESAMPLE_BATCH = 16
RESAMPLE_BUFFER_BYTES = 256 * 2**20
MAX_NEIGHBOUR_LIMIT = 30
ORDER_DETERMINED, ORDER_DEGENERATE, ORDER_UNDETERMINED = 0, 1, 4
STATUS = {1: "invalid kernel input", 2: "a reachable degrees of freedom has no critical value",
          3: "a node of an unshielded triple has too many neighbours to check every separating set",
          4: "DirectLiNGAM has no unique causal order at floating-point resolution"}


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
    record = verify_build(module, directory)
    lib = ctypes.CDLL(str(directory / artifact_names(module)[0]))
    lib.arboris_causal_graph_abi.argtypes = []
    lib.arboris_causal_graph_abi.restype = ctypes.c_int32
    if lib.arboris_causal_graph_abi() != record["abi_version"]:
        raise RuntimeError("Rust causal graph ABI mismatch")
    lib.arboris_standardized_residuals_v1.argtypes = [_DOUBLE, _SIZE, _SIZE, _SIZE, _DOUBLE, _DOUBLE]
    lib.arboris_standardized_residuals_v1.restype = ctypes.c_int32
    lib.arboris_direct_lingam_order.argtypes = [_DOUBLE, _SIZE, _SIZE, _INDICES]
    lib.arboris_direct_lingam_order.restype = ctypes.c_int32
    lib.arboris_direct_lingam_order_resamples.argtypes = [_DOUBLE, _SIZE, _SIZE, _ROWS, _SIZE, _SIZE, _SIZE,
                                                          _INDICES, _STATUS]
    lib.arboris_direct_lingam_order_resamples.restype = ctypes.c_int32
    lib.arboris_graph_votes.argtypes = [_SIGNED, _SIZE, _SIZE, _INDICES, _SIZE, _COUNTS]
    lib.arboris_graph_votes.restype = ctypes.c_int32
    lib.arboris_reachable.argtypes = [_BYTES, _SIZE]
    lib.arboris_reachable.restype = ctypes.c_int32
    lib.arboris_pc_degrees.argtypes = [_LEVELS, _SIZE, _SIZE, _COUNTS, _SIZE]
    lib.arboris_pc_degrees.restype = ctypes.c_ssize_t
    lib.arboris_pc_stable.argtypes = [_BYTES, _SIZE, _SIZE, _LEVELS, _COUNTS, _DOUBLE, _SIZE, _SIZE, _SIZE,
                                      _SIGNED, _BYTES, _COUNTS]
    lib.arboris_pc_stable.restype = ctypes.c_int32
    lib.arboris_pc_stable_resamples.argtypes = [_BYTES, _SIZE, _SIZE, _LEVELS, _COUNTS, _DOUBLE, _SIZE, _SIZE, _SIZE,
                                                _ROWS, _SIZE, _SIZE, _SIGNED, _STATUS]
    lib.arboris_pc_stable_resamples.restype = ctypes.c_int32
    lib.arboris_g_square.argtypes = [_BYTES, _SIZE, _SIZE, _LEVELS, _SIZE, _SIZE, _INDICES, _SIZE, _DOUBLE]
    lib.arboris_g_square.restype = ctypes.c_int32
    return lib


def reachable(edges: np.ndarray) -> np.ndarray:
    """Return nonempty path connectivity, preserving the input graph's axis convention."""
    if edges.dtype != np.bool_ or edges.ndim != 2 or edges.shape[0] != edges.shape[1]:
        raise ValueError("expected a square boolean adjacency matrix")
    result = edges.copy(order="C")
    if _library().arboris_reachable(result.ctypes.data_as(_BYTES), len(result)):
        raise ValueError("the graph must contain between 1 and 128 vertices")
    return result


def legacy_residual_entropies(standard: np.ndarray, rho: np.ndarray, entropy) -> np.ndarray:
    """The v1 entropy reducer consumes each projection before the same buffer is filled again."""
    matrix = np.require(standard, requirements=["F", "A", "E"])
    if matrix.dtype != np.float64 or matrix.ndim != 2 or not 2 <= matrix.shape[1] <= 20 or not matrix.shape[0]:
        raise ValueError("expected a nonempty float64 matrix with 2 to 20 columns")
    rows, width = matrix.shape
    coefficients = np.require(rho, requirements=["C", "A", "E"])
    if coefficients.dtype != np.float64 or coefficients.shape != (width, width):
        raise ValueError("expected one float64 correlation per pair of columns")
    work = np.empty((rows, width - 1), order="F")
    projection = work.view()
    projection.flags.writeable = False
    result = np.zeros((width, width))
    project = _library().arboris_standardized_residuals_v1
    source, output = matrix.ctypes.data_as(_DOUBLE), work.ctypes.data_as(_DOUBLE)
    for index in range(width):
        if project(source, rows, width, index, coefficients[index].ctypes.data_as(_DOUBLE), output):
            raise ValueError("invalid v1 residual projection")
        values = entropy(projection)
        result[index, :index], result[index, index + 1:] = values[:index], values[index:]
    return result


def _lingam_columns(data: np.ndarray) -> np.ndarray:
    data = np.asarray(data)
    if data.ndim != 2 or data.dtype.kind not in "fiu" or data.shape[0] < 30 or not 2 <= data.shape[1] <= 20:
        raise ValueError("expected at least 30 rows and 2 to 20 real columns")
    return np.array(data, dtype=np.float64, order="F", copy=True)


def direct_lingam_order(data: np.ndarray) -> list[int]:
    """Validation candidate only. Projection overwrites its private column-major copy."""
    work = _lingam_columns(data)
    rows, cols = work.shape
    order = np.empty(cols, dtype=np.uintp)
    status = _library().arboris_direct_lingam_order(
        work.ctypes.data_as(_DOUBLE), rows, cols, order.ctypes.data_as(_INDICES))
    if status:
        raise ValueError(STATUS[4] if status == 4 else "DirectLiNGAM requires finite, varying, linearly independent columns")
    return order.tolist()


def direct_lingam_order_resamples(data: np.ndarray, indices: np.ndarray, *,
                                  threads: int | None = None) -> tuple[np.ndarray, np.ndarray]:
    """One DirectLiNGAM order per resample (row i of draw r is data[indices[r, i]]) and each draw's status.

    A status is ORDER_DETERMINED, ORDER_UNDETERMINED when floating-point resolution separates no order, or
    ORDER_DEGENERATE when a column is constant or collinear in the draw. Only determined draws have an order;
    the caller keeps undetermined draws in its denominator and counts them for no direction.
    """
    matrix = _lingam_columns(data)
    rows, width = matrix.shape
    picked = np.asarray(indices)
    if (picked.ndim != 2 or picked.dtype.kind not in "iu" or not len(picked) or picked.shape[1] < 30
            or picked.min() < 0 or picked.max() >= rows):
        raise ValueError("indices must hold at least 30 row numbers for each resample")
    picked = np.ascontiguousarray(picked, dtype=np.uint32)
    draws, size = picked.shape
    if threads is None:
        threads = min(MAX_THREADS, os.cpu_count() or 1, max(1, RESAMPLE_BUFFER_BYTES // (8 * size * width)))
    orders = np.empty((draws, width), dtype=np.uintp)
    statuses = np.empty(draws, dtype=np.int32)
    if _library().arboris_direct_lingam_order_resamples(
            matrix.ctypes.data_as(_DOUBLE), rows, width, picked.ctypes.data_as(_ROWS), draws, size, threads,
            orders.ctypes.data_as(_INDICES), statuses.ctypes.data_as(_STATUS)):
        raise ValueError("invalid DirectLiNGAM resample input")
    return orders, statuses


def graph_votes(graphs: np.ndarray, pairs) -> np.ndarray:
    """Tally five edge states and four reachability states per pair, with each row pointing to its targets."""
    graphs = np.asarray(graphs)
    if (graphs.dtype != np.int8 or graphs.ndim != 3 or graphs.shape[1] != graphs.shape[2]
            or not 2 <= graphs.shape[1] <= 128 or not 1 <= len(graphs) <= 1000):
        raise ValueError("expected a nonempty batch of square int8 graphs")
    width = graphs.shape[1]
    indices = np.asarray(pairs)
    if (indices.ndim != 2 or indices.shape[1] != 2 or indices.dtype.kind not in "iu"
            or not 1 <= len(indices) <= width * (width - 1) or indices.min() < 0 or indices.max() >= width):
        raise ValueError("expected pairs of graph vertex indices")
    indices = np.require(indices, dtype=np.uintp, requirements=["C", "A"])
    graphs = np.ascontiguousarray(graphs)
    votes = np.empty((len(indices), 9), dtype=np.uint64)
    if _library().arboris_graph_votes(graphs.ctypes.data_as(_SIGNED), len(graphs), width,
                                      indices.ctypes.data_as(_INDICES), len(indices), votes.ctypes.data_as(_COUNTS)):
        raise ValueError("invalid graph adjacency or vertex pair")
    return votes


def graph_support(observed: np.ndarray, pairs, batches) -> tuple[np.ndarray, np.ndarray, int]:
    """Apply identical orientation rules to the original graph and every accepted resample."""
    indices = np.asarray(pairs)
    estimate = graph_votes(observed[None], indices)
    votes = np.zeros_like(estimate)
    completed = 0
    for graphs in batches:
        if len(graphs):
            votes += graph_votes(graphs, indices)
            completed += len(graphs)
    return estimate, votes, completed


def _level_array(levels) -> np.ndarray:
    counts = np.asarray(levels)
    if (counts.ndim != 1 or counts.size < 2 or counts.dtype.kind not in "iu"
            or counts.min() < 2 or counts.max() > 256):
        raise ValueError("expected 2 to 256 levels per discrete column")
    return np.require(counts, dtype=np.uint32, requirements=["C", "A"])


def critical_values(levels, rows: int, alpha: float) -> tuple[np.ndarray, np.ndarray]:
    """Calibrate only attainable degrees of freedom with at least ten rows per degree."""
    if not 0 < rows <= np.iinfo(np.uintp).max or not 0 < alpha < 1:
        raise ValueError("invalid row count or significance level for PC-stable")
    counts = _level_array(levels)
    degrees = np.empty(min(rows // 10, 256), dtype=np.uint64)
    while True:
        size = _library().arboris_pc_degrees(counts.ctypes.data_as(_LEVELS), counts.size, rows,
                                             degrees.ctypes.data_as(_COUNTS), degrees.size)
        if size < 0:
            raise ValueError("invalid PC-stable calibration")
        if size <= degrees.size:
            break
        degrees = np.empty(size, dtype=np.uint64)
    degrees = degrees[:size]
    return degrees, np.ascontiguousarray(stats.chi2.isf(alpha, degrees.astype(np.float64)), dtype=np.float64)


_pc_calibration = lru_cache(maxsize=8)(critical_values)


def _codes(codes: np.ndarray, levels: list[int]) -> tuple[np.ndarray, np.ndarray]:
    matrix = np.asarray(codes)
    if matrix.ndim != 2 or matrix.dtype != np.uint8 or matrix.shape[1] != len(levels) or matrix.shape[0] == 0:
        raise ValueError("codes must be a nonempty uint8 matrix with one level per column")
    return np.asfortranarray(matrix), _level_array(levels)


def pc_stable(codes: np.ndarray, levels: list[int], *, alpha: float, order_limit: int | None = None,
              neighbour_limit: int = 16) -> PcGraph:
    """pcalg pc(skel.method = "stable", conservative = TRUE, solve.confl = TRUE) with disCItest."""
    if not 0 < alpha < 1 or not 0 <= neighbour_limit <= MAX_NEIGHBOUR_LIMIT:
        raise ValueError("alpha must lie in (0, 1) and the neighbour limit in [0, 30]")
    matrix, level_array = _codes(codes, levels)
    rows, cols = matrix.shape
    degrees, critical = _pc_calibration(tuple(level_array), rows, alpha)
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
    degrees, critical = _pc_calibration(tuple(level_array), rows, alpha)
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

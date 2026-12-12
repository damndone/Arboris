"""Ordered shortest-path summaries for a validated, unweighted adjacency matrix."""
import logging

import numpy as np

from . import bitmaps


def network_paths(matrix: np.ndarray, *, unreachable_limit: int):
    """Return counts, distance sums, ordered-pair scores, missing indices and undirected component count."""
    n = len(matrix)
    if (matrix.shape != (n, n) or matrix.dtype != np.float64 or not matrix.flags.forc
            or not matrix.flags.aligned or not 0 < n <= 65535 or np.geterr()["under"] != "ignore"):
        return None
    lib = bitmaps.library()
    if lib is None:
        return None
    limit = min(n, unreachable_limit)
    summary = np.zeros((n, 2 + limit), dtype=np.int64)
    scores = np.zeros(n, dtype=np.float64)
    components = lib.arboris_data_network_paths(
        matrix.ctypes.data, n, matrix.flags.f_contiguous, limit, summary.ctypes.data, scores.ctypes.data,
    )
    if components == 0:
        logging.getLogger(__name__).warning("Network path counts overflowed float64; applying NumPy reference semantics")
        return None
    if not 1 <= components <= n:
        raise RuntimeError("invalid network path buffers")
    return summary[:, 0], summary[:, 1].astype(float), scores, summary[:, 2:], components


def weight_graph(matrix: np.ndarray, *, symmetry_atol: float | None):
    """Directed edge and weak component counts, or None for full weight validation."""
    if (matrix.ndim != 2 or matrix.shape[0] != matrix.shape[1] or not matrix.size
            or matrix.dtype != np.float64 or not matrix.flags.forc or not matrix.flags.aligned):
        return None
    lib = bitmaps.library()
    if lib is None:
        return None
    summary = np.empty(2, dtype=np.uintp)
    tolerance = np.inf if symmetry_atol is None else symmetry_atol
    status = lib.arboris_data_weight_graph(matrix.ctypes.data, len(matrix), tolerance, summary.ctypes.data)
    if status == 1:
        return None
    if status != 0:
        raise RuntimeError("invalid weighted graph buffers")
    return int(summary[0]), int(summary[1])

"""Registered sample bitmap ABI, with the NumPy reference for unbuilt installations."""
import ctypes
from functools import lru_cache
from pathlib import Path

import numpy as np

from ..native_build import NativeBuildError, verify_build


@lru_cache(maxsize=1)
def library():
    root = Path(__file__).resolve().parents[3]
    out = root / "local/native-data-core"
    if not out.exists():
        return None
    record = verify_build(root / "native/data_core", out)
    lib = ctypes.CDLL(record["binary"])
    lib.arboris_data_abi_version.argtypes = []
    lib.arboris_data_abi_version.restype = ctypes.c_uint32
    if lib.arboris_data_abi_version() != 1:
        raise NativeBuildError("unexpected registered data ABI")
    ptr, size = ctypes.c_void_p, ctypes.c_size_t
    lib.arboris_data_csv_numbers.argtypes = [ptr, size, size, size, ptr, ptr, ptr, size]
    lib.arboris_data_csv_numbers.restype = ctypes.c_int32
    lib.arboris_data_network_paths.argtypes = [ptr, size, ctypes.c_uint8, size, ptr, ptr]
    lib.arboris_data_network_paths.restype = ctypes.c_int32
    lib.arboris_data_weight_graph.argtypes = [ptr, size, ctypes.c_double, ptr]
    lib.arboris_data_weight_graph.restype = ctypes.c_int32
    lib.arboris_data_pack.argtypes = [ptr, size, ptr, size]
    lib.arboris_data_pack.restype = ctypes.c_int32
    lib.arboris_data_positions.argtypes = [ptr, size, size, ptr, size]
    lib.arboris_data_positions.restype = ctypes.c_int64
    lib.arboris_data_retains_flagged.argtypes = [ptr, size, ptr, size, ptr, size, size]
    lib.arboris_data_retains_flagged.restype = ctypes.c_int32
    lib.arboris_data_distinct3.argtypes = [ptr, size, ctypes.c_uint8]
    lib.arboris_data_distinct3.restype = ctypes.c_int32
    for predicate in (lib.arboris_data_all_zero_one, lib.arboris_data_all_finite, lib.arboris_data_all_counts):
        predicate.argtypes = [ptr, size]
        predicate.restype = ctypes.c_int32
    lib.arboris_data_distinct_limit.argtypes = [ptr, size, ctypes.c_uint8, size]
    lib.arboris_data_distinct_limit.restype = ctypes.c_int32
    lib.arboris_data_column_counts.argtypes = [ptr, size, ctypes.c_uint8, ctypes.c_uint8, ptr]
    lib.arboris_data_column_counts.restype = ctypes.c_int32
    lib.arboris_data_threshold.argtypes = [ptr, size, ctypes.c_double, ctypes.c_uint8, ptr, ptr, ptr]
    lib.arboris_data_threshold.restype = ctypes.c_int32
    lib.arboris_data_missing_count.argtypes = [ptr, size]
    lib.arboris_data_missing_count.restype = ctypes.c_int64
    lib.arboris_data_first_inexact.argtypes = [ptr, ptr, size, ctypes.c_uint8]
    lib.arboris_data_first_inexact.restype = ctypes.c_int64
    lib.arboris_data_interval_codes.argtypes = [ptr, size, ptr, size, ctypes.c_uint8, ctypes.c_uint8, ptr]
    lib.arboris_data_interval_codes.restype = ctypes.c_int64
    lib.arboris_data_mask_summary.argtypes = [ptr, size, ptr, size]
    lib.arboris_data_mask_summary.restype = ctypes.c_int64
    lib.arboris_data_membership.argtypes = [ptr, size, ptr, size, ctypes.c_uint8, ctypes.c_uint8, ptr, ptr]
    lib.arboris_data_membership.restype = ctypes.c_int32
    lib.arboris_data_group_positions.argtypes = [ptr, size, ptr, size, ctypes.c_uint8, ptr, ptr]
    lib.arboris_data_group_positions.restype = ctypes.c_int32
    lib.arboris_data_ordered_page.argtypes = [ptr, size, ctypes.c_uint8, ctypes.c_uint8, size, size, ptr]
    lib.arboris_data_ordered_page.restype = ctypes.c_int32
    lib.arboris_data_sorted_run_bins.argtypes = [ptr, size, ctypes.c_uint8, ptr, size]
    lib.arboris_data_sorted_run_bins.restype = ctypes.c_int64
    lib.arboris_data_duplicate_count.argtypes = [ptr, ptr, size, size, ctypes.c_uint8]
    lib.arboris_data_duplicate_count.restype = ctypes.c_int64
    lib.arboris_data_numeric_traits.argtypes = [ptr, size, ctypes.c_uint8, ptr]
    lib.arboris_data_numeric_traits.restype = ctypes.c_int32
    lib.arboris_data_group_sizes.argtypes = [ptr, size, ctypes.c_uint8, ptr, size, ptr]
    lib.arboris_data_group_sizes.restype = ctypes.c_int32
    lib.arboris_data_finite_series.argtypes = [ptr, size, ptr]
    lib.arboris_data_finite_series.restype = ctypes.c_int32
    lib.arboris_data_group_variation.argtypes = [ptr, size, ptr, size, size, ptr]
    lib.arboris_data_group_variation.restype = ctypes.c_int32
    lib.arboris_data_binary_paths.argtypes = [ptr, ptr, ptr, size, ctypes.c_uint8, ptr, size]
    lib.arboris_data_binary_paths.restype = ctypes.c_int32
    lib.arboris_data_finite_labels.argtypes = [ptr, size, ctypes.c_double, ptr]
    lib.arboris_data_finite_labels.restype = ctypes.c_int32
    lib.arboris_data_weighted_frequencies.argtypes = [ptr, ptr, size, ctypes.c_uint8, ptr, size]
    lib.arboris_data_weighted_frequencies.restype = ctypes.c_int32
    lib.arboris_data_complete_count.argtypes = [ptr, size, size]
    lib.arboris_data_complete_count.restype = ctypes.c_int64
    lib.arboris_data_mark_missing.argtypes = [ptr, size, ctypes.c_ssize_t, ptr, size, ctypes.c_uint8]
    lib.arboris_data_mark_missing.restype = ctypes.c_int64
    lib.arboris_data_complete_rows.argtypes = [ptr, size, size, ptr]
    lib.arboris_data_complete_rows.restype = ctypes.c_int64
    lib.arboris_data_score_ranks.argtypes = [ptr, ptr, size, ptr, size, ptr]
    lib.arboris_data_score_ranks.restype = ctypes.c_int64
    lib.arboris_data_regular_grid.argtypes = [ptr, size, ctypes.c_uint8, ctypes.c_double, ctypes.c_double]
    lib.arboris_data_regular_grid.restype = ctypes.c_int32
    lib.arboris_data_gather_numeric.argtypes = [
        ptr, size, ctypes.c_ssize_t, ctypes.c_uint8, ptr, size, ptr, ctypes.c_ssize_t, ctypes.c_uint8, ctypes.c_uint64,
    ]
    lib.arboris_data_gather_numeric.restype = ctypes.c_int32
    lib.arboris_data_complete_strided.argtypes = [ptr, ptr, size, size, ptr]
    lib.arboris_data_complete_strided.restype = ctypes.c_int64
    lib.arboris_data_crosstab.argtypes = [ptr, ptr, size, ctypes.c_uint8, ctypes.c_uint8, ptr, size]
    lib.arboris_data_crosstab.restype = ctypes.c_int32
    lib.arboris_data_selected_crosstab.argtypes = [*lib.arboris_data_crosstab.argtypes, ptr]
    lib.arboris_data_selected_crosstab.restype = ctypes.c_int32
    lib.arboris_data_group_codes.argtypes = [ptr, size, size, ptr, ptr]
    lib.arboris_data_group_codes.restype = ctypes.c_int32
    lib.arboris_data_row_order.argtypes = [ptr, ptr, size, size, ptr]
    lib.arboris_data_row_order.restype = ctypes.c_int32
    lib.arboris_data_row_groups.argtypes = [ptr, size, size, ptr, ptr]
    lib.arboris_data_row_groups.restype = ctypes.c_int64
    lib.arboris_data_match_rows.argtypes = [ptr, ptr, ptr, size, size, size, ctypes.c_uint8, ptr, ptr, ptr]
    lib.arboris_data_match_rows.restype = ctypes.c_int32
    lib.arboris_data_group_statistic.argtypes = [ptr, size, ptr, size, ctypes.c_uint8, ptr, ptr]
    lib.arboris_data_group_statistic.restype = ctypes.c_int64
    lib.arboris_data_group_extremes.argtypes = [ptr, size, ptr, size, ctypes.c_uint8, ptr]
    lib.arboris_data_group_extremes.restype = ctypes.c_int32
    lib.arboris_data_narrow_rows.argtypes = [ptr, size, ctypes.c_uint8, ptr, size, ptr, ptr]
    lib.arboris_data_narrow_rows.restype = ctypes.c_int32
    lib.arboris_data_group_modes.argtypes = [ptr, size, ptr, size, ptr]
    lib.arboris_data_group_modes.restype = ctypes.c_int32
    lib.arboris_data_differences.argtypes = [ptr, size, size, ptr, ptr]
    lib.arboris_data_differences.restype = ctypes.c_int64
    lib.arboris_data_sylvester_weights.argtypes = [ptr, ptr, size, size, ptr]
    lib.arboris_data_sylvester_weights.restype = ctypes.c_int32
    return lib


def pack(valid):
    if valid.ndim != 1 or valid.dtype != np.bool_:
        raise ValueError("expected a boolean validity vector")
    lib = library()
    if lib is None:
        return np.packbits(valid, bitorder="little")
    flags = np.ascontiguousarray(valid).view(np.uint8)
    packed = np.empty((flags.size + 7) // 8, dtype=np.uint8)
    if lib.arboris_data_pack(flags.ctypes.data, flags.size, packed.ctypes.data, packed.size) != 0:
        if flags.max(initial=0) > 1:
            return np.packbits(flags, bitorder="little")
        raise ValueError("invalid registered column validity flags")
    return packed


def positions(bitmap, rows):
    if (rows < 0 or bitmap.dtype != np.uint8 or bitmap.ndim != 1
            or bitmap.size != (rows + 7) // 8):
        raise ValueError("invalid registered bitmap dimensions")
    if rows % 8 and int(bitmap[-1]) >> (rows % 8):
        raise ValueError("invalid registered bitmap padding")
    lib = library()
    if lib is None:
        return np.flatnonzero(np.unpackbits(bitmap, bitorder="little", count=rows))
    bits = np.ascontiguousarray(bitmap)
    args = (bits.ctypes.data, bits.size, rows)
    count = lib.arboris_data_positions(*args, None, 0)
    if not 0 <= count <= rows:
        raise ValueError("invalid registered bitmap")
    result = np.empty(count, dtype=np.int64)
    if lib.arboris_data_positions(*args, result.ctypes.data, count) != count:
        raise ValueError("invalid registered position buffer")
    return result


def mask_summary(flags: np.ndarray, limit: int) -> tuple[int, np.ndarray]:
    """Count all true entries and retain only the first requested positions."""
    if flags.ndim != 1 or flags.dtype != np.bool_ or limit < 0:
        raise ValueError("expected a boolean vector and nonnegative position limit")
    prefix = np.empty(min(limit, len(flags)), dtype=np.int64)
    lib = library()
    if lib is not None and flags.flags.c_contiguous:
        count = lib.arboris_data_mask_summary(flags.ctypes.data, len(flags), prefix.ctypes.data, len(prefix))
        if not 0 <= count <= len(flags):
            raise RuntimeError("invalid native mask count")
    else:
        count = int(np.count_nonzero(flags))
        filled = 0
        for start in range(0, len(flags), 4096):
            if filled >= min(count, limit):
                break
            part = np.flatnonzero(flags[start:start + 4096])[:limit - filled]
            prefix[filled:filled + len(part)] = start + part
            filled += len(part)
    return count, prefix[:count]

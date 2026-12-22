"""Comparison of numeric sample rows through the verified data core."""
import numpy as np
import pandas as pd

from . import bitmaps


def retains_flagged(primary, flagged, kept) -> bool:
    """Does the kept sample exceed the unflagged multiplicity of any flagged value?"""
    matrices = primary, flagged, kept
    if any(matrix.ndim != 2 or not matrix.shape[1] or matrix.shape[1] != primary.shape[1]
           for matrix in matrices):
        raise ValueError("expected numeric matrices with the same positive width")
    primary, flagged, kept = (np.require(matrix, dtype=np.float64, requirements=["C", "A"])
                              for matrix in matrices)
    lib = bitmaps.library()
    if lib is None:
        def counts(values):
            return pd.DataFrame(values).value_counts(sort=False)

        excluded = counts(flagged)
        allowed = counts(primary).reindex(excluded.index, fill_value=0) - excluded
        return bool((counts(kept).reindex(excluded.index, fill_value=0) > allowed).any())
    result = lib.arboris_data_retains_flagged(
        primary.ctypes.data, len(primary), flagged.ctypes.data, len(flagged),
        kept.ctypes.data, len(kept), primary.shape[1],
    )
    if result not in (0, 1):
        raise ValueError("invalid sample comparison buffers")
    return bool(result)

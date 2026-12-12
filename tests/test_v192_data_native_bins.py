import json

import numpy as np
import pandas as pd
import pytest

from workbench.data_v2 import bitmaps, sorted_run_bins
from workbench.figure_context import series_summary


def test_sorted_bins_split_levels_not_rows_and_exclude_trailing_missing():
    if bitmaps.library() is None:
        pytest.skip("optional native/data_core build absent")
    values = pd.Series([-1., -0., 0., 0., 1., 2., 3., 3., np.nan])
    count, bounds = sorted_run_bins(values, 2)
    assert count == 5
    np.testing.assert_array_equal(bounds, [[0, 4, 5], [5, 6, 8]])
    levels = pd.Series(np.arange(4, dtype=np.uint64) + 2**63)
    assert sorted_run_bins(levels, 1)[0] == 4
    for empty in (values.iloc[:0], values.iloc[-1:]):
        assert sorted_run_bins(empty, 2)[1].shape == (0, 3)


def test_native_time_summary_matches_pandas_including_empty_bins_and_signed_zero(monkeypatch):
    if bitmaps.library() is None:
        pytest.skip("optional native/data_core build absent")
    frame = pd.DataFrame({"t": [1., 3., -0., 0., 1., 2., np.nan, 4., 5.],
                          "x": [np.nan, 1., 1e18, -1e18, 2., -1., 5., 4., 2.],
                          "y": [np.nan] * 9}, index=[1, 2, 3] * 3)

    def summaries():
        return json.dumps([series_summary(frame, "t", ["x", "y"], max_bins=n) for n in (0, 1, 4, 50)])

    actual = summaries()
    monkeypatch.setattr(bitmaps, "library", lambda: None)
    assert actual == summaries()

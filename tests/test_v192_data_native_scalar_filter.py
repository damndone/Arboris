import numpy as np
import pandas as pd
import pytest

from workbench.data_operations.common import DataColumnCastValidationError, _subset_filter_mask
from workbench.data_v2 import bitmaps
from workbench.statistical_exploration import FilterSpec
from workbench.statistical_exploration_compute import _apply_filters


@pytest.mark.parametrize("native", [True, False])
def test_numeric_filters_select_exact_keys_and_keep_distinct_absence_policies(native, monkeypatch):
    if not native:
        monkeypatch.setattr(bitmaps, "library", lambda: None)
    elif bitmaps.library() is None:
        pytest.skip("optional native/data_core build absent")
    frame = pd.DataFrame({"x": [0., -0., np.nan, 1., np.inf], "id": np.arange(5) + 2**60}, index=[3, 3, 4, 5, 3])
    for column, target in (("x", 0.), ("id", 2**60 + 1)):
        series = frame[column]
        for op in ("eq", "ne"):
            expected = series.eq(target) if op == "eq" else series.notna() & series.ne(target)
            spec = {"column": column, "op": op, "value": target}
            pd.testing.assert_series_equal(_subset_filter_mask(series, spec, "filter"), expected)
            filters = (FilterSpec(column, op, target),)
            pd.testing.assert_frame_equal(_apply_filters(frame, filters), frame[expected])
            with pytest.raises(DataColumnCastValidationError, match="has no value 99"):
                _subset_filter_mask(series, {**spec, "value": 99}, "filter")
    assert _apply_filters(frame, (FilterSpec("x", "eq", 99),)).empty
    selected = _apply_filters(frame, (FilterSpec("x", "not_in", (1., 5.)), FilterSpec("id", "in", [2**60, 2**60 + 2])))
    pd.testing.assert_frame_equal(selected, frame.iloc[[0]])


def test_mask_only_does_not_expand_unmatched_keys_and_admission_still_reports_them():
    from workbench.data_v2 import numeric_membership

    if bitmaps.library() is None:
        pytest.skip("optional native/data_core build absent")
    series = pd.Series([0., np.nan, 2., -0.])
    keys = list(range(1024))
    mask, absent = numeric_membership(series, keys, exclude=False, report_absent=False)
    assert absent is None and mask.tolist() == [True, False, True, True]
    checked, absent = numeric_membership(series, [0, 1, 2, 1], exclude=False)
    assert checked.equals(mask) and absent == [1, 1]

from unittest.mock import Mock

import numpy as np
import pandas as pd
import pytest

from workbench.data_v2 import bitmaps, bounded_distinct_count


def test_bounded_distinct_native_borrows_values_and_preserves_numeric_equality(monkeypatch):
    lib = bitmaps.library()
    if lib is None:
        pytest.skip('optional native/data_core build absent')
    count = Mock(wraps=lib.arboris_data_distinct3)
    monkeypatch.setattr(lib, 'arboris_data_distinct3', count)
    for series in (pd.Series([], dtype=float), pd.Series([np.nan, np.nan]),
                   pd.Series([-0., 0., np.nan]), pd.Series([np.inf, -np.inf, np.nan]),
                   pd.Series([2**60, 2**60 + 1, 2**60 + 2], dtype=np.int64),
                   pd.Series([2**64 - 1, 0], dtype=np.uint64), pd.Series([1., 2., 3., 4.])):
        count.reset_mock()
        assert bounded_distinct_count(series) == min(series.nunique(dropna=True), 3)
        count.assert_called_once_with(series.to_numpy().ctypes.data, len(series), int(series.dtype.kind == 'f'))


def test_non_contiguous_extension_and_unbuilt_columns_use_one_pandas_count(monkeypatch):
    for series in (pd.Series(np.arange(10)[::2], copy=False), pd.Series([pd.NA, 2, 3], dtype='Int64'),
                   pd.Series([1, 2, 3, 4], dtype=np.float32), pd.Series([1, 2, 3, 4])):
        if series.dtype == np.dtype('int64') and series.to_numpy().flags.c_contiguous:
            monkeypatch.setattr(bitmaps, 'library', lambda: None)
        expected = min(series.nunique(), 3)
        count = Mock(wraps=series.nunique)
        monkeypatch.setattr(series, 'nunique', count)
        assert bounded_distinct_count(series) == expected
        count.assert_called_once_with(dropna=True)


def test_native_distinct_errors_are_not_silently_recounted(monkeypatch):
    lib = Mock()
    lib.arboris_data_distinct3.return_value = -1
    monkeypatch.setattr(bitmaps, 'library', lambda: lib)
    with pytest.raises(ValueError, match='distinct'):
        bounded_distinct_count(pd.Series([1., 2.]))


def test_workflow_checks_numeric_columns_once_and_publishes_limits(monkeypatch):
    from workbench import statistical_test_causal_direction as direction
    from workbench.agent.protocol import step_vocabulary_lines

    count = Mock(wraps=bounded_distinct_count)
    monkeypatch.setattr(direction, "bounded_distinct_count", count)
    frame = pd.DataFrame({"a": [1., 2., 3.], "b": [8, 4, 2], "c": [0, 1, 0]})
    direction.check_columns(frame, ["a", "b"])
    assert direction.left_out_candidates(frame, ["a", "b"])["left_out_count"] == 0
    assert count.call_count == 3
    assert direction.CAUSAL_DIRECTION_SUMMARY in step_vocabulary_lines()

import numpy as np
import pandas as pd
import pytest

from workbench.data_v2 import bitmaps


@pytest.fixture(params=["native", "reference"])
def route(request, monkeypatch):
    if request.param == "reference":
        monkeypatch.setattr(bitmaps, "library", lambda: None)
    elif bitmaps.library() is None:
        pytest.skip("optional native/data_core build absent")


def test_n7_mask_summary_counts_all_matches_but_returns_only_the_prefix(route):
    mask = np.array([0, 128, 1, 0, 255, 0, 1, 1, 1, 0], dtype=np.uint8).view(bool)
    mask.flags.writeable = False
    for flags in (mask, mask[::-1], mask[:0]):
        for limit in (0, 2, 12):
            count, positions = bitmaps.mask_summary(flags, limit)
            assert count == np.count_nonzero(flags)
            np.testing.assert_array_equal(positions, np.flatnonzero(flags)[:limit])


def test_n7_cast_previews_match_materialized_schema_without_copying_the_source(route, tmp_path, monkeypatch):
    from tests.test_data_column_cast import _source_project
    from workbench.data_operations import casts
    from workbench.data_operations.frames import _schema_fingerprint, _convert_strict

    source = pd.DataFrame({"x": ["1", "a", None, "b", "c", "d", "e", "f", "g"], "z": range(9)})
    project, run_id, artifact_id = _source_project(tmp_path, source)
    source.index = [1] * len(source)
    converted = source.copy()
    converted["x"] = _convert_strict(source.x, "numeric")[0]
    expected = _schema_fingerprint(converted)
    monkeypatch.setattr(casts, "_read_frame", lambda path, *, stream: source)
    monkeypatch.setattr(source, "copy", lambda: pytest.fail("Compute schema changes from dtypes, not a copy"))
    ref = dict(source_run_id=run_id, source_node_id="stage:source", source_artifact_id=artifact_id)
    single = casts.preview_data_column_cast(project, casts.DataColumnCastSpecV1(**ref, column="x", target_dtype="numeric"))
    batch = casts.preview_data_columns_cast(project, casts.DataColumnsCastSpecV1(**ref, casts=(("x", "numeric"),)))
    assert single.schema_fingerprint_after == batch.schema_fingerprint_after == expected
    for item in (single, batch.items[0]):
        assert item.status == "blocked" and item.failure_count == item.new_missing_count == 7
        assert item.success_count == 1 and item.failure_examples == ("a", "b", "c", "d", "e")


def test_n8_apply_each_subset_filter_once_before_numbering_projected_rows(monkeypatch):
    from unittest.mock import Mock
    from workbench.data_operations import transforms

    mask = Mock(wraps=transforms._subset_filter_mask)
    monkeypatch.setattr(transforms, "_subset_filter_mask", mask)
    frame = pd.DataFrame({"id": range(6), "x": [1, 2, 3, 4, 5, 6], "y": [1, 1, 0, 1, 1, 0]},
                         index=[1, 2, 1, 2, 1, 2])
    filters = [{"column": "x", "op": "gt", "value": 1}, {"column": "x", "op": "le", "value": 5}]
    result = transforms._execute_subset(frame, {"columns": ["id"], "equals": {"y": 1},
                                               "filters": filters, "row_indices": [2, 0]})
    assert mask.call_count == len(filters), "Reuse the validated masks during row selection"
    pd.testing.assert_frame_equal(result, pd.DataFrame({"id": [4, 1]}))
    window = transforms._execute_subset(frame, {"columns": ["id"], "row_range": [0, 1]})
    window.iloc[0, 0] = 99
    assert frame.id.iloc[0] == 0


@pytest.mark.parametrize("op", ["in", "not_in"])
def test_n9_numeric_membership_matches_pandas_and_reports_absent_values_in_order(route, op):
    from workbench.data_operations.common import _subset_filter_mask, DataColumnCastValidationError

    for series, requested in (
        (pd.Series([np.nan, -0., 1., np.inf, 1., 0.]), [0., 0, np.inf]),
        (pd.Series([2**60, 2**60 + 1, 2**60 + 2]), [2**60 + 1, 2**60 + 1]),
        (pd.Series([1, 0, pd.NA], dtype="Int64"), [1, 0]),
        (pd.Series(["a", "b", None]), ["a"]),
    ):
        series.name = "field"
        series.index = [2] * len(series)
        spec = {"column": series.name, "op": op, "value": requested}
        actual = _subset_filter_mask(series, spec, "filter")
        expected = series.isin(requested)
        if op == "not_in":
            expected = series.notna() & ~expected
        pd.testing.assert_series_equal(actual, expected.fillna(False).astype(bool))
        with pytest.raises(DataColumnCastValidationError, match="has no value 72, 51, 72"):
            _subset_filter_mask(series, {**spec, "value": [*requested, 72, 51, 72]}, "filter")


def test_n10_numeric_coercion_retains_numpy_rounding_and_missing_counts(route, monkeypatch, tmp_path):
    from unittest.mock import Mock
    from workbench.cleaning import _coerce_numeric_like_columns
    from workbench.services import dataset_view

    frame = pd.DataFrame({"amount": ["1"] * 128 + ["-99"] + ["bad"] * 31})
    actions = []
    _coerce_numeric_like_columns(frame, [], actions)
    assert actions[0]["conversion_rate"] == 0.8062, "Preserve NumPy rounding at 129/160"
    codes = Mock(wraps=dataset_view.code_mask)
    monkeypatch.setattr(dataset_view, "code_mask", codes)
    monkeypatch.setattr(dataset_view, "load_dataset", lambda *args: ({"source_artifact_id": "raw"}, frame))
    monkeypatch.setattr(dataset_view, "run_labels", lambda *args: {"user_missing_values": {"amount": [-99]}})
    item, = dataset_view.dataset_variables(tmp_path, "run", "node")["variables"]
    assert codes.call_count == 1
    assert (item["missing"], item["declared_missing_matches"], item["unique"]) == (31, 1, 2)
    assert item["mean"] == 1 and item["values"] == [{"value": 1., "count": 128}]

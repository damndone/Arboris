"""Row IDs bind observed rows and pages to the selected source."""

import numpy as np
import pandas as pd
import pytest

from workbench import native_canonical as rows
from workbench.agent.context_tools_support.figures import _align_figure_context_rows
from workbench.data_v2 import bitmaps, complete_cases, ordered_page
from workbench.services import dataset_view
from workbench.statistical_test_pairs import _pairwise
from workbench.statistical_test_proportions import _counts
from workbench.visualization import _align_model_preview_frame


def test_n39_decimal_prefix_preserves_repeats_and_skips_unrequested_keys(monkeypatch):
    index = pd.RangeIndex(10)
    order = ["4", "2", "4", object()]
    selected = rows.analysis_row_positions(index, order, 3)
    np.testing.assert_array_equal(selected, [4, 2, 4])
    if rows.backend_info()["engine"] == "native":
        assert selected.dtype == np.intp and not selected.flags.writeable
    monkeypatch.setattr(rows, "_range_decoder", lambda directory: None)
    assert rows.analysis_row_positions(index, order, 3) == [4, 2, 4]
    assert rows.analysis_row_positions(index, order, 0) == []


def test_n39_no_range_enumeration_and_separate_missing_policies(monkeypatch):
    frame = pd.DataFrame({"x": range(6)})

    def forbid_scan(index):
        raise AssertionError("Align only requested labels on a RangeIndex")

    monkeypatch.setattr(pd.RangeIndex, "__iter__", forbid_scan)
    for key in ("01", "+1", "-0", "1 ", "１", "", "1\0", "6", "9" * 100):
        result = {"analysis_sample": {"row_order": ["4", key]}}
        assert _align_figure_context_rows(frame.x, result, 2) is None
        pd.testing.assert_frame_equal(_align_model_preview_frame(frame, result, 2), frame.iloc[:2])
    result = {"analysis_sample": {"row_order": ["4", "2"]}}
    pd.testing.assert_series_equal(_align_figure_context_rows(frame.x, result, 2), frame.x.iloc[[4, 2]])


def test_n39_decoder_errors_propagate(monkeypatch):
    def fail(*args):
        raise RuntimeError("bad native build")

    monkeypatch.setattr(rows, "_range_decoder", lambda directory: fail)
    with pytest.raises(RuntimeError, match="bad native build"):
        rows.analysis_row_positions(pd.RangeIndex(1), ["0"], 1)


def test_n40_only_resolver_accepts_positional_fallback_after_real_labels():
    order = ("position:1", "position:+01", "position:0")
    index = pd.Index(["2", "x", "position:1", "position:1"])
    assert rows.analysis_row_positions(index, order, 3) is None
    assert rows.analysis_row_positions(index, order, 3, allow_positional=True) == [3, 1, 0]
    for bad in ("position:4", "position:-1", "position:x", "01"):
        assert rows.analysis_row_positions(pd.RangeIndex(4), [bad], 1, allow_positional=True) is None


def test_n40_resolver_projects_cluster_before_selection_and_keeps_scalars(tmp_path, monkeypatch):
    from tests.test_agent_analysis_loop_resolver import _write_source
    from workbench.analysis_loop.resolver import (
        AnalysisLoopSourceResolutionError, resolve_analysis_loop_inputs,
    )

    run_id = _write_source(tmp_path)

    def resolve():
        return resolve_analysis_loop_inputs(tmp_path, run_id=run_id, cluster_variable="company_id")

    frame = pd.DataFrame({"x": range(6), "y": range(6)})
    frame["company_id"] = np.arange(6) + 2**60
    monkeypatch.setattr(pd, "read_parquet", lambda path: frame)
    monkeypatch.setattr(pd.DataFrame, "iloc", property(lambda self: pytest.fail("Select one cluster column first")))
    monkeypatch.setattr(pd.RangeIndex, "__iter__", lambda self: pytest.fail("Avoid scanning RangeIndex"))
    dense = resolve().cluster_values
    assert dense == tuple(range(2**60, 2**60 + 6))
    assert type(dense[0]) is int
    frame["company_id"] = pd.Series([1, None, 2, 2, 3, 3], dtype="Int64")
    nullable = resolve().cluster_values
    assert type(nullable[0]) is int and nullable[1] is pd.NA
    frame.index = pd.RangeIndex(1, 7)
    with pytest.raises(AnalysisLoopSourceResolutionError) as caught:
        resolve()
    assert caught.value.code == "SOURCE_ANALYSIS_ROWS_UNRESOLVED"


def test_predicted_probabilities_use_the_fitted_rows_and_keep_nullable_labels(tmp_path, monkeypatch):
    from unittest.mock import Mock
    from workbench import visualization as plots

    frame = pd.DataFrame({"y": pd.array([0, 1, 0, None], dtype="Int64")})
    result = {"fitted_values_preview": [.8, .1, .2], "analysis_sample": {"row_order": ["1", "2", "3"]}}
    axes = Mock()
    monkeypatch.setattr(plots.plt, "subplots", lambda: (Mock(), axes))
    monkeypatch.setattr(plots, "_save", lambda *_: None)
    plots._plot_pred_prob_by_class(frame, "y", [("fit", result)], tmp_path, tmp_path, {})
    negative, positive = axes.hist.call_args_list
    np.testing.assert_array_equal(negative.args[0], [.1])
    np.testing.assert_array_equal(positive.args[0], [.8])
    result["analysis_sample"]["row_order"] = ["1", "2"]
    assert _align_figure_context_rows(frame.y, result, 3) is None
    with pytest.warns(RuntimeWarning, match="Cannot align class labels"):
        plots._plot_pred_prob_by_class(frame, "y", [("fit", result)], tmp_path, tmp_path, {})
    assert axes.hist.call_count == 2


def test_row_decoder_refuses_a_loaded_module_from_a_different_source(monkeypatch):
    if rows.backend_info()["engine"] != "native":
        pytest.skip("optional native/canonical_numbers build absent")
    from types import SimpleNamespace
    wrong = SimpleNamespace(range_positions=lambda *_: None, ANALYSIS_SAMPLE_SOURCE_SHA256="stale")
    monkeypatch.setattr(rows, "_load", lambda: (wrong, "native", "extension_loaded"))
    with pytest.raises(RuntimeError, match="restart"):
        rows._range_decoder.__wrapped__(rows._extension_directory())


def test_n32_joint_selection_matches_pandas_and_preserves_duplicate_index(monkeypatch):
    frame = pd.DataFrame({
        "x": [np.inf, np.nan, 2., np.nan, 0., -0.],
        "y": [1., 2., 3., np.nan, 4., np.nan],
        "id": [0, 1, 1, 0, 1, 1],
        "nullable": pd.array([0, 1, None, 1, 0, None], dtype="Int64"),
    }, index=[5, 5, 5, 0, 6, 6])
    for names in (["y", "x", "id"], ["id"], ["x", "nullable"], ["x", "x"], []):
        expected = frame.loc[:, names].dropna()
        pd.testing.assert_frame_equal(complete_cases(frame, names), expected, check_exact=True)
        pd.testing.assert_frame_equal(complete_cases(frame.iloc[:0], names), expected.iloc[:0])
    pair = _pairwise(frame, ["x", "x", "absent", "y"])
    monkeypatch.setattr(bitmaps, "library", lambda: None)
    pd.testing.assert_frame_equal(pair, _pairwise(frame, ["x", "y"]), check_exact=True)


def test_n32_counted_groups_drop_incomplete_rows_and_native_errors_propagate(monkeypatch):
    frame = pd.DataFrame({"arm": [1, 1, 2, 2], "events": [1., np.nan, 2., 3.], "n": [3., 4., 6., np.nan]})
    options = dict(group_column="arm", events_column="events", trials_column="n")
    assert _counts(frame, options) == ({1: (1., 3.), 2: (2., 6.)}, 2)
    broken = type("Broken", (), {"arboris_data_complete_rows": lambda *_: -1})()
    monkeypatch.setattr(bitmaps, "library", lambda: broken)
    with pytest.raises(RuntimeError, match="complete-case"):
        _counts(frame, options)


def test_n33_single_percentile_selects_only_required_ranks_without_sorting(monkeypatch):
    from workbench import statistical_exploration_compute as compute

    if bitmaps.library() is None:
        pytest.skip("optional native/data_core build absent")
    monkeypatch.setattr(compute, "_sorted_floats", lambda _: pytest.fail("Select just the adjacent order statistics"))
    column = pd.Series([np.nan, np.inf, -0., -1., 0., 4., -np.inf], index=[1, 3, 2, 2, 2, 1, 3])
    assert compute._stata_percentile(column, 0) == -np.inf
    assert compute._stata_percentile(column, 100) == np.inf
    assert np.signbit(compute._stata_percentile(column, 45))
    assert compute._stata_percentile(column, 50) == 0.
    assert compute._stata_percentile(column, 75) == 4.
    assert compute._stata_percentile(column.iloc[:1], 25) is None


def test_n33_detail_extremes_preserve_pandas_tie_order_and_signed_zero():
    from workbench.statistical_exploration_compute import _detail_variables

    frame = pd.DataFrame({"x": [9., 5., 2., 1., 2., np.nan], "z": [-0., 0., 0., -0., 0., -0.]})
    result = _detail_variables(frame, ("x", "z"))
    for name in frame:
        complete = frame[name].dropna()
        for label, expected in (("smallest", complete.nsmallest(4)), ("largest", complete.nlargest(4).sort_values())):
            assert np.asarray(result[name][label]).tobytes() == expected.to_numpy().tobytes()


def test_adjacent_rank_cannot_wrap_or_run_past_the_sample():
    from workbench import statistical_exploration_compute as compute

    source = pd.Series([5., 8., np.nan, 2.])
    for percentile in (1e-12, 100 - 1e-12):
        with pytest.raises(compute.StatisticalExplorationValidationError, match="out-of-sample adjacent rank"):
            compute._stata_percentile(source, percentile)
    assert compute._stata_percentile(source, 0) == 2.
    assert compute._stata_percentile(source, 100) == 8.


@pytest.mark.parametrize("native", [True, False])
def test_stable_page_positions_match_whole_sort_in_both_directions(native, monkeypatch):
    if not native:
        monkeypatch.setattr(bitmaps, "library", lambda: None)
    elif bitmaps.library() is None:
        pytest.skip("optional native/data_core build absent")
    for values in (
        np.tile([np.inf, 0., np.nan, -np.inf, 1., -0., np.nan, 2., -2.], 10),
        np.array([-(2**63), 2**63 - 1, 2**61 + 1, 2**61, -2, 0, 0]),
        np.arange(70, dtype=np.uint64) % 9 + 2**63,
        np.full(42, np.nan),
        np.empty(0),
        pd.array([2, 1, 2, None], dtype="Int64"),
        pd.Categorical(["a", "b", None, "b"], categories=["b", "a"]),
    ):
        column = pd.Series(values)
        for descending in (False, True):
            expected = column.sort_values(ascending=not descending, kind="mergesort", na_position="last")
            for start in range(0, len(column) + 6, 5):
                actual = ordered_page(column, offset=start, limit=5, descending=descending)
                np.testing.assert_array_equal(actual, expected.index[start:start + 5])


def test_dataset_page_reads_only_selected_rows_in_stored_order_on_ties(monkeypatch):
    frame = pd.DataFrame({"key": [0., 1., 1., np.nan, 2.], "id": list("abcde")}, index=[20, 6, 80, 7, 1])
    monkeypatch.setattr(dataset_view, "load_dataset", lambda *_: ({"source_artifact_id": "x"}, frame))
    with monkeypatch.context() as page_check:
        page_check.setattr(pd.DataFrame, "sort_values", lambda *_a, **_k: pytest.fail("sort only the key column"))
        page = dataset_view.dataset_page(".", "r", "n", sort_by="key", offset=1, limit=2, descending=True)
    assert page["row_numbers"] == [2, 3]
    assert page["rows"] == [{"key": 1., "id": "b"}, {"key": 1., "id": "c"}]
    assert frame.id.str.cat() == "abcde"
    frame.index.name = "key"
    with pytest.raises(ValueError, match="ambiguous"):
        dataset_view.dataset_page(".", "r", "n", sort_by="key")

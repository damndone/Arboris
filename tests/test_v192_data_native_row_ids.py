import numpy as np
import pandas as pd
import pytest

from workbench import native_canonical as rows
from workbench.agent.context_tools_support.figures import _align_figure_context_rows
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

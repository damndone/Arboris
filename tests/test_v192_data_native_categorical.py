import numpy as np
import pandas as pd
import pytest

from workbench.data_v2 import bitmaps


def test_n34_recipe_integer_keys_avoid_cardinality_scan_and_keep_label_bytes(monkeypatch):
    from tests.test_feature_recipe_v186 import _recipe
    from workbench.predictive_research import feature_recipe

    if bitmaps.library() is None:
        pytest.skip("optional native/data_core build absent")

    def recodes():
        for values, mapping in (
            ([2**60, 2**60 + 1, 2**60 + 2], {str(2**60): 1, str(2**60 + 1): 2}),
            ([1, 2, 1], {1: 7, 2: 8}),
            ([0., -0., np.nan], {"0": -0., "2": 3.}),
            ([1., np.inf, 9.5], {"1": 4}),
        ):
            recipe = _recipe("recode", inputs=("x",), output="group",
                             parameters={"input": "x", "mapping": mapping, "default": 9})
            frame = pd.DataFrame({"x": values}, index=[4, 1, 4])
            yield feature_recipe.apply_feature_recipe(frame, recipe)["group"]

    with monkeypatch.context() as patch:
        patch.setattr(feature_recipe, "_string_key_lookup", lambda *_: pytest.fail("Avoid scanning all unique source values"))
        native = list(recodes())
    monkeypatch.setattr(bitmaps, "library", lambda: None)
    for got, expected in zip(native, recodes(), strict=True):
        pd.testing.assert_series_equal(got, expected, check_exact=True)
        assert got.to_numpy().tobytes() == expected.to_numpy().tobytes()


def test_n35_roles_and_plots_keep_tie_order_and_do_not_box_the_outcome(monkeypatch, tmp_path):
    from unittest.mock import Mock
    from workbench import visualization as plots

    frame = pd.DataFrame({"t": [3, 1, 1, 2], "x": [5, 6, 7, 8], "y": [1., 0., np.nan, 1.], "unused": 9})
    if bitmaps.library() is not None:
        monkeypatch.setattr(pd.Series, "nunique", lambda *_a, **_k: pytest.fail("Bound numeric plot cardinality"))
    assert plots._classify_columns(frame, list(frame), 2) == (["t", "x"], ["y"])
    axes = Mock()
    monkeypatch.setattr(plots.plt, "subplots", lambda: (Mock(), axes))
    monkeypatch.setattr(plots, "_save", lambda *_: None)
    monkeypatch.setattr(pd.Series, "tolist", lambda *_: pytest.fail("Do not box outcome rows"))
    plots._plot_time_trend(frame, ["x"], "t", tmp_path, tmp_path, {})
    pd.testing.assert_series_equal(axes.plot.call_args.args[1], frame.sort_values("t")["x"])
    fitted = [("fit", {"fitted_values_preview": [0.75, 0.25]})]
    plots._plot_pred_prob_by_class(frame, "y", fitted, tmp_path, tmp_path, {})
    neg, pos = axes.hist.call_args_list
    np.testing.assert_array_equal(neg.args[0], [0.25])
    np.testing.assert_array_equal(pos.args[0], [0.75])


def test_n36_first_groups_keep_later_rows_and_original_tie_order(monkeypatch, tmp_path):
    from unittest.mock import Mock
    from workbench import visualization as plots
    from workbench.data_v2 import first_group_positions

    entities = [2**60 + j for j in range(22)]
    frame = pd.DataFrame({"entity": entities + entities[::-1], "time": [1, 1, 2, 1] * 11,
                          "y": np.arange(44, dtype=float)}, index=[3] * 44)
    frame.iloc[2, 2] = np.nan
    expected = frame.dropna()
    keys = expected.entity.drop_duplicates().head(20)
    lines = [expected[expected.entity == key].sort_values("time") for key in keys]
    axes = Mock()
    monkeypatch.setattr(plots.plt, "subplots", lambda: (Mock(), axes))
    monkeypatch.setattr(plots, "_save", lambda *_: None)
    with monkeypatch.context() as patch:
        if bitmaps.library() is not None:
            patch.setattr(pd.Series, "drop_duplicates", lambda *_: pytest.fail("Retain only the first groups"))
        plots._plot_entity_trends(frame, "y", "entity", "time", tmp_path, tmp_path, {})
    for call, line in zip(axes.plot.call_args_list, [line for line in lines if len(line) >= 2], strict=True):
        pd.testing.assert_series_equal(call.args[0], line.time)
        pd.testing.assert_series_equal(call.args[1], line.y)
    series = pd.Series([np.nan, -0., np.inf, 7., 0., 8., np.inf])
    assert [tuple(rows) for rows in first_group_positions(series, limit=2)] == [(1, 4), (2, 6)]
    monkeypatch.setattr(bitmaps, "library", lambda: None)
    assert [tuple(rows) for rows in first_group_positions(series, limit=2)] == [(1, 4), (2, 6)]

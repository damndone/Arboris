import json

import numpy as np
import pandas as pd
import pytest

from workbench import statistical_exploration_compute as compute
from workbench.statistical_exploration import ExplorationSpec, FilterSpec, StatisticalExplorationValidationError


def test_n74_select_all_declared_roles_before_masking_without_changing_packets(monkeypatch):
    frame = pd.DataFrame({
        "unused": list("abcdef"), "group": [1, 2, 1, 2, 2, 1], "w": [1, 2, 3, 4, 5, 6],
        "x": [3., np.nan, -0., 2., 9., 1.], "keep": [0, 1, 1, 1, 1, 1], "y": [2., 1., 5., 3., 1., 5.],
    }, index=[1, 3, 3, 6, 6, 12])
    frame.attrs["variable_labels"] = {"x": "Income"}
    filters = (FilterSpec("keep", "eq", 1),)
    specs = [
        ExplorationSpec("summarize", ("x",), filters, {"group_by": "group"}),
        ExplorationSpec("corr", ("y", "x"), filters),
        ExplorationSpec("tabulate", ("group",), filters, {"frequency_weight": "w"}),
        ExplorationSpec("scatter", (), filters, {"x_column": "x", "y_column": "y"}),
        ExplorationSpec("derive_boolean", (), filters, {
            "source_column": "x", "output_name": "top", "comparison": "gte", "percentile": 50,
        }),
    ]
    for spec in specs:
        selected = compute.exploration_input_frame(frame, spec)
        assert "unused" not in selected and selected.attrs == frame.attrs
        assert all(np.shares_memory(selected[name].to_numpy(), frame[name].to_numpy()) for name in selected)
    actual = [compute.execute_exploration(frame, spec) for spec in specs]
    monkeypatch.setattr(compute, "exploration_input_frame", lambda source, spec: source)
    assert json.dumps(actual) == json.dumps([compute.execute_exploration(frame, spec) for spec in specs])


def test_n74_default_column_selection_and_invalid_column_preserve_original_scope():
    frame = pd.DataFrame({"v": [1., 2.], "g": [1, 2]})
    filters = (FilterSpec("g", "eq", 2),)
    assert compute.exploration_input_frame(frame, ExplorationSpec("misstable", (), filters)) is frame
    with pytest.raises(StatisticalExplorationValidationError, match="not found: missing"):
        compute.execute_exploration(frame, ExplorationSpec("misstable", ("missing",), filters))


def test_n75_plot_alignment_matches_pandas_and_borrows_complete_columns(monkeypatch):
    from workbench import visualization
    from workbench.data_v2 import bitmaps

    frame = pd.DataFrame({"left": [-0., np.nan, 3., 2.], "right": [1., 2., np.nan, 6.]}, index=[2, 2, 1, 1])
    expected = pd.concat([frame.left.rename("x"), frame.right.rename("y")], axis=1).dropna()
    complete = frame.iloc[[0, 3]]
    actual = visualization._plot_rows(complete.left, complete.right)
    if bitmaps.library() is not None:
        assert np.shares_memory(actual["x"].to_numpy(), complete.left.to_numpy())
        monkeypatch.setattr(pd.DataFrame, "dropna", lambda *_: pytest.fail("Apply the shared native complete-case mask"))
    pd.testing.assert_frame_equal(visualization._plot_rows(frame.left, frame.right), expected)


def test_n75_keep_scatter_and_first_stage_bytes_and_column_order(monkeypatch, tmp_path):
    from workbench import visualization as plots

    frame = pd.DataFrame({
        "y": [2., 3., np.nan, 4., 8.], "x": [1., 2., 3., np.nan, 5.], "z": [4., 3., 7., 2., 1.],
        "w": ["0", "4", "5", "missing", "2"], "g": ["a", "b", "a", "b", "a"],
    }, index=[3, 1, 1, 0, 2])
    frame.attrs["variable_labels"] = {"x": "Age", "y": "Income"}

    def save(fig, png, *_):
        if png.stem == "iv_first_stage":
            labels = [(ax.get_ylabel(), ax.get_xlabel()) for ax in fig.axes]
            assert labels == [(f"endog: {y}", f"instrument: {x}") for y in ("y", "w") for x in ("z", "x")]
        fig.savefig(png)
        plots._close_figure(fig)

    monkeypatch.setattr(plots, "_save", save)

    def draw(path):
        path.mkdir()
        plots.write_statistical_scatter(frame, path / "explicit.png", x_column="x", y_column="y")
        plots._plot_scatter(frame, "y", ["z", "x"], "ols", path, path, {})
        plots._plot_iv_first_stage(frame, ["y", "w"], ["z", "x"], path, path, {})
        plots._plot_group_boxplots(frame, "w", ["g"], path, path, {})
        return {item.name: item.read_bytes() for item in path.iterdir()}

    current = draw(tmp_path / "native")
    monkeypatch.setattr(plots, "_plot_rows", lambda x, y: pd.concat([x.rename("x"), y.rename("y")], axis=1).dropna())
    assert len(current) == 4 and current == draw(tmp_path / "reference")

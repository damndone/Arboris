import numpy as np
import pandas as pd
import pytest

from workbench.data_v2 import bitmaps, complete_cases
from workbench.statistical_test_pairs import _pairwise
from workbench.statistical_test_proportions import _counts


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

import numpy as np
import pandas as pd
import pytest

from workbench.combinators.by_group import plan_groups, run_by_group
from workbench.data_v2 import bitmaps
from workbench.statistical_exploration_compute import execute_exploration
from workbench.statistical_exploration_spec import ExplorationSpec


@pytest.mark.parametrize("native", [True, False])
def test_group_subsets_preserve_original_order_duplicates_and_missing_groups(native, monkeypatch):
    if not native:
        monkeypatch.setattr(bitmaps, "library", lambda: None)
    elif bitmaps.library() is None:
        pytest.skip("optional native/data_core build absent")
    for values in (np.array([1., -0., 2., 0., np.nan, np.inf, *range(16), 1., np.nan]),
                   np.arange(40) % 13 + 2**60,
                   np.arange(40, dtype=np.uint64) % 13 + 2**63,
                   pd.array([1, 2, 1, 3], dtype="Int64"),
                   np.array([str(v % 3) for v in range(20)])):
        frame = pd.DataFrame({"g": values, "id": range(len(values))}, index=[5] * len(values))
        expected = plan_groups(frame, "g")
        actual = run_by_group(frame, "g", lambda rows: tuple(rows.id))
        assert [entry["key"] for entry in actual] == [group.key for group in expected]
        for entry, group in zip(actual, expected, strict=True):
            assert entry["result"] == tuple(frame.loc[group.mask, "id"])
            assert entry["nobs"] == group.nobs


def test_numeric_group_positions_share_one_stable_index_and_preserve_exploration():
    from workbench.combinators.by_group import group_selections

    if bitmaps.library() is None:
        pytest.skip("optional native/data_core build absent")
    frame = pd.DataFrame({"g": np.arange(100) % 20, "x": np.arange(100) / 3})
    selectors = [selection for _, _, selection in group_selections(frame, "g")]
    assert all(s.dtype == np.intp and s.base is selectors[0].base for s in selectors)
    assert sum(s.size for s in selectors) == len(frame)
    spec = ExplorationSpec(operation="summarize", selected_columns=("x",), options={"group_by": "g"})
    result = execute_exploration(frame, spec)
    for group in result["groups"]:
        expected = frame.loc[frame.g == group["value"], "x"]
        assert group["variables"]["x"]["mean"] == expected.mean()


@pytest.mark.parametrize("dtype", ["Int64", "Float64", "boolean", "string"])
def test_nullable_groups_partition_every_position_once_including_missing(dtype):
    values = pd.array([1, None, 0, 1, None], dtype=dtype)
    frame = pd.DataFrame({"g": values, "x": [1, 2, 3, 4, 5]}, index=[3, 3, 4, 4, 4])
    groups = run_by_group(frame, "g", lambda part: tuple(part.x))
    assert [row["result"] for row in groups] == [(3,), (1, 4), (2, 5)]
    assert [row["nobs"] for row in groups] == [1, 2, 2]
    spec = ExplorationSpec(operation="summarize", selected_columns=("x",), options={"group_by": "g"})
    summaries = execute_exploration(frame, spec)["groups"]
    assert [row["variables"]["x"]["mean"] for row in summaries] == [3, 2.5, 3.5]

import numpy as np
import pandas as pd
import pytest

from workbench.data_v2 import bitmaps, numeric_group_sizes
from workbench.router import classify_dataset


def test_n37_size_summary_keeps_groups_without_observations_and_exact_router_evidence(monkeypatch):
    if bitmaps.library() is None:
        pytest.skip("optional native/data_core build absent")
    frames = [
        pd.DataFrame({"id": [-0., 0., 2., np.nan], "t": [1., 2., np.nan, 3.]}),
        pd.DataFrame({"id": [2**60, 2**60 + 1] * 2, "t": [0, 0, 1, 1]}),
        pd.DataFrame({"id": [np.nan, np.nan], "t": [1., 2.]}),
        pd.DataFrame({"id": [1, 1, 2], "t": [0., -0., np.nan]}),
        pd.DataFrame({"id": [1, 2], "t": [np.inf, np.inf]}),
        pd.DataFrame({"id": [], "t": []}),
    ]
    assert numeric_group_sizes(frames[0].id, frames[0].t) == (2, 0, 2)

    def routes():
        return [classify_dataset(frame, ids, ["t"]) for frame in frames for ids in (["id"], [])]

    with monkeypatch.context() as patch:
        patch.setattr(pd.DataFrame, "groupby", lambda *_: pytest.fail("Group each eligible numeric key once"))
        native = routes()
    monkeypatch.setattr(bitmaps, "library", lambda: None)
    assert native == routes()


def test_n37_ambiguous_group_key_still_raises_and_invalid_native_status_is_visible(monkeypatch):
    frame = pd.DataFrame({"id": [0, 1], "t": [2, 3]})
    frame.index.name = "id"
    with pytest.raises(ValueError, match="ambiguous"):
        classify_dataset(frame, ["id"], ["t"])
    broken = type("Broken", (), {"arboris_data_group_sizes": lambda *_: -1})()
    monkeypatch.setattr(bitmaps, "library", lambda: broken)
    with pytest.raises(RuntimeError, match="group buffers"):
        classify_dataset(frame, [], ["t"])


def test_n38_design_candidates_reuse_counts_and_preserve_missing_parent_semantics(monkeypatch):
    from workbench.design_precheck import collect_design_findings

    frame = pd.DataFrame({
        "psu": [0, 1, 2, 3, 4, 5] * 2,
        "district": [0., 0., 1., 1., 2., np.nan] * 2,
        "region": [0., 0., 1., 1., 2., 2., np.nan, 0., 1., 1., 2., 2.],
        "school": [0, 1, 2, 3, 4, 5] * 2,
    })
    groupby = pd.DataFrame.groupby
    keys = []

    def capture(frame, column, **kwargs):
        keys.append(column)
        return groupby(frame, column, **kwargs)

    with monkeypatch.context() as patch:
        if bitmaps.library() is not None:
            patch.setattr(pd.DataFrame, "groupby", capture)
            patch.setattr(pd.Series, "nunique", lambda *_: pytest.fail("Reuse numeric group sizes"))
        findings = collect_design_findings(frame, modelled_columns=["school"])
        if bitmaps.library() is not None:
            assert keys == ["psu"], "Group only the child with a strictly smaller candidate parent"
    assert [item["column"] for item in findings] == ["psu", "district", "region"]
    assert findings[0]["evidence"] == {
        "n_distinct": 6, "rows_per_level": {"min": 2, "max": 2}, "nests_within": "region",
    }
    assert findings[1]["evidence"]["rows_per_level"] == {"min": 2, "max": 4}
    monkeypatch.setattr(bitmaps, "library", lambda: None)
    assert collect_design_findings(frame, modelled_columns=["school"]) == findings


def test_plot_positions_retain_only_visible_rows_and_design_limits_stop_early():
    from workbench.data_v2 import first_group_positions

    if bitmaps.library() is None:
        pytest.skip("optional native/data_core build absent")
    keys = pd.Series([*range(1000), 0, 1])
    positions = list(first_group_positions(keys, limit=2))
    assert [tuple(group) for group in positions] == [(0, 1000), (1, 1001)]
    assert positions[0].base.size == 4
    assert not list(first_group_positions(pd.Series([np.nan]), limit=1))
    assert numeric_group_sizes(keys, max_groups=2) == ()
    assert numeric_group_sizes(keys) == (1000, 1, 2)

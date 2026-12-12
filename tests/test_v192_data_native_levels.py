import numpy as np
import pandas as pd
import pytest

from workbench import statistical_test_pairs as pairs
from workbench.data_v2 import bitmaps
from workbench.router import YKind, classify_dataset, detect_y_kind


@pytest.mark.parametrize("native", [True, False])
def test_levels_stop_only_after_the_category_and_outcome_cutoff(native, monkeypatch):
    if not native:
        monkeypatch.setattr(bitmaps, "library", lambda: None)
    elif bitmaps.library() is None:
        pytest.skip("optional native/data_core build absent")
    else:
        monkeypatch.setattr(pd.Series, "nunique", lambda *_a, **_k: pytest.fail("use the bounded distinct scan"))
    for levels in (20, 21, 33):
        frame = pd.DataFrame({"y": [*range(levels), -0., np.nan]})
        assert pairs._categorical_cardinality(frame.y) == (20 if levels == 20 else None)
        assert detect_y_kind(frame, "y") == (YKind.COUNT if levels == 20 else YKind.CONTINUOUS)
        assert detect_y_kind(frame.rename(columns={"y": "count"}), "count") == YKind.COUNT
    assert pairs._categorical_cardinality(pd.Series([0., 1., np.nan])) is None
    sample = pd.DataFrame({"a": [0., -0., 0., 1.], "b": [1., 2., 3., np.nan]})
    assert pairs._prepare_correlation_pair(sample, "a", "b")[1]


def test_dataset_route_preserves_missing_and_duplicate_key_evidence():
    frame = pd.DataFrame({"id": [1, 1, 2, 2], "time": [np.nan, 2., 1., 2.]})
    assert classify_dataset(frame, ["id"], ["time"])["secondary_labels"] == ["panel_unbalanced"]
    frame.loc[1, "time"] = np.nan
    assert classify_dataset(frame, ["id"], ["time"])["secondary_labels"] == ["id_time_not_unique"]

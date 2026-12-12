import numpy as np
import pandas as pd
import pytest

from workbench.cleaning import clean_frame
from workbench.data_operations import transforms
from workbench.data_v2 import bitmaps, duplicate_count


@pytest.mark.parametrize("native", [True, False])
def test_duplicate_counts_match_exact_pandas_keys_and_first_repeat(monkeypatch, native):
    if not native:
        monkeypatch.setattr(bitmaps, "library", lambda: None)
    elif bitmaps.library() is None:
        pytest.skip("optional native/data_core build absent")
    nan = np.array([0x7FF8000000000005], dtype=np.uint64).view(np.float64)[0]
    frame = pd.DataFrame({
        "x": [0., -0., np.nan, nan, nan, np.inf, -np.inf, 0.],
        "id": np.array([0, 0, 1, 1, 2, 2, 2, 0], dtype=np.uint64) + 2**63,
        "day": pd.to_datetime(["2024-01-02"] * 2 + [None] * 6),
    }, index=[3] * 8)
    for data in (frame, frame.iloc[:0], frame.iloc[::2], frame.assign(text=list("aaaabbbb"))):
        for keys in (None, ["x", "id"], ["day", "x"], ["day"]):
            expected = data.duplicated(subset=keys)
            assert duplicate_count(data, keys) == expected.sum()
            assert duplicate_count(data, keys, stop_at_first=True) == int(expected.any())


def test_cleaning_keeps_duplicates_and_operations_reject_ambiguous_keys(monkeypatch):
    frame = pd.DataFrame({"id": [1, 1, 1, 2], "day": pd.to_datetime(["2024-01-02"] * 4)})
    if bitmaps.library() is not None:
        monkeypatch.setattr(pd.DataFrame, "duplicated", lambda *_a, **_k: pytest.fail("use borrowed keys"))
    cleaned, actions = clean_frame(frame, date_candidates=["day"])
    pd.testing.assert_frame_equal(cleaned, frame)
    assert {"action": "duplicate_rows_found", "rows": 2, "kept": True} in actions
    with pytest.raises(ValueError, match="DATA_MERGE_MANY_TO_MANY_BLOCKED"):
        transforms._execute_merge(frame, {"keys": ["id", "day"]}, frame)
    with pytest.raises(ValueError, match="duplicate time keys"):
        transforms._execute_tsset(frame, {"time_column": "day", "panel_id_column": "id", "frequency": "D"})

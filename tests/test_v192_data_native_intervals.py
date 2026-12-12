import numpy as np
import pandas as pd
import pytest

from workbench.data_operations import _recode_into_new_column
from workbench.data_v2 import bitmaps, numeric_interval_codes


def test_n30_first_interval_wins_and_recode_matches_pandas_bytes(monkeypatch):
    if bitmaps.library() is None:
        pytest.skip("optional native/data_core build absent")
    x = pd.Series([np.nan, -0., 0., 1., 2., np.inf, -np.inf], index=[3, 3, 0, 4, 6, 1, 1])
    codes, uncovered = numeric_interval_codes(x, [(0, 1), (1, 2)])
    np.testing.assert_array_equal(codes, [0, 1, 1, 1, 2, 0, 0])
    assert uncovered == 2
    large = pd.Series([2**60, 2**60 + 1, 2**60 + 2])
    codes, uncovered = numeric_interval_codes(large, [(2**60 + 1, 2**60 + 2)])
    np.testing.assert_array_equal(codes, [0, 1, 1])
    assert uncovered == 1
    assert numeric_interval_codes(x, [(2**60, 2**60 + 2)]) is None
    assert numeric_interval_codes(large.iloc[::-1], [(0, 1)]) is None
    assert numeric_interval_codes(x.iloc[:0], [None])[1] == 0

    def recodes():
        for source, labels in [
            (x, [(0, 1), ({"low": 0, "high": 2}, 2), ("else", 3)]),
            (x, [("missing", 1), ("missing", 2), ("else", 3)]),
            (x, [(0, -0.), ("else", 4.5)]),
            (large, [(2**60 + 1, 1), ("else", 2)]),
        ]:
            rules = [{"from": key, "to": target} for key, target in labels]
            yield _recode_into_new_column(source.to_frame("x"), {"column": "x", "output": "y", "rules": rules})

    native = list(recodes())
    monkeypatch.setattr(bitmaps, "library", lambda: None)
    for got, expected in zip(native, recodes(), strict=True):
        pd.testing.assert_frame_equal(got, expected, check_exact=True)
        assert got.y.to_numpy().tobytes() == expected.y.to_numpy().tobytes()


def test_n30_invalid_native_interval_status_is_not_a_pandas_fallback(monkeypatch):
    broken = type("Broken", (), {"arboris_data_interval_codes": lambda *_: -1})()
    monkeypatch.setattr(bitmaps, "library", lambda: broken)
    with pytest.raises(RuntimeError, match="interval"):
        numeric_interval_codes(pd.Series([1, 2]), [(0, 1)])


def test_n31_numeric_missing_declarations_keep_exact_counts_and_mask_order(monkeypatch):
    from workbench import user_missing

    if bitmaps.library() is None:
        pytest.skip("optional native/data_core build absent")
    source = pd.DataFrame({
        "x": [np.nan, -0., 2., 3., 4., np.inf],
        "z": [2**60, 2**60 + 1, 2**60 + 2, 2**60 + 3, 2**60 + 256, 2**60 + 512],
    }, index=[7, 7, 2, 1, 1, 0])
    missing = {
        "x": [0., {"low": 2, "high": 3}, 3.],
        "z": [{"low": 2**60 + 1, "high": 2**60 + 3}],
    }
    with monkeypatch.context() as patch:
        patch.setattr(user_missing, "_matches", lambda *_: pytest.fail("Classify numeric ranges in one pass"))
        result, record = user_missing.apply_user_missing(source, missing)
    assert [item["converted"] for item in record["columns"].values()] == [3, 3]
    assert user_missing.code_mask(source.x, ["missing", "2"]).sum() == 1
    monkeypatch.setattr(bitmaps, "library", lambda: None)
    expected, original_record = user_missing.apply_user_missing(source, missing)
    assert record == original_record
    pd.testing.assert_frame_equal(result, expected, check_exact=True)


def test_n44_exact_keys_keep_first_position_and_missing_separate():
    if bitmaps.library() is None:
        pytest.skip("optional native/data_core build absent")
    keys = [2**60 + i for i in range(255)]
    series = pd.Series([keys[-1], keys[11], keys[0], keys[11], -1])
    codes, unseen = numeric_interval_codes(series, [(key, key) for key in keys])
    np.testing.assert_array_equal(codes, [255, 12, 1, 12, 0])
    assert unseen == 1
    floats = pd.Series([np.nan, -0., 0., np.inf, -np.inf, 4.])
    point_rules = [(-0., -0.), (0., 0.), (np.inf, np.inf), (np.nan, np.nan)]
    codes, unseen = numeric_interval_codes(floats, point_rules, missing_code=4)
    np.testing.assert_array_equal(codes, [4, 1, 1, 3, 0, 0])
    assert unseen == 2


def test_n44_interleaved_ranges_and_points_keep_first_match_priority():
    if bitmaps.library() is None:
        pytest.skip("optional native/data_core build absent")
    values = pd.Series([3, 4, 5, 6, 7, 8])
    rules = [(3, 3), (2, 5), (4, 4), (6, 6), (6, 7), None]
    codes, unseen = numeric_interval_codes(values, rules)
    np.testing.assert_array_equal(codes, [1, 2, 2, 4, 5, 6])
    assert unseen == 0


@pytest.mark.parametrize("dtype", ["int64", "uint64"])
def test_missing_codes_never_round_a_retained_integer(dtype):
    from workbench.user_missing import apply_user_missing

    frame = pd.DataFrame({"id": np.array([1, 2**60 + 1, 2**60 + 2], dtype=dtype)})
    with pytest.raises(ValueError, match="round a retained integer at row 2"):
        apply_user_missing(frame, {"id": [1]})
    assert frame.id.iat[1] == 2**60 + 1
    exact = frame.astype({"id": "UInt64" if dtype.startswith("u") else "Int64"})
    result, _ = apply_user_missing(exact, {"id": [1]})
    assert result.id.isna().sum() == 1
    pd.testing.assert_series_equal(result.id.iloc[1:], exact.id.iloc[1:], check_exact=True)

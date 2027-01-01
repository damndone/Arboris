"""Many-to-one merge against pandas, SQLite and R."""

import numpy as np
import pandas as pd
import pytest
from pandas.testing import assert_frame_equal

from test_v192_data_operations_support import EDGE, KEYS, as_records, needs_native, r_reference, r_tables, random_table, sqlite_rows
from workbench.data_operations.specs import DataColumnCastValidationError
from workbench.data_operations.transforms import _execute_merge
from workbench.data_v2.rows import UnsupportedColumn, match_rows, merge_rows

HOWS = ["left", "right", "inner", "outer"]
ROOM = {"growth_policy": {"max_rows": 1000}}


@pytest.fixture(autouse=True)
def native():
    needs_native()


def without_nul(frame):
    """The present outer merge fails on text that holds a NUL character."""
    return frame.assign(word=frame["word"].where(frame["word"] != "a\0", "a"))


def lookup_table(seed, keys, rows=40):
    frame = without_nul(random_table(seed + 1000, rows)).drop_duplicates(keys).drop(columns=["wide", "unsigned", "row"])
    return frame.assign(extra=np.arange(len(frame)))


@pytest.mark.parametrize("how", HOWS)
def test_merge_equals_the_present_path(how):
    rng = np.random.default_rng(3)
    keys_allowed = [name for name in KEYS if name not in ("wide", "unsigned", "nullable")]
    for seed in range(60):
        keys = list(rng.choice(keys_allowed, size=rng.integers(1, 4), replace=False))
        left = without_nul(random_table(seed)).drop(columns=["wide", "unsigned", "nullable"])
        right = lookup_table(seed, keys)
        expected = _execute_merge(left, {"keys": keys, "how": how, "indicator": "source", **ROOM}, right)
        assert_frame_equal(merge_rows(left, right, keys=keys, how=how, indicator="source"), expected, check_exact=True)


@pytest.mark.parametrize("how", HOWS)
def test_empty_tables_merge_as_they_do_now(how):
    left, right = without_nul(random_table(1)), lookup_table(1, ["word"])
    for a, b in ((left.iloc[:0], right), (left, right.iloc[:0]), (left.iloc[:0], right.iloc[:0])):
        a = a.drop(columns=["wide", "unsigned"])
        assert_frame_equal(merge_rows(a, b, keys=["word"], how=how), _execute_merge(a, {"keys": ["word"], "how": how, **ROOM}, b),
                           check_exact=True)


@pytest.mark.parametrize("how,join", [("left", "left"), ("inner", "inner"), ("right", "right"), ("outer", "full")])
def test_pairs_match_sqlite_when_missing_keys_are_allowed_to_match(how, join):
    for seed in range(30):
        left = random_table(seed)[["row", "wide", "real"]]
        right = random_table(seed + 500, 30)[["row", "real", "wide"]].drop_duplicates(["wide", "real"], ignore_index=True)
        right = right.assign(row=np.arange(len(right)))
        pairs = zip(*match_rows(left, right, ["wide", "real"], how))
        expected = sqlite_rows({"a": left, "b": right}, 'select ifnull(a."row", -1), ifnull(b."row", -1) from a '
                               f'{join} join b on a.wide is b.wide and a.real is b.real')
        assert sorted((int(a), int(b)) for a, b in pairs) == sorted(expected)


@pytest.mark.parametrize("how", HOWS)
def test_merge_matches_r_data_table(how):
    left, right = r_tables()
    merged = merge_rows(left, right, keys=["unit", "period"], how=how)
    if how != "outer":
        merged = merged.assign(place=np.arange(len(merged))).sort_values(["unit", "period", "place"], kind="mergesort")
    assert as_records(merged[["unit", "period", "value", "weight"]]) == r_reference(f"merge_{how}")


def test_whole_and_decimal_keys_match_only_when_equal():
    left = pd.DataFrame({"key": [EDGE + 1, EDGE, 1]})
    right = pd.DataFrame({"key": [float(EDGE), 1.5], "held": [1, 2]})
    assert as_records(merge_rows(left, right, keys=["key"])) == [[EDGE + 1, None], [EDGE, 1.0], [1, None]]
    with pytest.warns(UserWarning, match="merging on int and float"):
        assert left.merge(right, on="key", how="left")["held"].tolist()[0] == 1.0
    with pytest.raises(ValueError, match="cannot hold both exactly"):
        merge_rows(left, right, keys=["key"], how="outer")
    assert merge_rows(left.iloc[1:], right, keys=["key"], how="outer")["key"].tolist() == [1.0, 1.5, float(EDGE)]


def test_signed_and_unsigned_keys_match_by_value():
    left = pd.DataFrame({"key": [-1, 2]})
    right = pd.DataFrame({"key": np.array([2**64 - 1, 2], dtype="uint64"), "held": [1, 2]})
    assert as_records(merge_rows(left, right, keys=["key"])) == [[-1, None], [2, 2.0]]


def test_unmatched_rows_do_not_round_the_wide_integers_beside_them():
    left = pd.DataFrame({"key": ["a", "b"]})
    right = pd.DataFrame({"key": ["a", "z"], "id": [EDGE + 1, 5], "code": np.array([2**64 - 1, 5], dtype="uint64")})
    merged = merge_rows(left, right, keys=["key"])
    assert as_records(merged) == [["a", EDGE + 1, 2**64 - 1], ["b", None, None]]
    assert [str(kind) for kind in merged.dtypes] == ["str", "Int64", "UInt64"]
    assert as_records(_execute_merge(left, {"keys": ["key"]}, right)[["key", "id", "code"]]) == as_records(merged)


def test_text_with_a_nul_character_stays_its_own_key():
    left = pd.DataFrame({"key": ["a\0", "a"]})
    right = pd.DataFrame({"key": ["a", "a\0", "b"], "held": [1, 2, 3]})
    assert as_records(merge_rows(left, right, keys=["key"], how="outer")) == [["a", 1], ["a\0", 2], ["b", 3]]
    with pytest.raises(DataColumnCastValidationError, match="values should be unique"):
        _execute_merge(left, {"keys": ["key"], "how": "outer"}, right)


def test_categories_listed_in_another_order_still_match():
    left = pd.DataFrame({"key": pd.Categorical(["x", "y", None], categories=["x", "y"])})
    right = pd.DataFrame({"key": pd.Categorical(["y", "x"], categories=["y", "x"]), "held": [1, 2]})
    assert as_records(merge_rows(left, right, keys=["key"])) == [["x", 2.0], ["y", 1.0], [None, None]]


def test_repeated_second_keys_are_refused_with_their_count():
    right = pd.DataFrame({"key": [1.0, 0.0, -0.0, np.nan, np.nan]})
    with pytest.raises(ValueError, match=r"2 row\(s\) repeat a key of \[key\]"):
        merge_rows(pd.DataFrame({"key": [1.0]}), right, keys=["key"])


@pytest.mark.parametrize("theirs", [
    pd.Series(["1"]), pd.Series([True]), pd.Series(pd.to_datetime(["2020"])),
    pd.Series(pd.to_datetime(["2020"])).dt.tz_localize("UTC"), pd.Series(["1"], dtype="category")])
def test_keys_of_different_kinds_are_refused_by_name(theirs):
    with pytest.raises(UnsupportedColumn, match="Key key has type int64 in the first table"):
        merge_rows(pd.DataFrame({"key": [1]}), pd.DataFrame({"key": theirs}), keys=["key"])


def test_a_result_that_repeats_a_name_is_refused():
    left = pd.DataFrame({"key": [1], "x": [1], "x_left": [2]})
    with pytest.raises(ValueError, match="repeat a column name: x_left"):
        merge_rows(left, pd.DataFrame({"key": [1], "x": [3]}), keys=["key"])
    with pytest.raises(ValueError, match="repeat a column name: x"):
        merge_rows(left, pd.DataFrame({"key": [1]}), keys=["key"], indicator="x")

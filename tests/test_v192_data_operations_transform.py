"""Lags, differences, missing-value fills and recodes against pandas, exact arithmetic and R."""

import math
from collections import Counter
from fractions import Fraction

import numpy as np
import pandas as pd
import pytest
from pandas.testing import assert_frame_equal, assert_series_equal

from test_v192_data_operations_support import EDGE, KEYS, needs_native, r_reference, r_tables, random_table
from workbench.data_operations.common import _recode_into_new_column
from workbench.data_operations.specs import DataColumnCastValidationError
from workbench.data_operations.transforms import _execute_fill_missing, _execute_lag
from workbench.data_v2.rows import UnsupportedColumn, add_lags, difference, fill_missing, lagged, recode_column

EXACT_IN_DOUBLE = [name for name in KEYS if name not in ("wide", "unsigned")]


@pytest.fixture(autouse=True)
def native():
    needs_native()


def parts(seed):
    frame = random_table(seed)
    return frame, frame.iloc[::-3].reset_index(drop=True), frame.iloc[:2], frame.iloc[:0]


@pytest.mark.parametrize("name", EXACT_IN_DOUBLE)
def test_lags_equal_the_present_path(name):
    for seed in range(8):
        for part in parts(seed):
            present = _execute_lag(part, {"columns": [name], "lags": [1, 3, 70]})
            assert_frame_equal(add_lags(part, [name], [1, 3, 70]), present)


@pytest.mark.parametrize("name", ["whole", "small", "real", "single", "nullable", "moment", "naive", "span"])
def test_lagged_differences_equal_the_present_path(name):
    for seed in range(8):
        for part in parts(seed):
            for step in (1, 4, 90):
                present = _execute_lag(part, {"columns": [name], "lags": [1, 2], "difference": step})
                assert_frame_equal(add_lags(part, [name], [1, 2], step=step), present)


@pytest.mark.parametrize("kind", ["int64", "Int64", "uint64", "UInt64", "int32", "UInt16", "Int8"])
def test_integer_lags_and_differences_are_exact(kind):
    limits = np.iinfo(kind.lower())
    rng = np.random.default_rng(41)
    for low, high in ((limits.min // 2, limits.max // 2), (min(EDGE, limits.max) - 9, min(EDGE + 9, limits.max)), (0, 9)):
        source = rng.integers(low, high, 200, dtype=kind.lower(), endpoint=True)
        series = pd.Series(pd.array(source, dtype=kind))
        values = source.tolist()
        assert lagged(series, 2).tolist()[2:] == values[:-2]
        assert difference(series, 3).tolist()[3:] == [later - earlier for earlier, later in zip(values, values[3:])]
        assert lagged(series, 2).isna().sum() == 2 and difference(series, 3).isna().sum() == 3


def test_present_differences_round_or_wrap_where_the_kernel_does_not():
    wide = pd.Series([EDGE + 1, EDGE + 2, 2**62 + 1])
    assert difference(wide, 1).tolist()[1:] == [1, 2**62 - EDGE - 1]
    assert wide.diff(1).tolist()[1:] == [1.0, float(2**62 - EDGE - 1)]
    assert int(wide.diff(1)[2]) != 2**62 - EDGE - 1
    apart = pd.Series([-(2**62) - 5, 2**62], name="x")
    assert apart.diff(1)[1] < 0
    with pytest.raises(ValueError, match="of x exceed"):
        difference(apart, 1)
    narrow = pd.Series([100, -100], dtype="Int8")
    assert (difference(narrow, 1)[1], str(difference(narrow, 1).dtype), narrow.diff(1)[1]) == (-200, "Int64", 56)
    unsigned = pd.Series([5, 3], dtype="UInt64")
    assert (difference(unsigned, 1)[1], unsigned.diff(1)[1]) == (-2, 2**64 - 2)
    assert difference(unsigned[::-1], 1).dtype == "UInt64"


def test_lags_and_differences_match_r():
    left, _ = r_tables()
    pairs = zip(lagged(left["value"], 2), difference(left["value"], 1))
    for pair, expected in zip(pairs, r_reference("shift"), strict=True):
        assert [None if math.isnan(value) else value for value in pair] == [
            value if value is None else pytest.approx(value, rel=1e-14, abs=1e-15) for value in expected]


@pytest.mark.parametrize("series,step,reason", [
    (pd.Series([-(2**63), 2**63 - 1], name="x"), 1, r"1 difference\(s\) of x exceed a signed 64-bit integer"),
    (pd.Series([True, False], name="x"), 1, "Column x has type bool: a difference needs a numeric or time column"),
    (pd.Series(["a", "b"], name="x"), 1, "needs a numeric or time column"),
    (pd.Series(["a", "b"], dtype="category", name="x"), 1, "needs a numeric or time column"),
    (pd.Series([1, 2]), 0, "at least one row")])
def test_a_difference_without_a_meaning_is_refused_by_name(series, step, reason):
    with pytest.raises(ValueError, match=reason):
        difference(series, step)


def test_lag_columns_never_replace_a_column():
    frame = pd.DataFrame({"x": [1, 2], "x_lag1": [3, 4]})
    for columns, lags in ((["x"], [1]), (["x"], [2, 2]), (["x"], [])):
        with pytest.raises(ValueError, match="new and distinct lag columns"):
            add_lags(frame, columns, lags)
    with pytest.raises(ValueError, match="at least one row"):
        lagged(frame["x"], 0)


def present_fill(frame, column, strategy, by):
    spec = {"strategies": [{"column": column, "strategy": strategy}]} | ({"group_by": by} if by else {})
    return _execute_fill_missing(frame, spec)[column]


@pytest.mark.parametrize("by", [[], ["whole"], ["whole", "small"]])
@pytest.mark.parametrize("name", [name for name in KEYS if name not in ("whole", "small")])
def test_the_most_frequent_value_fills_like_the_present_path(name, by):
    compared = 0
    for seed in range(25):
        frame = random_table(seed)
        try:
            expected = present_fill(frame, name, "mode", by)
        except DataColumnCastValidationError:
            with pytest.raises(ValueError, match="No value of"):
                fill_missing(frame, name, "mode", by=by)
            continue
        assert_series_equal(fill_missing(frame, name, "mode", by=by), expected, check_names=False)
        compared += 1
    assert compared >= 5


@pytest.mark.parametrize("by", [[], ["whole"]])
@pytest.mark.parametrize("strategy", ["mean", "median"])
def test_centres_fill_like_the_present_path(strategy, by):
    rng = np.random.default_rng(42)
    for seed in range(40):
        frame = random_table(seed)
        frame["real"] = frame["real"].replace([np.inf, -np.inf], 7.125)
        frame["count"] = pd.array(rng.integers(-5, 6, 60) * 6, dtype="Int64")
        frame.loc[rng.random(60) < 0.3, "count"] = pd.NA
        for name in ("real", "count", "small"):
            actual = fill_missing(frame, name, strategy, by=by)
            try:
                expected = present_fill(frame, name, strategy, by)
            except DataColumnCastValidationError:
                assert name == "count" and not by and actual.dtype == "Float64"
                expected = frame[name].astype("Float64")
                expected = expected.fillna(getattr(expected, strategy)())
            if strategy == "median":
                assert_series_equal(actual, expected, check_names=False, check_exact=True)
            else:
                assert_series_equal(actual, expected, check_names=False, rtol=4e-16, atol=0)


def test_fills_match_exact_arithmetic():
    rng = np.random.default_rng(43)
    frame = pd.DataFrame({"g": rng.integers(0, 5, 400), "x": rng.integers(-900, 900, 400) / 8})
    frame.loc[rng.random(400) < 0.2, "x"] = np.nan
    groups = {key: [Fraction(value) for value in part.dropna()] for key, part in frame.groupby("g")["x"]}
    missing = frame["x"].isna()
    means = fill_missing(frame, "x", "mean", by=["g"])[missing]
    modes = fill_missing(frame, "x", "mode", by=["g"])[missing]
    for key, mean, mode in zip(frame["g"][missing], means, modes, strict=True):
        values = groups[key]
        assert mean == float(sum(values) / len(values))
        counts = Counter(values)
        assert mode == min(value for value, count in counts.items() if count == max(counts.values()))


def test_wide_integers_are_never_rounded_by_a_fill():
    frame = pd.DataFrame({"g": [1, 1, 1, 2, 2], "x": pd.array([EDGE + 1, EDGE + 1, None, 7, None], dtype="Int64")})
    assert fill_missing(frame, "x", "mode", by=["g"]).tolist() == [EDGE + 1, EDGE + 1, EDGE + 1, 7, 7]
    with pytest.raises(ValueError, match="Column x holds integers beyond"):
        fill_missing(frame, "x", "mean", by=["g"])
    with pytest.raises(DataColumnCastValidationError, match="x holds integers that a decimal cannot hold"):
        present_fill(frame, "x", "mean", ["g"])
    assert present_fill(frame, "x", "mode", ["g"]).tolist() == fill_missing(frame, "x", "mode", by=["g"]).tolist()


@pytest.mark.parametrize("column,strategy,by,reason", [
    ("word", "mean", [], "Column word has type str: a mean needs a numeric column"),
    ("maybe", "median", [], "a median needs a numeric column"), ("moment", "mean", [], "a mean needs a numeric column"),
    ("gone", "mode", [], r"No value of gone is present in 1 group\(s\)"),
    ("late", "mean", ["g"], r"No value of late is present in 1 group\(s\)"),
    ("late", "mean", ["word"], "missing group keys in word"), ("both", "mean", [], "infinite values of both signs"),
    ("real", "mean", ["real"], "defines the groups"), ("word", "zero", [], "must be mean, median or mode")])
def test_a_fill_without_a_value_is_refused_by_name(column, strategy, by, reason):
    frame = random_table(1).assign(gone=np.nan, g=[0, 1] * 30, late=[np.nan, 1.0] * 30, both=[np.inf, -np.inf, np.nan] * 20)
    with pytest.raises(ValueError, match=reason):
        fill_missing(frame, column, strategy, by=by)
    with pytest.raises(ValueError, match="No value of"):
        fill_missing(frame.iloc[:0], "real", "mean")


def present_recode(series, rules):
    named = [{"from": {"low": origin[0], "high": origin[1]} if isinstance(origin, tuple) else origin, "to": target}
             for origin, target in rules]
    return _recode_into_new_column(series.to_frame("x"), {"column": "x", "output": "y", "rules": named})["y"]


RULES = {
    "whole": [[(3, 1), ("else", 0)], [((-1, 3), "low"), ("else", "high")], [(7, None), ("else", "copy")],
              [((0, 7), 0.5), ("else", "copy")], [("else", None)]],
    "real": [[((-3, 0.5), 1), ("else", 2)], [("missing", 9), ("else", "copy")], [(1.5, "x"), ("missing", "gone"), ("else", "y")],
             [("else", "copy")], [("missing", "none"), ("else", "copy")]],
    "single": [[((-4, 0), 1), ("else", "copy")]], "small": [[(1, 10), (-5, 20), (9, 30)]],
    "nullable": [[(-4, 1), ("else", 2)], [("missing", 0), ("else", 1)]],
    "flag": [[("True", 1), ("False", 0)], [("True", "yes"), ("else", "no")]], "maybe": [[("True", 1), ("else", 0)]],
    "word": [[("a", 1), ("中文", 2), ("else", 3)], [("a", "first"), ("missing", "none"), ("else", "copy")], [("a", "1"), ("else", "2")]],
    "level": [[("low", 1), ("mid", 2), ("high", 3)], [("low", "poor"), ("else", "copy")], [("absent", 1), ("else", 2)]],
}


@pytest.mark.parametrize("name", RULES)
def test_recodes_equal_the_present_path(name):
    for seed in range(12):
        for part in parts(seed):
            for rules in RULES[name]:
                assert_series_equal(recode_column(part[name], rules), present_recode(part[name], rules), check_names=False)


def test_recode_keeps_wide_integers_and_digits_of_copied_text():
    wide = pd.Series([EDGE, EDGE + 1, None], dtype="Int64", name="x")
    assert recode_column(wide, [(EDGE, 1), ("else", "copy")]).tolist()[:2] == [1, EDGE + 1]
    assert recode_column(pd.Series([EDGE, EDGE + 1]), [(2.0**53, 1), ("else", 2)]).tolist() == [1, 2]
    assert present_recode(pd.Series([EDGE, EDGE + 1]), [(2.0**53, 1), ("else", 2)]).tolist() == [1, 2]
    whole = pd.Series([3, 7], name="x")
    assert recode_column(whole, [(3, "three"), ("else", "copy")]).tolist() == ["three", "7"]
    assert present_recode(whole, [(3, "three"), ("else", "copy")]).tolist() == ["three", "7"]


SPOKEN = {
    "code": (["007", "7", "x", None], [("x", 9), ("else", "copy")], ["007", "7", "9", None]),
    "long_code": (["1234567890123456", "7", None], [("else", "copy")], ["1234567890123456", "7", None]),
    "code_label": (["a", "b", None], [("a", "007"), ("else", 7)], ["007", "7", None]),
    "numbers": (["8", "7", "x", None], [("x", 9), ("else", "copy")], [8, 7, 9, None]),
    "decimals": (["0.5", " 7", "x"], [("x", 9), ("else", "copy")], [0.5, 7, 9]),
    "code_not_copied": (["007", "7"], [("007", 1), ("else", "copy")], [1, 7]),
    "words": (["8", "b", "x"], [("x", 9), ("else", "copy")], ["8", "b", "9"]),
    "long_label_beside_code": (["007", "a", "b"], [("a", EDGE + 1), ("b", 0.5), ("else", "copy")], ["007", str(EDGE + 1), "0.5"]),
    "copied_and_missing": (["8", None, "x"], [("x", None), ("missing", 5), ("else", "copy")], [8, 5, None]),
}


@pytest.mark.parametrize("name", SPOKEN)
@pytest.mark.parametrize("kind", ["str", "category"])
def test_text_that_reads_as_numbers_becomes_numbers_unless_it_is_a_code(name, kind):
    values, rules, expected = SPOKEN[name]
    series = pd.Series(values, dtype=kind, name="x")
    actual = recode_column(series, rules)
    assert [None if pd.isna(value) else value for value in actual] == expected
    if name != "decimals":
        assert_series_equal(actual, present_recode(series, rules), check_names=False)


def test_a_missing_entry_copied_stays_missing_beside_any_label():
    for series in (pd.Series(["a", None], name="x"), pd.Series([7.0, np.nan], name="x"),
                   pd.Series([EDGE + 1, None], dtype="Int64", name="x")):
        for label in (EDGE + 1, 0.5, "b"):
            result = recode_column(series, [("missing", "copy"), ("else", label)])
            assert result.iloc[0] == label and pd.isna(result.iloc[1])


def test_a_numeric_column_keeps_a_code_label_as_text():
    whole = pd.Series([3, 7, 3], name="x")
    for rules in ([(3, "007"), ("else", 7)], [(3, "007"), ("else", "copy")]):
        assert recode_column(whole, rules).tolist() == ["007", "7", "007"]
        assert_series_equal(recode_column(whole, rules), present_recode(whole, rules), check_names=False)


@pytest.mark.parametrize("name,rules,reason", [
    ("whole", [(3, 1)], r"value\(s\) of whole match no rule \(e\.g\. "), ("word", [((1, 2), 1)], "a recode range needs a numeric column"),
    ("whole", [("a", 1)], "Column whole has type int64 and does not compare with 'a'"),
    ("moment", [("else", 1)], "a recode needs numbers, text"), ("flag", [("else", "copy")], "copied truth values"),
    ("wide", [(EDGE, 0.5), ("else", "copy")], "would be rounded next to decimal labels"),
    ("word", [("a", EDGE + 1), ("else", 0.5)], "a label beyond 2\\*\\*53 would be rounded"),
    ("word", [("a", EDGE + 1), ("else", "0.5")], "a label beyond 2\\*\\*53 would be rounded")])
def test_a_recode_without_a_meaning_is_refused_by_name(name, rules, reason):
    source = random_table(1)[name]
    with pytest.raises(ValueError, match=reason):
        recode_column(source, rules, version=1)
    if name == "flag":
        assert_series_equal(recode_column(source, rules), source.astype("string"), check_names=False)
    else:
        with pytest.raises(ValueError, match=reason):
            recode_column(source, rules)

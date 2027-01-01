"""Grouped aggregation against pandas, exact rational arithmetic, SQLite and R."""

import math
from fractions import Fraction
from statistics import median

import numpy as np
import pandas as pd
import pytest
from pandas.testing import assert_frame_equal, assert_series_equal

from test_v192_data_operations_support import EDGE, KEYS, as_records, needs_native, r_reference, r_tables, random_table, sqlite_rows
from workbench.data_operations.specs import DataColumnCastValidationError
from workbench.data_operations.transforms import _execute_aggregate
from workbench.data_v2.rows import UnsupportedColumn, aggregate_rows

ALL = ["sum", "mean", "median", "min", "max", "count", "std"]


@pytest.fixture(autouse=True)
def native():
    needs_native()


def both(frame, by, column, functions):
    present = _execute_aggregate(frame, {"group_by": by, "aggregations": [
        {"column": column, "func": name, "output": name} for name in functions]})
    return aggregate_rows(frame, by=by, aggregations=[(name, column, name) for name in functions]), present


@pytest.mark.parametrize("column,functions", [
    ("whole", ALL), ("small", ALL), ("flag", ALL), ("real", ALL), ("single", ["min", "max", "count", "median"]),
    ("maybe", ["sum", "mean", "min", "max", "count", "std"]), ("nullable", ["sum", "min", "max", "count"]),
    ("wide", ["min", "max", "count"]), ("unsigned", ["min", "max", "count"]),
    ("word", ["min", "max", "count"]), ("level", ["min", "max", "count"]), ("moment", ["min", "max", "count"]),
    ("naive", ["min", "max", "count"]), ("span", ["min", "max", "count"])])
def test_aggregation_equals_the_present_path(column, functions):
    rng = np.random.default_rng(4)
    for seed in range(40):
        frame = random_table(seed)
        by = list(rng.choice([name for name in KEYS if name != column], size=rng.integers(1, 3), replace=False))
        for part in (frame, frame.iloc[:0]):
            actual, present = both(part, by, column, functions)
            assert_frame_equal(actual, present, check_exact=True)


def test_real_statistics_keep_the_present_bits_on_ordinary_numbers():
    rng = np.random.default_rng(5)
    values = rng.normal(size=20_000) * 10.0 ** rng.integers(-8, 9, 20_000)
    values[rng.random(20_000) < 0.1] = np.nan
    frame = pd.DataFrame({"g": rng.integers(0, 300, 20_000), "x": values})
    assert_frame_equal(*both(frame, ["g"], "x", ALL), check_exact=True)


def exact_groups(frame, column):
    present = frame.dropna(subset=[column])
    return [[Fraction(value) for value in group.tolist()] for _, group in present.groupby("g", sort=False)[column]]


def test_real_sums_and_deviations_stay_near_the_exact_value():
    rng = np.random.default_rng(6)
    frame = pd.DataFrame({"g": rng.integers(0, 10, 3000), "x": rng.normal(size=3000) + 1e6})
    result = aggregate_rows(frame, by=["g"], aggregations=[(name, "x", name) for name in ("sum", "mean", "median", "std")])
    for row, values in zip(result.itertuples(), exact_groups(frame, "x"), strict=True):
        total = sum(values)
        centre = total / len(values)
        assert abs(Fraction(row.sum) - total) <= Fraction(math.ulp(float(total)))
        assert abs(Fraction(row.mean) - centre) <= Fraction(5, 2) * Fraction(math.ulp(float(centre)))
        assert row.median == float(median(values))
        spread = math.sqrt(sum((value - centre) ** 2 for value in values) / (len(values) - 1))
        assert row.std == pytest.approx(spread, rel=1e-9, abs=0)


def test_integer_means_and_medians_are_the_exact_value_rounded_once():
    rng = np.random.default_rng(7)
    for kind, low, high in (("int64", -(2**63), 2**63 - 1), ("uint64", 0, 2**64 - 1), ("int64", EDGE - 9, EDGE + 9)):
        frame = pd.DataFrame({"g": rng.integers(0, 40, 400), "x": rng.integers(low, high, 400, dtype=kind, endpoint=True)})
        result = aggregate_rows(frame, by=["g"], aggregations=[("mean", "x", "mean"), ("median", "x", "median")])
        for row, values in zip(result.itertuples(), exact_groups(frame, "x"), strict=True):
            assert row.mean == float(sum(values) / len(values))
            assert row.median == float(median(values))


def test_wide_integers_keep_their_spread():
    frame = pd.DataFrame({"g": [1, 1, 1], "x": [2**62 + 1, 2**62 + 2, 2**62 + 3]})
    actual, present = both(frame, ["g"], "x", ["std"])
    assert actual["std"].tolist() == [1.0]
    assert present["std"].tolist() == [0.0]


def test_an_integer_sum_that_does_not_fit_is_refused():
    frame = pd.DataFrame({"g": [1, 1, 2], "x": [2**62, 2**62, 5]})
    with pytest.raises(ValueError, match=r"The sum of x exceeds a 64-bit integer in 1 group\(s\)"):
        aggregate_rows(frame, by=["g"], aggregations=[("total", "x", "sum")])
    with pytest.raises(DataColumnCastValidationError, match=r"beyond the 64-bit integer range in 1 group\(s\)"):
        _execute_aggregate(frame, {"group_by": ["g"], "aggregations": [{"column": "x", "func": "sum", "output": "s"}]})
    unsigned = frame.assign(x=np.array([2**63, 2**62, 5], dtype="uint64"))
    assert aggregate_rows(unsigned, by=["g"], aggregations=[("total", "x", "sum")])["total"].tolist() == [2**63 + 2**62, 5]


@pytest.mark.parametrize("kind", ["int8", "Int8", "int16", "uint8", "UInt16"])
def test_a_narrow_integer_sum_widens_only_when_it_must(kind):
    for repeats in (1, 400):
        frame = pd.DataFrame({"g": [1] * repeats, "x": pd.array([100] * repeats, dtype=kind)})
        assert_frame_equal(*both(frame, ["g"], "x", ["sum"]), check_exact=True)


def test_single_precision_is_accumulated_in_double_precision():
    rng = np.random.default_rng(8)
    frame = pd.DataFrame({"g": rng.integers(0, 20, 5000), "x": rng.normal(size=5000).astype("float32")})
    result = aggregate_rows(frame, by=["g"], aggregations=[(name, "x", name) for name in ("sum", "mean", "std")])
    assert {str(result[name].dtype) for name in ("sum", "mean", "std")} == {"float32"}
    for row, values in zip(result.itertuples(), exact_groups(frame, "x"), strict=True):
        assert row.sum == np.float32(float(sum(values)))
        assert row.mean == np.float32(float(sum(values) / len(values)))


def test_the_middle_of_two_large_numbers_does_not_overflow():
    frame = pd.DataFrame({"g": [1, 1], "x": [1.7e308, 1.7e308]})
    assert aggregate_rows(frame, by=["g"], aggregations=[("m", "x", "median")])["m"].tolist() == [1.7e308]


def test_nullable_integers_give_missing_statistics_for_groups_without_values():
    frame = pd.DataFrame({"g": [1, 1, 2, 3], "x": pd.array([EDGE + 1, 4, None, 7], dtype="Int64")})
    actual, present = both(frame, ["g"], "x", ["sum", "min", "max", "count", "mean", "median", "std"])
    assert_series_equal(actual["mean"].isna(), present["mean"].isna())
    assert_series_equal(actual["std"].isna(), present["std"].isna())
    assert actual.dtypes.tolist() == present.dtypes.tolist()
    assert actual["mean"].iloc[0] == float(Fraction(EDGE + 5, 2))


def test_counts_extremes_and_sums_match_sqlite():
    for seed in range(20):
        frame = random_table(seed)[["row", "real", "word", "wide", "whole"]]
        frame["real"] = frame["real"].replace([np.inf, -np.inf], 4.0)
        frame["word"] = frame["word"].replace("a\0", "a")
        rows = sqlite_rows({"t": frame}, 'select "word", count("real"), min("wide"), max("wide"), sum("whole"), min("real") '
                                         'from t group by "word" order by min("row")')
        result = aggregate_rows(frame, by=["word"], aggregations=[
            ("n", "real", "count"), ("low", "wide", "min"), ("high", "wide", "max"), ("total", "whole", "sum"),
            ("least", "real", "min")])
        assert as_records(result) == [list(row) for row in rows]


def test_statistics_match_r():
    left, _ = r_tables()
    names = ["sum", "mean", "median", "count", "std"]
    result = as_records(aggregate_rows(left, by=["unit"], aggregations=[(name, "value", name) for name in names]))
    for actual, expected in zip(result, r_reference("group"), strict=True):
        assert actual[0] == expected[0]
        assert actual[1:] == pytest.approx(expected[1:], rel=1e-13, abs=1e-15)


@pytest.mark.parametrize("column,function,reason", [
    ("word", "sum", "needs a numeric column"), ("moment", "mean", "needs a numeric column"),
    ("loose", "min", "categories have no order")])
def test_a_statistic_without_a_meaning_is_refused_by_name(column, function, reason):
    frame = random_table(1).assign(loose=pd.Categorical(["b", "a"] * 30))
    with pytest.raises(UnsupportedColumn, match=f"Column {column} has type .*{reason}"):
        aggregate_rows(frame, by=["whole"], aggregations=[("out", column, function)])
    with pytest.raises(ValueError, match="output names differ"):
        aggregate_rows(frame, by=["whole"], aggregations=[("whole", "real", "sum")])
    with pytest.raises(ValueError, match="unknown group function"):
        aggregate_rows(frame, by=["whole"], aggregations=[("out", "real", "mode")])

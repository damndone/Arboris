"""Row conditions against pandas, SQLite, R and exact comparison."""

import operator as compare

import numpy as np
import pandas as pd
import pytest
from pandas.testing import assert_frame_equal

from test_v192_data_operations_support import EDGE, KEYS, as_records, needs_native, r_reference, r_tables, random_table, sqlite_rows
from workbench.data_operations.specs import SUBSET_FILTER_OPERATORS, DataColumnCastValidationError
from workbench.data_operations.transforms import _execute_subset
from workbench.data_v2.rows import CONDITIONS, UnsupportedColumn, filter_rows, matching_rows

ORDER = {"gt": compare.gt, "ge": compare.ge, "lt": compare.lt, "le": compare.le}
STAMPS = ["2020-03-29 01:30", "2020-03-29T03:30", "1969-12-31 23:59:59.999999", "2020-06-01", "1900-01-01"]
VALUES = {
    "whole": [3, -1, 0, 7, 2.5, 3.0, True, 10**30, -(10**30), float("inf")],
    "wide": [EDGE, EDGE + 1, 2**63 - 1, -(2**63), 0, 2**63],
    "unsigned": [0, 1, 2**63, 2**64 - 1, -1, EDGE + 1],
    "small": [1, -5, 9, 200, 0.5], "real": [1.5, 0, -0.0, -2.25, float("inf"), 5e-324, 1], "single": [-3.5, 0, 1],
    "nullable": [EDGE + 1, EDGE, -4, 0], "flag": [True, False, 1, 0.5], "maybe": [True, False],
    "word": ["a", "B", "", "中文", "abcdefgh1", "zz"], "level": ["low", "mid", "high"],
    "moment": STAMPS, "naive": STAMPS, "span": ["1 day", "-3 hours", "0 days"],
}


@pytest.fixture(autouse=True)
def native():
    needs_native()


def present_path(frame, conditions):
    return _execute_subset(frame, {"filters": [
        {"column": column, "op": operator} | ({} if value is None else {"value": value})
        for column, operator, value in conditions]})


def check(frame, conditions):
    """Both paths give the same table, or both refuse."""
    try:
        expected = present_path(frame, conditions)
    except DataColumnCastValidationError:
        with pytest.raises(ValueError):
            filter_rows(frame, conditions)
        return 0
    assert_frame_equal(filter_rows(frame, conditions), expected)
    return 1


def test_every_product_operator_is_covered():
    assert set(CONDITIONS) | {"between"} == SUBSET_FILTER_OPERATORS


@pytest.mark.parametrize("name", KEYS)
def test_one_condition_equals_the_present_path(name):
    compared = 0
    for seed in range(6):
        frame = random_table(seed)
        for part in (frame, frame.iloc[::-2], frame.iloc[:0]):
            for operator in ("eq", "ne", "gt", "ge", "lt", "le"):
                for value in VALUES[name]:
                    compared += check(part, [(name, operator, value)])
            compared += check(part, [(name, "is_missing", None)]) + check(part, [(name, "not_missing", None)])
    assert compared > 200


@pytest.mark.parametrize("name", [name for name in KEYS if name not in ("moment", "naive", "span")])
def test_lists_equal_the_present_path(name):
    rng = np.random.default_rng(31)
    compared = 0
    for seed in range(20):
        frame = random_table(seed)
        levels = frame[name].dropna().unique().tolist()
        for operator in ("in", "not_in"):
            chosen = [levels[i] for i in rng.integers(0, len(levels), 3)]
            compared += check(frame, [(name, operator, chosen)])
            check(frame, [(name, operator, [*chosen, VALUES[name][-1]])])
    assert compared == 40


def test_joined_conditions_equal_the_present_path():
    rng = np.random.default_rng(32)
    names = [name for name in KEYS if name != "level"]
    compared = 0
    for seed in range(300):
        conditions = []
        for name in rng.choice(names, size=3, replace=False):
            values = VALUES[name]
            low, high = values[rng.integers(len(values))], values[rng.integers(len(values))]
            if rng.random() < 0.4 and low <= high:
                conditions.append((name, "between", [low, high]))
            else:
                conditions.append((name, str(rng.choice(["ge", "le", "ne", "not_missing"])), low))
                conditions[-1] = conditions[-1] if conditions[-1][1] != "not_missing" else (name, "not_missing", None)
        compared += check(random_table(seed, rows=200), conditions)
    assert compared > 100


def test_integers_and_decimals_compare_by_exact_value():
    whole = [2**63 - 1, EDGE, EDGE + 1, EDGE + 2, -EDGE - 1, 0]
    bounds = [2.0**53, 2.0**63, -(2.0**53), 0.5, EDGE + 1]
    for kind in ("int64", "Int64"):
        frame = pd.DataFrame({"x": pd.array(whole, dtype=kind)})
        for name, holds in ORDER.items():
            for bound in bounds:
                assert matching_rows(frame, [("x", name, bound)]).tolist() == [
                    row for row, value in enumerate(whole) if holds(value, bound)]
    decimals = [2.0**53, 2.0**53 + 2, 2.0**64, -np.inf, np.nan]
    frame = pd.DataFrame({"x": decimals})
    for name, holds in ORDER.items():
        assert matching_rows(frame, [("x", name, EDGE + 1)]).tolist() == [
            row for row, value in enumerate(decimals) if holds(value, EDGE + 1)]
    wide = pd.DataFrame({"x": [EDGE, EDGE + 1]})
    assert matching_rows(wide, [("x", "gt", 2.0**53)]).tolist() == [1]
    assert present_path(wide, [("x", "gt", 2.0**53)])["x"].tolist() == [EDGE + 1]


def test_rows_match_sqlite():
    queries = [
        ([("real", "gt", 0.0), ("word", "ne", "a")], '"real" > 0.0 and "word" <> \'a\''),
        ([("whole", "in", [3, 7])], '"whole" in (3, 7)'), ([("whole", "not_in", [0, -1])], '"whole" not in (0, -1)'),
        ([("wide", "gt", 2.0**53)], '"wide" > 9007199254740992.0'), ([("word", "ge", "b")], '"word" >= \'b\''),
        ([("wide", "between", [EDGE, EDGE + 1])], f'"wide" between {EDGE} and {EDGE + 1}'),
        ([("real", "is_missing", None)], '"real" is null'), ([("word", "not_missing", None)], '"word" is not null'),
    ]
    for seed in range(20):
        frame = random_table(seed, rows=120)[["row", "real", "word", "wide", "whole"]]
        frame["real"] = frame["real"].replace([np.inf, -np.inf], 4.0)
        for conditions, where in queries:
            expected = sqlite_rows({"t": frame}, f'select "row" from t where {where} order by "row"')
            assert matching_rows(frame, conditions).tolist() == [row for row, in expected]


def test_rows_match_r():
    left, _ = r_tables()
    assert as_records(filter_rows(left, [("value", "gt", 0.5), ("unit", "ne", "b")])) == r_reference("filter")


def test_a_list_of_dates_selects_those_dates():
    days = pd.Series(pd.to_datetime(["2020-01-01", "2020-01-02", None, "2020-01-03"]))
    for column in (days, days.dt.tz_localize("Europe/Berlin")):
        frame = pd.DataFrame({"day": column})
        chosen = ["2020-01-01", "2020-01-03"]
        assert matching_rows(frame, [("day", "in", chosen)]).tolist() == [0, 3]
        assert matching_rows(frame, [("day", "not_in", chosen)]).tolist() == [1]
        assert present_path(frame, [("day", "in", chosen)]).equals(frame.iloc[[0, 3]].reset_index(drop=True))
        assert present_path(frame, [("day", "not_in", chosen)]).equals(frame.iloc[[1]].reset_index(drop=True))


def test_a_range_of_ordered_categories_follows_their_declared_order():
    frame = pd.DataFrame({"level": pd.Categorical(["low", "high", None, "mid"], categories=["low", "mid", "high"], ordered=True)})
    assert matching_rows(frame, [("level", "between", ["low", "mid"])]).tolist() == [0, 3]
    assert matching_rows(frame, [("level", "between", ["low", "high"])]).tolist() == [0, 1, 3]
    assert present_path(frame, [("level", "between", ["low", "high"])]).equals(frame.iloc[[0, 1, 3]].reset_index(drop=True))
    with pytest.raises(DataColumnCastValidationError, match="bound"):
        present_path(frame, [("level", "between", ["high", "low"])])
    with pytest.raises(ValueError, match="lower bound exceeds"):
        matching_rows(frame, [("level", "between", ["high", "low"])])


def test_a_moment_finer_than_the_column_falls_between_its_values():
    frame = pd.DataFrame({"t": pd.to_datetime(["2020-01-01 00:00:00", "2020-01-01 00:00:01"]).astype("datetime64[s]")})
    between = "2020-01-01 00:00:00.5"
    assert {name: matching_rows(frame, [("t", name, between)]).tolist() for name in ORDER} == {
        "gt": [1], "ge": [1], "lt": [0], "le": [0]}
    with pytest.raises(ValueError, match="has no value"):
        matching_rows(frame, [("t", "eq", between)])


@pytest.mark.parametrize("name,operator,value,reason", [
    ("whole", "eq", 5, "Column whole has no value 5, so this filter would select nothing"),
    ("word", "in", ["a", "absent"], "Column word has no value 'absent'"), ("level", "eq", "unused", "no value 'unused'"),
    ("whole", "gt", "3", "Column whole has type int64 and does not compare with '3'"),
    ("whole", "gt", None, "does not compare with None"), ("whole", "le", float("nan"), "does not compare with nan"),
    ("word", "eq", 3, "Column word has type str and does not compare with 3"),
    ("real", "gt", 2**70 + 1, "no 64-bit number holds"), ("real", "gt", 10**400, "no 64-bit number holds"),
    ("naive", "gt", 5, "does not compare with 5"), ("naive", "gt", "soon", "does not compare with 'soon'"),
    ("naive", "gt", "2020-01-01T00:00+02:00", "does not compare"), ("naive", "gt", "NaT", "does not compare"),
    ("moment", "gt", "2020-10-25 02:30", "[Aa]mbiguous|dst"), ("level", "gt", "top", "does not compare with 'top'"),
    ("loose", "gt", "a", "categories have no order"), ("whole", "in", [], "non-empty list"), ("whole", "in", 3, "non-empty list"),
    ("whole", "between", [3], "exactly two bounds"), ("whole", "between", [7, 3], "lower bound exceeds the upper"),
    ("whole", "like", 3, "unknown filter operator")])
def test_a_condition_without_a_meaning_is_refused_by_name(name, operator, value, reason):
    frame = random_table(1).assign(loose=pd.Categorical(["b", "a"] * 30))
    with pytest.raises(ValueError, match=reason):
        matching_rows(frame, [(name, operator, value)])


def test_an_unsupported_column_is_refused_and_no_condition_keeps_every_row():
    frame = pd.DataFrame({"mixed": pd.Series([1, "a"], dtype=object)})
    with pytest.raises(UnsupportedColumn, match="Column mixed has type object"):
        matching_rows(frame, [("mixed", "eq", 1)])
    assert matching_rows(frame, []).tolist() == [0, 1]

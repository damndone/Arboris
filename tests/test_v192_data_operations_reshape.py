"""Reshape in both directions against pandas and R."""

import numpy as np
import pandas as pd
import pytest
from pandas.testing import assert_frame_equal

from test_v192_data_operations_support import EDGE, KEYS, as_records, needs_native, r_reference, r_tables, random_table
from workbench.data_operations.transforms import _execute_reshape
from workbench.data_v2.rows import long_to_wide, row_groups, wide_to_long


@pytest.fixture(autouse=True)
def native():
    needs_native()


def present_wide(frame, index, columns, values):
    return _execute_reshape(frame, {"direction": "long_to_wide", "index": index, "columns": columns, "values": values})


def test_groups_are_numbered_by_first_appearance():
    rng = np.random.default_rng(1)
    for seed in range(80):
        frame = random_table(seed)
        names = list(rng.choice(KEYS, size=rng.integers(1, 4), replace=False))
        codes, first = row_groups(frame, names)
        expected = frame.groupby(names, sort=False, dropna=False, observed=True).ngroup()
        assert codes.tolist() == expected.tolist()
        assert first.tolist() == np.flatnonzero(~frame.duplicated(names)).tolist()


SAFE_VALUES = [name for name in KEYS if name not in ("wide", "unsigned")]


@pytest.mark.parametrize("values", SAFE_VALUES)
def test_long_to_wide_equals_the_present_path(values):
    rng = np.random.default_rng(2)
    for seed in range(25):
        frame = random_table(seed)
        index, columns = list(rng.choice(KEYS, size=2, replace=False)), str(rng.choice(KEYS))
        if columns in index or values in (*index, columns):
            continue
        frame = frame.drop_duplicates([*index, columns])
        frame["level"] = frame["level"].cat.remove_unused_categories()
        actual = long_to_wide(frame, index=index, columns=columns, values=values)
        assert_frame_equal(actual, present_wide(frame, index, columns, values), check_exact=True)


def test_wide_integers_survive_the_holes_of_a_wide_table():
    frame = pd.DataFrame({"unit": [1, 1, 2], "time": ["a", "b", "a"], "id": [EDGE + 1, 5, 2**63 - 1]})
    wide = long_to_wide(frame, index=["unit"], columns="time", values="id")
    assert wide["a"].tolist() == [EDGE + 1, 2**63 - 1]
    assert as_records(wide[["b"]]) == [[5], [None]]
    assert str(wide["b"].dtype) == "Int64"
    assert present_wide(frame, ["unit"], "time", "id")["a"].tolist() == wide["a"].tolist()
    complete = long_to_wide(frame.iloc[:2], index=["unit"], columns="time", values="id")
    assert str(complete["a"].dtype) == "int64" and complete["a"].iloc[0] == EDGE + 1


def test_categories_keep_their_declared_order_even_when_one_is_unused():
    held = pd.Categorical(["mid", "high", "low"], categories=["low", "mid", "high", "unused"], ordered=True)
    frame = pd.DataFrame({"unit": 1, "level": held, "x": [1, 2, 3]})
    names = [*long_to_wide(frame, index=["unit"], columns="level", values="x").columns]
    assert names == ["unit", "low", "mid", "high"]
    assert [*present_wide(frame, ["unit"], "level", "x").columns] == ["unit", "mid", "high", "low"]


def test_a_repeated_cell_is_refused_with_its_count():
    frame = pd.DataFrame({"unit": [1, 1, 1, np.nan, np.nan], "time": [1] * 5, "x": range(5)})
    with pytest.raises(ValueError, match=r"3 row\(s\) repeat a key of \[unit, time\]"):
        long_to_wide(frame, index=["unit"], columns="time", values="x")


def test_long_to_wide_of_no_rows_equals_the_present_path():
    frame = random_table(0).iloc[:0]
    assert_frame_equal(long_to_wide(frame, index=["whole"], columns="word", values="real"),
                       present_wide(frame, ["whole"], "word", "real"), check_exact=True)


@pytest.mark.parametrize("names", [["real", "single"], ["whole", "small"], ["word"], ["level"], ["moment"],
                                   ["real", "whole"], ["flag"], ["nullable", "whole"], ["maybe"], ["word", "whole"]])
def test_wide_to_long_equals_the_present_path(names):
    for seed in range(5):
        for frame in (random_table(seed), random_table(seed).iloc[:0]):
            expected = _execute_reshape(frame, {"direction": "wide_to_long", "id_columns": ["row", "naive"],
                                                "value_columns": names, "var_name": "source", "value_name": "held"})
            actual = wide_to_long(frame, id_columns=["row", "naive"], value_columns=names, var_name="source",
                                  value_name="held")
            assert_frame_equal(actual, expected, check_exact=True)


def test_an_integer_a_decimal_column_would_round_is_refused():
    frame = pd.DataFrame({"unit": [1], "count": [EDGE + 1], "share": [0.5]})
    with pytest.raises(ValueError, match="Column count holds integers"):
        wide_to_long(frame, id_columns=["unit"], value_columns=["count", "share"])
    exact = frame.assign(count=2**60)
    assert wide_to_long(exact, id_columns=["unit"], value_columns=["count", "share"])["value"].tolist() == [2.0**60, 0.5]


def test_both_directions_match_r_data_table():
    left, _ = r_tables()
    kept = left.dropna(subset=["unit", "period"]).drop_duplicates(["unit", "period"]).astype({"period": "int64"})
    wide = long_to_wide(kept, index=["unit"], columns="period", values="value")
    assert [str(name) for name in wide.columns] == r_reference("wide_names")
    assert as_records(wide) == r_reference("wide")
    wide.columns = [str(name) for name in wide.columns]
    long = wide_to_long(wide, id_columns=["unit"], value_columns=list(wide.columns[1:]))
    assert as_records(long) == r_reference("long")

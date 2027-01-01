"""Stable multi-key sort against pandas, SQLite and R."""

import numpy as np
import pandas as pd
import pytest
from pandas.testing import assert_frame_equal

from test_v192_data_operations_support import KEYS, as_records, needs_native, r_reference, r_tables, random_table, sqlite_rows
from workbench.data_v2.rows import row_order, sort_rows


@pytest.fixture(autouse=True)
def native():
    needs_native()


@pytest.mark.parametrize("missing_first", [False, True])
@pytest.mark.parametrize("descending", [False, True])
@pytest.mark.parametrize("name", KEYS)
def test_one_key_orders_rows_as_pandas_does(name, descending, missing_first):
    for seed in range(5):
        frame = random_table(seed)
        expected = frame.sort_values([name], ascending=not descending, kind="mergesort", ignore_index=True,
                                     na_position="first" if missing_first else "last")
        actual = sort_rows(frame, [name], descending=descending, missing_first=missing_first)
        assert_frame_equal(actual, expected, check_exact=True)


def test_several_keys_and_directions_order_rows_as_pandas_does():
    rng = np.random.default_rng(20261227)
    for seed in range(120):
        frame = random_table(seed)
        names = list(rng.choice(KEYS, size=rng.integers(2, 5), replace=False))
        descending = [bool(flag) for flag in rng.integers(0, 2, len(names))]
        expected = frame.sort_values(names, ascending=[not flag for flag in descending], kind="mergesort",
                                     ignore_index=True)
        assert_frame_equal(sort_rows(frame, names, descending=descending), expected, check_exact=True)


def test_order_matches_sqlite_for_numbers_and_text():
    names = ["wide", "real", "word", "whole", "nullable"]
    for seed in range(40):
        frame = random_table(seed, 40)
        frame["word"] = frame["word"].where(frame["word"] != "a\0", "a")
        rng = np.random.default_rng(seed)
        chosen = list(rng.permutation(names)[:3])
        descending = [bool(flag) for flag in rng.integers(0, 2, 3)]
        order = ", ".join(f'"{name}" {"desc" if flag else "asc"} nulls last' for name, flag in zip(chosen, descending))
        rows = sqlite_rows({"t": frame[["row", *chosen]]}, f'select "row" from t order by {order}, "row"')
        assert row_order(frame, chosen, descending=descending).tolist() == [row for row, in rows]


def test_order_matches_r_data_table():
    left, _ = r_tables()
    assert as_records(sort_rows(left, ["unit", "period"], descending=[False, True])) == r_reference("sort")


def test_an_empty_table_and_an_unnamed_index_keep_their_columns():
    frame = random_table(1)
    assert_frame_equal(sort_rows(frame.iloc[:0], ["word", "real"]), frame.iloc[:0], check_exact=True)
    moved = frame.set_axis(np.arange(len(frame)) * 3 + 5)
    assert_frame_equal(sort_rows(moved, ["word"]), sort_rows(frame, ["word"]), check_exact=True)


def test_one_direction_is_needed_for_each_key():
    with pytest.raises(ValueError, match="one direction for each key"):
        sort_rows(pd.DataFrame({"a": [1], "b": [2]}), ["a", "b"], descending=[True])

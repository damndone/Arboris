"""One row for each key against pandas, SQLite and R."""

import numpy as np
import pandas as pd
import pytest
from pandas.testing import assert_frame_equal

from test_v192_data_operations_support import EDGE, KEYS, as_records, needs_native, r_reference, r_tables, random_table, sqlite_rows
from workbench.data_operations.transforms import _execute_dedupe
from workbench.data_v2.rows import UnsupportedColumn, dedupe_rows, kept_rows


@pytest.fixture(autouse=True)
def native():
    needs_native()


def check(frame, by, keep):
    assert_frame_equal(dedupe_rows(frame, by, keep=keep), _execute_dedupe(frame, {"columns": by, "keep": keep}))


@pytest.mark.parametrize("keep", ["first", "last"])
@pytest.mark.parametrize("name", KEYS)
def test_one_key_keeps_the_same_rows_as_the_present_path(name, keep):
    for seed in range(10):
        frame = random_table(seed)
        for part in (frame, frame.iloc[::-3], frame.iloc[:1], frame.iloc[:0]):
            check(part, [name], keep)


@pytest.mark.parametrize("keep", ["first", "last"])
def test_several_keys_keep_the_same_rows_as_the_present_path(keep):
    rng = np.random.default_rng(12)
    for seed in range(150):
        by = list(rng.choice(KEYS, size=rng.integers(2, 5), replace=False))
        check(random_table(seed, rows=int(rng.integers(0, 300))), by, keep)


@pytest.mark.parametrize("keep,pick", [("first", "min"), ("last", "max")])
def test_kept_rows_match_sqlite(keep, pick):
    for seed in range(30):
        frame = random_table(seed)[["row", "real", "word", "wide", "whole"]]
        frame["real"] = frame["real"].replace([np.inf, -np.inf], 4.0)
        frame["word"] = frame["word"].replace("a\0", "a")
        for by in (["real"], ["word", "whole"], ["wide", "real"]):
            keys = ", ".join(f'"{name}"' for name in by)
            expected = sqlite_rows({"t": frame}, f'select {pick}("row") from t group by {keys} order by 1')
            assert [[row] for row in kept_rows(frame, by, keep=keep)] == [list(row) for row in expected]


@pytest.mark.parametrize("keep", ["first", "last"])
def test_kept_rows_match_r(keep):
    left, _ = r_tables()
    assert as_records(dedupe_rows(left, ["unit", "period"], keep=keep)) == r_reference(f"dedupe_{keep}")


def test_neighbouring_wide_integers_are_different_keys():
    frame = pd.DataFrame({"x": pd.array([EDGE, EDGE + 1, None, EDGE + 1, None], dtype="Int64")})
    assert kept_rows(frame, ["x"]).tolist() == [0, 1, 2]
    assert kept_rows(frame, ["x"], keep="last").tolist() == [0, 3, 4]


def test_a_request_that_cannot_be_met_is_refused():
    frame = random_table(0).assign(mixed=pd.Series([1, "a"] * 30, dtype=object))
    with pytest.raises(ValueError, match="first or last"):
        kept_rows(frame, ["whole"], keep="none")
    with pytest.raises(UnsupportedColumn, match="Column mixed has type object"):
        dedupe_rows(frame, ["mixed"])

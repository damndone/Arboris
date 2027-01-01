"""Tables, references and column descriptors shared by the data operation tests."""

import json
import sqlite3
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from workbench.data_v2 import bitmaps
from workbench.data_v2.rows import UnsupportedColumn, key_column, key_table

FIXTURES = Path(__file__).parent / "fixtures/v192_data_operations"
EDGE = 2**53
WORDS = ["", "a", "a\0", "B", "b", "Zürich", "z", "中文", "中国", "🙂", "abcdefgh1", "abcdefgh2", " a"]


def needs_native():
    if bitmaps.library() is None:
        pytest.skip("optional native/data_core build absent")


def random_table(seed, rows=60):
    """Few distinct values per column, so ties, duplicate keys and missing entries are common."""
    rng = np.random.default_rng(seed)

    def pick(values, dtype=None):
        chosen = [values[i] for i in rng.integers(0, len(values), rows)]
        return pd.Series(chosen, dtype=dtype)

    stamps = ["2020-03-29 01:30", "2020-03-29 03:30", "1969-12-31 23:59:59.999999", None, "2020-10-25 00:30"]
    return pd.DataFrame({
        "row": np.arange(rows),
        "whole": pick([3, -1, 0, 7, 3], "int64"),
        "wide": pick([EDGE, EDGE + 1, EDGE + 2, -EDGE - 1, 2**63 - 1, -(2**63)], "int64"),
        "unsigned": pick([0, 1, 2**63, 2**64 - 1, EDGE + 1], "uint64"),
        "small": pick([1, -5, 9], "int8"),
        "real": pick([1.5, np.nan, 0.0, -0.0, -2.25, np.inf, -np.inf, 5e-324], "float64"),
        "single": pick([0.1, np.nan, -3.5], "float32"),
        "nullable": pick([EDGE + 1, None, EDGE, -4], "Int64"),
        "flag": pick([True, False], "bool"),
        "maybe": pick([True, None, False], "boolean"),
        "word": pick([*WORDS, None], "str"),
        "level": pd.Series(pd.Categorical(pick(["high", "low", None, "mid"], "object"),
                                          categories=["low", "mid", "high", "unused"], ordered=True)),
        "moment": pd.Series(pd.to_datetime(pick(stamps, "object"), format="ISO8601")).dt.tz_localize("UTC")
                  .dt.tz_convert("Europe/Berlin"),
        "naive": pd.Series(pd.to_datetime(pick(stamps, "object"), format="ISO8601")).astype("datetime64[ns]"),
        "span": pd.Series(pd.to_timedelta(pick(["1 day", None, "-3 hours"], "object"))),
    })


KEYS = [name for name in random_table(0).columns if name != "row"]


def sqlite_rows(tables, query):
    """Run one query on tables whose missing values are NULL. SQLite compares numbers exactly."""
    with sqlite3.connect(":memory:") as connection:
        for name, frame in tables.items():
            columns = ", ".join(f'"{column}"' for column in frame.columns)
            connection.execute(f"create table {name} ({columns})")
            records = [[None if pd.isna(value) else value.item() if isinstance(value, np.generic) else value
                        for value in record] for record in frame.astype(object).itertuples(index=False, name=None)]
            connection.executemany(f"insert into {name} values ({', '.join('?' * len(frame.columns))})", records)
        return connection.execute(query).fetchall()


def r_reference(name):
    return json.loads((FIXTURES / "reference.json").read_text(encoding="utf-8"))[name]


def r_tables():
    text = {"unit": "str", "label": "str"}
    return (pd.read_csv(FIXTURES / "left.csv", dtype=text), pd.read_csv(FIXTURES / "right.csv", dtype=text))


def as_records(frame):
    """Rows as plain values with None for missing entries."""
    return [[None if pd.isna(value) else value for value in record]
            for record in frame.astype(object).itertuples(index=False, name=None)]


@pytest.mark.parametrize("values,reason", [
    (pd.Series([1, "a"], dtype=object), "object"),
    (pd.Series([1 + 2j]), "complex128"),
    (pd.Series(pd.period_range("2020", periods=2, freq="Y")), "period"),
    (pd.Series(pd.arrays.SparseArray([0, 1])), "Sparse"),
])
def test_a_column_type_the_kernels_do_not_cover_is_refused_by_name(values, reason):
    with pytest.raises(UnsupportedColumn, match=f"Column key has type .*{reason}"):
        key_column(values.rename("key"))


def test_repeated_or_absent_key_names_are_refused():
    frame = pd.DataFrame([[1, 2]], columns=["a", "a"])
    with pytest.raises(UnsupportedColumn, match="repeated"):
        key_table(frame, ["a"])
    for names in ([], ["b"], ["a", "a"]):
        with pytest.raises(ValueError, match="distinct present columns"):
            key_table(pd.DataFrame({"a": [1]}), names)


@pytest.mark.parametrize("name", KEYS)
def test_a_descriptor_reads_missing_entries_from_sliced_and_reversed_columns(name):
    column = random_table(3)[name]
    for part in (column, column.iloc[7:31], column.iloc[::-2], column.iloc[:0]):
        described = key_column(part)
        missing = np.zeros(len(part), dtype=bool) if described.missing is None else described.missing
        if described.kind == "f":
            missing = missing | np.isnan(described.values)
        assert missing.tolist() == part.isna().tolist()
        if described.kind == "t":
            text = described.values.tobytes()
            decoded = [text[a:b].decode() for a, b in zip(described.offsets, described.offsets[1:])]
            assert [t for t, gone in zip(decoded, missing) if not gone] == part.dropna().tolist()

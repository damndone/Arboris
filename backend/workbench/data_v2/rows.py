"""Row comparison and data operations through the verified data core.

An operation asks a kernel for row positions and gathers the table once, so types, categories
and time zones stay as they were. Where the present pandas path rounds or wraps a value in
silence, it keeps the value exact or refuses. Product recoding shares label conversion,
but still uses its own rule matcher.
"""
from __future__ import annotations

import ctypes
import math
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Mapping, Sequence

import numpy as np
import pandas as pd

from . import (bitmaps, exact_target, exact_whole_text, first_inexact_integer, group_slices,
               holds_wide_integer, is_wide, numbers_from_text)
from ..cleaning import holds_codes

DESCENDING = 1
MISSING_FIRST = 2


def retains_flagged(primary, flagged, kept) -> bool:
    """Does the kept sample exceed the unflagged multiplicity of any flagged value?"""
    matrices = primary, flagged, kept
    if any(matrix.ndim != 2 or not matrix.shape[1] or matrix.shape[1] != primary.shape[1]
           for matrix in matrices):
        raise ValueError("expected numeric matrices with the same positive width")
    primary, flagged, kept = (np.require(matrix, dtype=np.float64, requirements=["C", "A"])
                              for matrix in matrices)
    lib = bitmaps.library()
    if lib is None:
        def counts(values):
            return pd.DataFrame(values).value_counts(sort=False)

        excluded = counts(flagged)
        allowed = counts(primary).reindex(excluded.index, fill_value=0) - excluded
        return bool((counts(kept).reindex(excluded.index, fill_value=0) > allowed).any())
    result = lib.arboris_data_retains_flagged(
        primary.ctypes.data, len(primary), flagged.ctypes.data, len(flagged),
        kept.ctypes.data, len(kept), primary.shape[1],
    )
    if result not in (0, 1):
        raise ValueError("invalid sample comparison buffers")
    return bool(result)


class UnsupportedColumn(ValueError):
    """A column these kernels do not cover. The caller keeps its present path and says so."""


class ColumnView(ctypes.Structure):
    _fields_ = [("kind", ctypes.c_size_t), ("values", ctypes.c_void_p), ("offsets", ctypes.c_void_p),
                ("length", ctypes.c_size_t), ("missing", ctypes.c_void_p)]


@dataclass(frozen=True)
class KeyColumn:
    """One column as 64-bit numbers or UTF-8 text, with the domain in which its values are comparable."""

    kind: str
    values: np.ndarray
    offsets: np.ndarray | None
    missing: np.ndarray | None
    domain: object

    def view(self) -> ColumnView:
        return ColumnView(ord(self.kind), self.values.ctypes.data,
                          None if self.offsets is None else self.offsets.ctypes.data, self.values.nbytes,
                          None if self.missing is None else self.missing.ctypes.data)


def native_library():
    lib = bitmaps.library()
    if lib is None:
        raise RuntimeError("row operations need the native data core. Run scripts/build_native.py.")
    return lib


def refuse(series: pd.Series, reason: str):
    raise UnsupportedColumn(f"Column {series.name} has type {series.dtype}: {reason}.")


def _aligned(values, dtype):
    return np.require(values, dtype=dtype, requirements=["C", "A"])


def _flags(missing):
    flags = _aligned(missing, np.bool_)
    return flags if flags.any() else None


def _text_column(series):
    import pyarrow as pa

    arrow = pa.array(series.array, type=pa.large_string(), from_pandas=True)
    if isinstance(arrow, pa.ChunkedArray):
        arrow = arrow.combine_chunks()
    _, offsets, text = arrow.buffers()
    count = len(arrow) + 1
    offsets = (np.zeros(count, dtype=np.int64) if offsets is None
               else np.frombuffer(offsets, dtype=np.int64, count=count, offset=arrow.offset * 8))
    text = np.frombuffer(text, dtype=np.uint8) if text is not None and text.size else np.empty(0, dtype=np.uint8)
    missing = _flags(arrow.is_null().to_numpy(zero_copy_only=False)) if arrow.null_count else None
    return KeyColumn("t", text, _aligned(offsets, np.int64), missing, "text")


def key_column(series: pd.Series) -> KeyColumn:
    """Describe a column for the kernels, or refuse its type by name."""
    dtype = series.dtype
    if isinstance(dtype, pd.CategoricalDtype):
        codes = _aligned(series.cat.codes, np.int64)
        return KeyColumn("i", codes, None, _flags(codes < 0), dtype)
    if isinstance(dtype, pd.StringDtype) or (isinstance(dtype, pd.ArrowDtype) and dtype.type is str):
        return _text_column(series)
    plain = isinstance(dtype, np.dtype)
    if isinstance(dtype, pd.DatetimeTZDtype) or (plain and dtype.kind in "mM"):
        return KeyColumn("i", _aligned(series.array.asi8, np.int64), None, _flags(series.isna()), dtype)
    numeric = dtype if plain else getattr(dtype, "numpy_dtype", None)
    if numeric is None or dtype.kind not in "iufb" or numeric.itemsize > 8:
        refuse(series, "these row operations read numbers, text, categories and time stamps")
    kind = "u" if dtype.kind == "u" else "f" if dtype.kind == "f" else "i"
    target = {"i": np.int64, "u": np.uint64, "f": np.float64}[kind]
    domain = "truth value" if dtype.kind == "b" else "number"
    if plain:
        return KeyColumn(kind, _aligned(series.to_numpy(copy=False), target), None, None, domain)
    missing = _flags(series.isna())
    values = series.to_numpy(dtype=target, na_value=np.nan if kind == "f" else 0)
    return KeyColumn(kind, _aligned(values, target), None, missing, domain)


@dataclass(frozen=True)
class KeyTable:
    """Descriptors that keep their buffers alive for the length of a kernel call."""

    columns: Sequence[KeyColumn]
    rows: int
    views: ctypes.Array = field(init=False)

    def __post_init__(self):
        object.__setattr__(self, "views", (ColumnView * len(self.columns))(*(c.view() for c in self.columns)))


def named_columns(frame: pd.DataFrame, names: Sequence[str]) -> list[pd.Series]:
    if frame.columns.nlevels != 1 or not frame.columns.is_unique:
        raise UnsupportedColumn("The table has repeated or nested column names.")
    absent = [name for name in names if name not in frame.columns]
    if not names or absent or len(set(names)) != len(names):
        raise ValueError(f"expected distinct present columns, not {list(names)}")
    return [frame[name] for name in names]


def key_table(frame: pd.DataFrame, names: Sequence[str]) -> KeyTable:
    return KeyTable([key_column(series) for series in named_columns(frame, names)], len(frame))


def _checked(status):
    if status != 0:
        raise RuntimeError("invalid row operation buffers")


def row_order(frame: pd.DataFrame, by: Sequence[str], *, descending: Sequence[bool] | bool = False,
              missing_first: bool = False) -> np.ndarray:
    """Stable row positions ordered by every key. Equal keys keep their source order."""
    table = key_table(frame, by)
    flags = [descending] * len(by) if isinstance(descending, bool) else list(descending)
    if len(flags) != len(by):
        raise ValueError("expected one direction for each key")
    options = np.array([DESCENDING * bool(flag) | MISSING_FIRST * missing_first for flag in flags], dtype=np.uint8)
    positions = np.empty(table.rows, dtype=np.intp)
    _checked(native_library().arboris_data_row_order(
        table.views, options.ctypes.data, len(by), table.rows, positions.ctypes.data))
    return positions


def sort_rows(frame: pd.DataFrame, by: Sequence[str], *, descending: Sequence[bool] | bool = False,
              missing_first: bool = False) -> pd.DataFrame:
    """Reorder whole rows and renumber them from zero."""
    positions = row_order(frame, by, descending=descending, missing_first=missing_first)
    return frame.take(positions).reset_index(drop=True)


def row_groups(frame: pd.DataFrame, by: Sequence[str]) -> tuple[np.ndarray, np.ndarray]:
    """A group code for each row and the first row of each group, in order of first appearance."""
    table = key_table(frame, by)
    codes = np.empty(table.rows, dtype=np.intp)
    first = np.empty(table.rows, dtype=np.intp)
    groups = native_library().arboris_data_row_groups(
        table.views, len(by), table.rows, codes.ctypes.data, first.ctypes.data)
    if not 0 <= groups <= table.rows:
        raise RuntimeError("invalid row group buffers")
    return codes, first[:groups].copy()


def _loses_integers(series: pd.Series) -> bool:
    """Would a binary64 copy change any present integer?"""
    dtype = series.dtype
    if dtype.kind not in "iu" or isinstance(dtype, pd.CategoricalDtype) or dtype.itemsize < 8:
        return False
    missing = series.isna()
    values = pd.Series(series.to_numpy(dtype=f"{dtype.kind}8", na_value=0))
    return first_inexact_integer(values, missing) is not None


def _with_room_for_missing(series: pd.Series, kept: pd.Series | None = None) -> pd.Series:
    """The same values in a type that can also hold a missing one. No kept integer is rounded."""
    kind = series.dtype.kind if isinstance(series.dtype, np.dtype) else None
    if kind == "b":
        return series.astype(object)
    if kind in ("i", "u"):
        exact = {"i": "Int64", "u": "UInt64"}[kind]
        return series.astype(exact if _loses_integers(series if kept is None else kept) else np.float64)
    return series


def gather(series: pd.Series, positions: np.ndarray) -> pd.Series:
    """Take rows, with -1 as missing."""
    if (positions < 0).any():
        series = _with_room_for_missing(series, series.iloc[positions[positions >= 0]])
    values = series.to_numpy(copy=False) if isinstance(series.dtype, np.dtype) else series.array
    return pd.Series(pd.api.extensions.take(values, positions, allow_fill=True), copy=False)


def _repeated_rows(frame, keys, groups):
    repeated = len(frame) - groups
    if repeated:
        raise ValueError(f"{repeated} row(s) repeat a key of [{', '.join(keys)}]. Supply one row for each key.")


def _ranked_groups(frame, by):
    codes, first = row_groups(frame, by)
    order = row_order(frame[list(by)].take(first), by, missing_first=True)
    rank = np.empty(len(first), dtype=np.intp)
    rank[order] = np.arange(len(first))
    return rank[codes], first[order]


def long_to_wide(frame: pd.DataFrame, *, index: Sequence[str], columns: str, values: str) -> pd.DataFrame:
    """One row for each index key and one column for each label, both in value order with missing first."""
    keys = [*index, columns]
    held = named_columns(frame, [*keys, values])[-1]
    _, joint = row_groups(frame, keys)
    _repeated_rows(frame, keys, len(joint))
    row_rank, row_first = _ranked_groups(frame, index)
    column_rank, column_first = _ranked_groups(frame, [columns])
    order, offsets = group_slices(column_rank, len(column_first))
    if len(row_first) * len(column_first) != len(frame):
        held = _with_room_for_missing(held)
    cells = {}
    for label, (start, stop) in enumerate(zip(offsets, offsets[1:])):
        sources = order[start:stop]
        positions = np.full(len(row_first), -1, dtype=np.intp)
        positions[row_rank[sources]] = sources
        cells[label] = positions
    wide = pd.DataFrame({label: gather(held, positions) for label, positions in cells.items()},
                        index=range(len(row_first)))
    wide.columns = pd.Index(frame[columns].array.take(column_first), name=columns)
    for position, name in enumerate(index):
        wide.insert(position, name, frame[name].array.take(row_first))
    return wide


def wide_to_long(frame: pd.DataFrame, *, id_columns: Sequence[str], value_columns: Sequence[str],
                 var_name: str = "variable", value_name: str = "value") -> pd.DataFrame:
    """Stack value columns under their names, repeating the identifiers for each of them."""
    named_columns(frame, [*id_columns, *value_columns])
    parts = [frame[name] for name in value_columns]
    stacked = pd.concat(parts, ignore_index=True)
    if stacked.dtype.kind == "f":
        for part in parts:
            if _loses_integers(part):
                raise ValueError(f"Column {part.name} holds integers that the decimal column beside it cannot "
                                 "keep exactly. Convert it to text or reshape it separately.")
    rows = np.tile(np.arange(len(frame), dtype=np.intp), len(value_columns))
    result = pd.DataFrame({name: frame[name].array.take(rows) for name in id_columns})
    result[var_name] = pd.Index(value_columns).repeat(len(frame))
    result[value_name] = stacked
    return result


PLAIN_DOMAINS = ("number", "text", "truth value")
JOINS = {"inner": 0, "left": 1, "right": 2, "outer": 3}


def _shared_keys(left, right, keys):
    """Key descriptors of both tables, comparable value by value."""
    pairs = []
    for ours, theirs in zip(named_columns(left, keys), named_columns(right, keys)):
        if isinstance(ours.dtype, pd.CategoricalDtype) and ours.dtype == theirs.dtype:
            theirs = theirs.cat.set_categories(ours.cat.categories, ordered=ours.cat.ordered)
        described = key_column(ours), key_column(theirs)
        if described[0].domain != described[1].domain:
            raise UnsupportedColumn(f"Key {ours.name} has type {ours.dtype} in the first table and {theirs.dtype} "
                                    "in the second. Convert one of them first.")
        pairs.append(described)
    ours, theirs = zip(*pairs)
    return KeyTable(ours, len(left)), KeyTable(theirs, len(right))


def match_rows(left: pd.DataFrame, right: pd.DataFrame, keys: Sequence[str], how: str) -> tuple[np.ndarray, np.ndarray]:
    """Row pairs of a many-to-one merge, with -1 where a table has no row. Missing keys match each other."""
    if how not in JOINS:
        raise ValueError("expected a left, right, inner or outer merge")
    ours, theirs = _shared_keys(left, right, keys)
    options = np.array([MISSING_FIRST * (column.domain not in PLAIN_DOMAINS) for column in ours.columns], dtype=np.uint8)
    pairs = np.empty((2, ours.rows + theirs.rows), dtype=np.intp)
    summary = np.empty(2, dtype=np.uintp)
    _checked(native_library().arboris_data_match_rows(
        ours.views, theirs.views, options.ctypes.data, len(keys), ours.rows, theirs.rows, JOINS[how],
        pairs[0].ctypes.data, pairs[1].ctypes.data, summary.ctypes.data))
    count, repeated = map(int, summary)
    _repeated_rows(right, keys, len(right) - repeated)
    return pairs[0, :count].copy(), pairs[1, :count].copy()


def _merged_key(ours, theirs, left_rows, right_rows):
    if (left_rows >= 0).all():
        return gather(ours, left_rows)
    parts = [ours.iloc[left_rows[left_rows >= 0]], theirs.iloc[right_rows[left_rows < 0]]]
    joined = pd.concat([ours.iloc[:0], theirs.iloc[:0], *(part for part in parts if len(part))], ignore_index=True)
    if joined.dtype.kind == "f" and any(_loses_integers(part) for part in parts):
        raise ValueError(f"Key {ours.name} is a whole number in one table and a decimal in the other, and one "
                         "column cannot hold both exactly. Convert one of them first.")
    order = np.empty(len(joined), dtype=np.intp)
    order[np.concatenate([np.flatnonzero(left_rows >= 0), np.flatnonzero(left_rows < 0)])] = np.arange(len(joined))
    return gather(joined, order)


def merge_rows(left: pd.DataFrame, right: pd.DataFrame, *, keys: Sequence[str], how: str = "left",
               indicator: str | None = None, suffixes: tuple[str, str] = ("_left", "_right")) -> pd.DataFrame:
    """Many-to-one merge. A left or inner merge keeps the first table's order, a right merge the second's,
    and an outer merge sorts by key. Missing keys come first for time and category keys, otherwise last."""
    left_rows, right_rows = match_rows(left, right, keys, how)
    shared = (set(left.columns) & set(right.columns)) - set(keys)
    named = [(name if name not in shared else name + suffixes[0],
              _merged_key(left[name], right[name], left_rows, right_rows) if name in keys
              else gather(left[name], left_rows)) for name in left.columns]
    named += [(name if name not in shared else name + suffixes[1], gather(right[name], right_rows))
              for name in right.columns if name not in keys]
    if indicator is not None:
        source = np.where(left_rows < 0, 1, np.where(right_rows < 0, 0, 2))
        named.append((indicator, pd.Series(pd.Categorical.from_codes(source, ["left_only", "right_only", "both"]))))
    names = [name for name, _ in named]
    if len(set(names)) != len(names):
        raise ValueError(f"The merged table would repeat a column name: "
                         f"{', '.join(sorted({name for name in names if names.count(name) > 1}))}.")
    return pd.DataFrame(dict(named))


STATISTICS = {"sum": 0, "mean": 1, "median": 2, "std": 3}


def group_extremes(series: pd.Series, codes: np.ndarray, groups: int, *, largest: bool) -> np.ndarray:
    """The first row holding each group's smallest or largest value, or -1 for a group with none."""
    if isinstance(series.dtype, pd.CategoricalDtype) and not series.dtype.ordered:
        refuse(series, "its categories have no order, so no smallest or largest one exists")
    table = KeyTable([key_column(series)], len(series))
    positions = np.empty(groups, dtype=np.intp)
    _checked(native_library().arboris_data_group_extremes(
        table.views, table.rows, codes.ctypes.data, groups, largest, positions.ctypes.data))
    return positions


def group_statistic(series: pd.Series, codes: np.ndarray, groups: int, function: str) -> tuple[pd.Series, np.ndarray]:
    """A sum, mean, median or sample deviation of each group, with its number of present values."""
    column = key_column(series)
    if column.domain not in ("number", "truth value"):
        refuse(series, f"a {function} needs a numeric column")
    table = KeyTable([column], len(series))
    values, counts = np.empty(groups, dtype=np.uint64), np.empty(groups, dtype=np.intp)
    overflowed = native_library().arboris_data_group_statistic(
        table.views, table.rows, codes.ctypes.data, groups, STATISTICS[function], values.ctypes.data, counts.ctypes.data)
    if not 0 <= overflowed <= groups:
        raise RuntimeError("invalid group statistic buffers")
    if overflowed:
        raise ValueError(f"The sum of {series.name} exceeds a 64-bit integer in {overflowed} group(s). "
                         "Convert the column to decimal first.")
    whole = function == "sum" and column.kind != "f"
    result = values.view({"i": np.int64, "u": np.uint64}[column.kind] if whole else np.float64)
    source = getattr(series.dtype, "numpy_dtype", series.dtype)
    if whole and source.kind in "iu" and np.array_equal(result.astype(source), result):
        result = result.astype(source)
    if source.kind == "f":
        with np.errstate(over="ignore"):
            result = result.astype(source)
    if not isinstance(series.dtype, np.dtype):
        empty = counts < {"std": 2, "sum": 0}.get(function, 1)
        array = pd.array(np.where(empty, 0, result).astype(result.dtype), dtype=result.dtype.name.replace("f", "F")
                         .replace("i", "I", 1).replace("uI", "UI"))
        array[empty] = pd.NA
        return pd.Series(array), counts
    return pd.Series(result, copy=False), counts


def aggregate_rows(frame: pd.DataFrame, *, by: Sequence[str],
                   aggregations: Sequence[tuple[str, str, str]]) -> pd.DataFrame:
    """One row per group in order of first appearance. Each aggregation is (output, column, function)."""
    outputs = [output for output, _, _ in aggregations]
    if not outputs or len({*by, *outputs}) != len(by) + len(outputs):
        raise ValueError("expected aggregations whose output names differ from each other and from the keys")
    codes, first = row_groups(frame, by)
    result = {name: frame[name].array.take(first) for name in by}
    for output, name, function in aggregations:
        series, = named_columns(frame, [name])
        if function == "count":
            counts = np.bincount(codes[series.notna().to_numpy(dtype=bool)], minlength=len(first))
            result[output] = pd.array(counts, dtype="Int64") if hasattr(series.dtype, "numpy_dtype") else counts
        elif function in ("min", "max"):
            result[output] = gather(series, group_extremes(series, codes, len(first), largest=function == "max"))
        elif function in STATISTICS:
            result[output] = group_statistic(series, codes, len(first), function)[0]
        else:
            raise ValueError(f"unknown group function: {function}")
    return pd.DataFrame(result)


def kept_rows(frame: pd.DataFrame, by: Sequence[str], *, keep: str = "first") -> np.ndarray:
    """One row position for each distinct key, the first or the last, in row order."""
    if keep not in ("first", "last"):
        raise ValueError("keep must be first or last")
    codes, first = row_groups(frame, by)
    if keep == "first":
        return first
    rows = np.arange(len(frame), dtype=np.intp)
    last = np.empty(len(first), dtype=np.intp)
    last[codes] = rows
    return np.flatnonzero(last[codes] == rows)


def dedupe_rows(frame: pd.DataFrame, by: Sequence[str], *, keep: str = "first") -> pd.DataFrame:
    """Keep one whole row for each distinct key and renumber them from zero."""
    return frame.take(kept_rows(frame, by, keep=keep)).reset_index(drop=True)


CONDITIONS = {"eq": 0, "in": 0, "ne": 1, "not_in": 1, "gt": 2, "ge": 3, "lt": 4, "le": 5, "is_missing": 6, "not_missing": 7}
TICKS = {"s": 1, "ms": 10**3, "us": 10**6, "ns": 10**9}


def _not_comparable(series, value, reason=""):
    raise ValueError(f"Column {series.name} has type {series.dtype} and does not compare with {value!r}{reason}.")


def _time_operand(series, value):
    """The instant or duration in the column's own ticks, and whether it falls between two of them."""
    scalar = pd.Timedelta if series.dtype.kind == "m" else pd.Timestamp
    if not isinstance(value, (str, datetime, timedelta)):
        _not_comparable(series, value)
    try:
        moment = scalar(value)
        zone = getattr(series.dtype, "tz", None)
        if zone is not None and moment.tzinfo is None:
            moment = moment.tz_localize(zone)
    except (TypeError, ValueError) as exc:
        _not_comparable(series, value, f": {exc}")
    if moment is pd.NaT or (zone is None and getattr(moment, "tzinfo", None) is not None):
        _not_comparable(series, value)
    count = int(moment.asm8.astype(np.int64)) * TICKS[series.array.unit]
    ticks, rest = divmod(count, TICKS[moment.unit])
    return ticks, bool(rest)


def _number_operand(series, column, value):
    if not isinstance(value, (bool, int, float, np.bool_, np.integer, np.floating)) or value != value:
        _not_comparable(series, value)
    if isinstance(value, (float, np.floating)):
        return float(value)
    number = int(value)
    if -(2**63) <= number < 2**64:
        return number
    if column.kind != "f":
        return np.copysign(np.inf, number > 0 or -1)
    try:
        nearest = float(number)
    except OverflowError:
        nearest = None
    if nearest != number:
        _not_comparable(series, value, ", which no 64-bit number holds")
    return nearest


def _operand(series, column, value):
    """The value in the column's stored terms, or None if no row can hold it. The flag marks a value between two ticks."""
    if isinstance(series.dtype, pd.CategoricalDtype):
        levels = series.dtype.categories
        if isinstance(value, bool) != (levels.dtype.kind == "b"):
            return None, False
        position = int(levels.get_indexer([value])[0])
        return (position if position >= 0 else None), False
    if isinstance(column.domain, (np.dtype, pd.DatetimeTZDtype)):
        return _time_operand(series, value)
    if column.kind == "t":
        if not isinstance(value, str):
            _not_comparable(series, value)
        return value, False
    return _number_operand(series, column, value), False


def _operand_column(value):
    if isinstance(value, str):
        text = value.encode()
        return KeyColumn("t", np.frombuffer(text or b"\0", dtype=np.uint8), np.array([0, len(text)]), None, "text")
    kind = "f" if isinstance(value, float) else "u" if value >= 2**63 else "i"
    return KeyColumn(kind, np.array([value], dtype=f"{kind}8"), None, None, "number")


def _narrow(mask, column, operator, values=()):
    """Clear the rows that fail one condition, and say which values some row holds."""
    table = KeyTable([column], len(mask))
    operands = KeyTable([_operand_column(value) for value in values], 1)
    found = np.zeros(len(values), dtype=bool)
    _checked(native_library().arboris_data_narrow_rows(
        table.views, table.rows, CONDITIONS[operator], operands.views, len(values), mask.ctypes.data, found.ctypes.data))
    return found


def _apply_condition(mask, series, operator, value):
    column = key_column(series)
    if operator in ("is_missing", "not_missing"):
        _narrow(mask, column, operator)
        return
    if operator in ("eq", "ne", "in", "not_in"):
        values = [value] if operator in ("eq", "ne") else value
        if not isinstance(values, list) or not values:
            raise ValueError(f"{operator} on column {series.name} needs a non-empty list of values")
        operands = [_operand(series, column, item) for item in values]
        absent = [item for item, (operand, between) in zip(values, operands) if operand is None or between]
        if not absent:
            found = _narrow(mask, column, operator, [operand for operand, _ in operands])
            absent = [item for item, present in zip(values, found) if not present]
        if absent:
            raise ValueError(f"Column {series.name} has no value {', '.join(map(repr, absent))}, so this filter would "
                             "select nothing or leave every row in place.")
        return
    if isinstance(series.dtype, pd.CategoricalDtype) and not series.dtype.ordered:
        refuse(series, "its categories have no order, so no value lies above or below another")
    bounds = [(operator, value)]
    if operator == "between":
        if not isinstance(value, list) or len(value) != 2:
            raise ValueError(f"between on column {series.name} needs exactly two bounds")
        bounds = list(zip(("ge", "le"), value))
    limits = []
    for comparison, bound in bounds:
        operand, between = _operand(series, column, bound)
        if operand is None:
            _not_comparable(series, bound)
        limits.append(operand)
        _narrow(mask, column, {"ge": "gt", "lt": "le"}.get(comparison, comparison) if between else comparison, [operand])
    if limits[0] > limits[-1]:
        raise ValueError(f"between on column {series.name}: the lower bound exceeds the upper bound")


def matching_rows(frame: pd.DataFrame, conditions: Sequence[tuple[str, str, object]]) -> np.ndarray:
    """Positions of the rows that meet every condition. Each condition is (column, operator, value).

    A missing entry meets only is_missing. A value that no row holds is refused, because the
    filter would then select nothing or everything.
    """
    mask = np.ones(len(frame), dtype=bool)
    for name, operator, value in conditions:
        if operator not in CONDITIONS and operator != "between":
            raise ValueError(f"unknown filter operator: {operator}")
        series, = named_columns(frame, [name])
        _apply_condition(mask, series, operator, value)
    return np.flatnonzero(mask)


def filter_rows(frame: pd.DataFrame, conditions: Sequence[tuple[str, str, object]]) -> pd.DataFrame:
    """Keep the whole rows that meet every condition and renumber them from zero."""
    return frame.take(matching_rows(frame, conditions)).reset_index(drop=True)


def lagged(series: pd.Series, lag: int) -> pd.Series:
    """Each row's value from lag rows earlier, missing where there is none. No integer is rounded."""
    if lag < 1:
        raise ValueError("a lag counts at least one row")
    return gather(series if len(series) else _with_room_for_missing(series),
                  np.maximum(np.arange(len(series), dtype=np.intp) - lag, -1))


def difference(series: pd.Series, step: int) -> pd.Series:
    """Each row's value minus the one step rows earlier, missing where either is absent.

    Integers are subtracted exactly. The result keeps the present type and moves to Int64 only
    when that type cannot hold every difference.
    """
    if step < 1:
        raise ValueError("a difference spans at least one row")
    column = key_column(series)
    timed = isinstance(column.domain, (np.dtype, pd.DatetimeTZDtype))
    if column.domain != "number" and not timed:
        refuse(series, "a difference needs a numeric or time column")
    table = KeyTable([column], len(series))
    values, missing = np.empty(len(series), dtype=np.int64), np.empty(len(series), dtype=bool)
    overflowed = native_library().arboris_data_differences(
        table.views, table.rows, step, values.ctypes.data, missing.ctypes.data)
    if not 0 <= overflowed <= table.rows:
        raise RuntimeError("invalid difference buffers")
    if overflowed:
        raise ValueError(f"{overflowed} difference(s) of {series.name} exceed a signed 64-bit integer. "
                         "Convert the column to decimal first.")
    if timed:
        values[missing] = np.iinfo(np.int64).min
        return pd.Series(values.view(f"m8[{series.array.unit}]"), copy=False)
    plain, source = isinstance(series.dtype, np.dtype), getattr(series.dtype, "numpy_dtype", series.dtype)
    if column.kind == "f":
        with np.errstate(over="ignore"):
            result = values.view(np.float64).astype(source)
        result[missing] = np.nan
        return pd.Series(result, copy=False) if plain else pd.Series(pd.arrays.FloatingArray(result, missing))
    if plain:
        exact = pd.Series(values, copy=False)
        if first_inexact_integer(exact, pd.Series(missing, copy=False)) is None:
            result = values.astype(np.float32 if source in (np.int8, np.int16) else np.float64)
            result[missing] = np.nan
            return pd.Series(result, copy=False)
    elif np.array_equal(values.astype(source), values) and (source.kind == "i" or values.min(initial=0) >= 0):
        values = values.astype(source)
    return pd.Series(pd.arrays.IntegerArray(values, missing))


def add_lags(frame: pd.DataFrame, columns: Sequence[str], lags: Sequence[int], *, step: int = 0) -> pd.DataFrame:
    """Append column_lagN for each column and lag, of the differences over step rows when step is given."""
    names = [f"{column}_lag{lag}" for column in columns for lag in lags]
    if not names or len({*names, *frame.columns}) != len(names) + len(frame.columns):
        raise ValueError(f"expected new and distinct lag columns, not {names}")
    result = frame.copy(deep=False)
    for series in named_columns(frame, columns):
        base = difference(series, step) if step else series
        for lag in lags:
            result[f"{series.name}_lag{lag}"] = lagged(base, lag).to_numpy() if isinstance(base.dtype, np.dtype) \
                else lagged(base, lag).array
    return result


def group_modes(series: pd.Series, codes: np.ndarray, groups: int) -> np.ndarray:
    """The first row holding each group's most frequent value, the smallest among ties, or -1."""
    table = KeyTable([key_column(series)], len(series))
    positions = np.empty(groups, dtype=np.intp)
    _checked(native_library().arboris_data_group_modes(
        table.views, table.rows, codes.ctypes.data, groups, positions.ctypes.data))
    return positions


def fill_missing(frame: pd.DataFrame, column: str, strategy: str, *, by: Sequence[str] = ()) -> pd.Series:
    """Replace missing entries by the mean, median or mode of the column or of each group."""
    if strategy not in ("mean", "median", "mode"):
        raise ValueError("the fill strategy must be mean, median or mode")
    series, = named_columns(frame, [column])
    if column in by:
        raise ValueError(f"Column {column} defines the groups, so it cannot be filled from them.")
    for key in named_columns(frame, by) if by else ():
        if absent := int(key.isna().sum()):
            raise ValueError(f"{absent} missing group keys in {key.name}. Resolve the key first.")
    codes, first = row_groups(frame, by) if by else (np.zeros(len(frame), dtype=np.intp), np.zeros(min(1, len(frame))))
    missing = series.isna().to_numpy(dtype=bool)
    empty = len(first) - np.count_nonzero(np.bincount(codes[~missing], minlength=len(first)))
    if empty or not len(first):
        raise ValueError(f"No value of {column} is present in {empty} group(s), so no {strategy} exists there.")
    if strategy == "mode":
        rows = np.arange(len(frame), dtype=np.intp)
        return gather(series, np.where(missing, group_modes(series, codes, len(first))[codes], rows))
    if key_column(series).domain != "number":
        refuse(series, f"a {strategy} needs a numeric column")
    fills = group_statistic(series, codes, len(first), strategy)[0].to_numpy(dtype=np.float64)
    if np.isnan(fills).any():
        raise ValueError(f"The {strategy} of {column} is undefined, because it holds infinite values of both signs.")
    if not missing.any():
        return series.reset_index(drop=True)
    target = series.dtype
    if target.kind in "iu":
        if _loses_integers(series):
            raise ValueError(f"Column {column} holds integers beyond 2**53, which a {strategy} would round. "
                             "Convert the column to decimal first, or fill with the mode.")
        if by or (fills != np.floor(fills)).any():
            target = pd.Float64Dtype()
    values = series.to_numpy(dtype=np.float64, na_value=np.nan)
    return pd.Series(np.where(missing, fills[codes], values)).astype(target)


def _origin_condition(series, column, origin):
    """One recode source as filter steps. None means that no value of this column can match."""
    if isinstance(origin, tuple):
        if column.domain != "number":
            refuse(series, "a recode range needs a numeric column")
        return [("ge", origin[0]), ("le", origin[1])]
    if column.domain == "number":
        return [("eq", origin)]
    if column.kind == "t":
        return [("eq", str(origin))]
    names = ["False", "True"] if column.domain == "truth value" else [str(level) for level in series.dtype.categories]
    return [("eq", names.index(str(origin)))] if str(origin) in names else None


def rule_numbers(series: pd.Series, origins: Sequence) -> np.ndarray:
    """The number of the first rule each row meets, from one, or zero for a row that meets none.

    An origin is a value, a closed (low, high) range, "missing", or "else" for any present value.
    """
    column = key_column(series)
    if isinstance(column.domain, (np.dtype, pd.DatetimeTZDtype)):
        refuse(series, "a recode needs numbers, text, truth values or categories")
    numbers, open_rows = np.zeros(len(series), dtype=np.intp), np.ones(len(series), dtype=bool)
    for number, origin in enumerate(origins, 1):
        matched = open_rows.copy()
        if origin in ("missing", "else"):
            _narrow(matched, column, "is_missing" if origin == "missing" else "not_missing")
        else:
            steps = _origin_condition(series, column, origin)
            if steps is None:
                continue
            for operator, value in steps:
                _narrow(matched, column, operator, [_number_operand(series, column, value) if column.kind != "t" else value])
        numbers[matched] = number
        open_rows &= ~matched
    return numbers


def _read_as_numbers(values: pd.Series) -> pd.Series | None:
    """Labels or copied text as numbers, or None when one is no number or is a code such as 007."""
    numbers = pd.to_numeric(values, errors="coerce")
    return numbers if numbers.notna().sum() == values.notna().sum() and not holds_codes(values) else None


def finite_number(value):
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def valid_range(low, high):
    return finite_number(low) and finite_number(high) and low <= high


def recode_label(value):
    """An explicitly typed integer arrives as digits since browsers round long JSON numbers."""
    if not isinstance(value, Mapping):
        return value
    digits = value.get("integer")
    if set(value) == {"integer"} and isinstance(digits, str) and re.fullmatch(r"-?(?:0|[1-9][0-9]{0,19})", digits):
        number = int(digits)
        if -(2**63) <= number < 2**64:
            return number
    raise ValueError("Use a 64-bit integer label without padding, or keep the code as text.")


def recorded_column_type(series: pd.Series) -> str:
    """A nullable logical column can arrive from a CSV as objects with missing entries."""
    if pd.api.types.is_object_dtype(series.dtype) and pd.api.types.infer_dtype(series, skipna=True) == "boolean":
        return "boolean"
    return str(series.dtype)


def truth_origin(value):
    """Match both the displayed JSON spelling and the spelling in a logical column."""
    if isinstance(value, str) and value.lower() in ("true", "false"):
        return value.capitalize()
    return value


def recode_origins(series, origins):
    if recorded_column_type(series) in ("bool", "boolean"):
        return [truth_origin(value) for value in origins]
    return [exact_target(series, value) for value in origins]


def recode_source_type(source: str):
    """Recover the domain of a recorded column without reading values from a different run."""
    if source in ("string", "str", "category", "object"):
        return "text"
    if source in ("bool", "boolean"):
        return "truth"
    if re.fullmatch(r"(?i)(?:u?int|float)(?:8|16|32|64)", source):
        return pd.api.types.pandas_dtype(source)
    raise TypeError(source)


def inward_bounds(dtype, low, high):
    """Move a bound between two ticks inward, so out-of-range values cannot enter by rounding."""
    if pd.api.types.is_integer_dtype(dtype):
        limits = np.iinfo(getattr(dtype, "numpy_dtype", dtype))
        low, high = max(int(limits.min), math.ceil(low)), min(int(limits.max), math.floor(high))
    else:
        low = float(low) if float(low) >= low else math.nextafter(float(low), math.inf)
        high = float(high) if float(high) <= high else math.nextafter(float(high), -math.inf)
    return low, high


def closed_interval(source, low, high):
    low, high = inward_bounds(source.dtype, low, high)
    if low > high:
        return pd.Series(False, index=source.index)
    if pd.api.types.is_float_dtype(source.dtype) and source.dtype.itemsize < 8:
        source = source.astype("float64")
    return source.between(low, high)


def _unsafe_integer(value):
    if not isinstance(value, (int, np.integer)):
        return False
    number = int(value)
    return not -(2**63) <= number < 2**64 or is_wide(number)


def _copied_types(copied):
    """A mixed object column can contain actual integers and truth values alongside text."""
    if copied.empty:
        return False, False
    if pd.api.types.is_bool_dtype(copied.dtype):
        return True, False
    if pd.api.types.is_integer_dtype(copied.dtype):
        return False, holds_wide_integer(copied) or is_wide(int(copied.max()))
    if pd.api.types.is_object_dtype(copied.dtype) or isinstance(copied.dtype, pd.CategoricalDtype):
        return (any(isinstance(v, (bool, np.bool_)) for v in copied.array),
                any(map(_unsafe_integer, copied.array)))
    return False, False


def recode_result(source, numbers, targets, output):
    """Choose one type for used labels and copied values, preserving missing entries by position."""
    labels = np.array([None, *targets], dtype=object)
    used = labels[np.bincount(numbers, minlength=len(labels)) > 0]
    values = labels[numbers]
    requested = values == "copy"
    copied = requested & source.notna().to_numpy(dtype=bool)
    originals = source.iloc[copied]
    values[requested] = None
    values[copied] = originals.to_numpy(dtype=object, copy=False)
    result = pd.Series(values, dtype=object)
    truth, wide = _copied_types(originals)
    converted = None if truth or holds_codes(result) else numbers_from_text(result)
    if converted is None or converted.notna().sum() != result.notna().sum():
        if len(originals) and pd.api.types.is_numeric_dtype(source.dtype):
            result.iloc[copied] = originals.astype("string").array
        return result.astype("string").set_axis(source.index)
    required = wide or any(map(_unsafe_integer, used))
    if required or any(type(value) is int and abs(value) > 2**53 for value in used):
        exact = exact_whole_text(result.astype("string"))
        if exact is not None:
            converted = exact
        elif required:
            if result.dropna().astype("string").str.fullmatch(r"\s*[+-]?\d+\s*").all():
                cause = f"{source.name} and its labels do not fit a common 64-bit integer type"
            else:
                detail = ("a label beyond 2**53 would be rounded" if any(map(is_wide, used))
                          else "copied values would be rounded next to decimal labels")
                cause = f"{output} would mix decimals with integers of {source.name} that a decimal cannot hold ({detail})"
            raise ValueError(f"recode: {cause}. Use compatible whole numbers or convert the codes to text first.")
    elif pd.api.types.is_numeric_dtype(source.dtype) and len(originals) and any(
            isinstance(v, str) and v != "copy" for v in used):
        converted = converted.astype("float64")
    return converted.set_axis(source.index)


def recode_column(series: pd.Series, rules: Sequence[tuple], *, version=2) -> pd.Series:
    """Map values and closed ranges to labels. Each rule is (origin, target) and the first match wins.

    A target is a number, text, None for missing, or "copy". A missing entry stays missing unless
    a rule names it. A present value that no rule covers is refused. A result that reads as numbers
    is numeric, unless a text in it is a code such as 007.
    """
    if type(version) is not int or version not in (1, 2):
        raise ValueError(f"Unknown recode version {version!r}.")
    if version == 2:
        if not rules:
            refuse(series, "provide at least one recode rule")
        rules = [(key, recode_label(target)) for key, target in rules]
        for index, (origin, target) in enumerate(rules):
            if origin == "else" and index + 1 != len(rules):
                refuse(series, "the else rule must come last")
            if isinstance(origin, tuple):
                if len(origin) != 2 or not valid_range(*origin):
                    refuse(series, "a recode range needs finite numbers with low <= high")
            elif not (isinstance(origin, str) and origin or finite_number(origin)):
                refuse(series, "use a finite number, text or the missing rule")
            if target is not None and not (isinstance(target, str) and target or finite_number(target)):
                refuse(series, "use a finite number, text or a missing label")
    matcher = series.astype("string") if version == 2 and pd.api.types.is_object_dtype(series.dtype) else series
    origins = [origin for origin, _ in rules]
    numbers = rule_numbers(matcher, origins if version == 1 else recode_origins(series, origins))
    uncovered = np.flatnonzero((numbers == 0) & series.notna().to_numpy(dtype=bool))
    if len(uncovered):
        examples = ", ".join(map(str, series.iloc[uncovered].drop_duplicates().head(5)))
        raise ValueError(f"{len(uncovered)} value(s) of {series.name} match no rule (e.g. {examples}). "
                         "Add rules for them, or an else rule that says what they become.")
    if version == 2:
        return recode_result(series, numbers, [target for _, target in rules], "the output")
    column = key_column(series)
    used = [number for number in np.unique(numbers) if number]
    labels = {number: rules[number - 1][1] for number in used if rules[number - 1][1] not in (None, "copy")}
    copied = np.isin(numbers, [number for number in used if rules[number - 1][1] == "copy"])
    copied &= series.notna().to_numpy(dtype=bool)
    if copied.any() and column.domain == "truth value":
        refuse(series, "copied truth values have no number or text of their own")
    figures = _read_as_numbers(pd.Series(list(labels.values()), dtype=object))
    source = None
    if copied.any() and figures is not None:
        source = (pd.Series(column.values[copied]) if column.domain == "number"
                  else _read_as_numbers(series[copied].astype("string").astype(object)))
    numeric = figures is not None and (source is not None or not copied.any())
    if numeric and figures.dtype.kind == "f" and any(map(is_wide, labels.values())):
        refuse(series, "a label beyond 2**53 would be rounded next to decimal labels")
    pool = figures if numeric else pd.Series([str(label) for label in labels.values()], dtype="string")
    slots = np.full(len(rules) + 1, -1, dtype=np.intp)
    slots[list(labels)] = np.arange(len(labels))
    positions = slots[numbers]
    if copied.any():
        source = source if numeric else series[copied].astype("string")
        if numeric and len(pool) and pool.dtype.kind != source.dtype.kind and any(map(_loses_integers, (pool, source))):
            refuse(series, "its integers beyond 2**53 would be rounded next to decimal labels")
        pool = pd.concat([pool, source], ignore_index=True) if len(pool) else source.reset_index(drop=True)
        positions[copied] = len(labels) + np.arange(len(source))
    return gather(pool, positions)

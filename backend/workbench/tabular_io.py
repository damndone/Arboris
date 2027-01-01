"""One place that reads and writes tabular files, including SPSS and Stata.

Readers across the Workbench (ingestion, data operations, Notebook) dispatch on
the file suffix. They all go through ``read_table`` so a format is added once.

SPSS (.sav/.zsav) and Stata (.dta) carry variable metadata. It is translated
to and from the run ``labels`` vocabulary (variable_labels, value_labels,
measurement_level, user_missing_values), so an imported file's labels become
ordinary declared labels: visible, editable, persisted with the run. SPSS
user-missing codes are read as their raw values and declared, so the run's
missing-value stage converts them and records how many it converted. Stata's
extended missing values (.a-.z) are missing by definition and read as missing.

``read_table`` also reads snapshots the Workbench wrote, whose Parquet files restore
the exact pandas frame. A Parquet file from elsewhere, and a SQLite database, carry
types an analysis has no use for: ``read_upload`` gives them the plain types a CSV
would, except that text stays text and dates are dates, and refuses by name a column
whose values would change. pyarrow and sqlite3 do the reading in C++ and C.

Writing reports every piece of metadata the target format cannot hold instead
of dropping it silently; where dropping it would change meaning (a declared
missing code with no native representation), the code is written as missing.
"""

from __future__ import annotations

import functools
import io
import mmap
import os
import stat
import re
import zipfile
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any, BinaryIO, Iterator, Mapping

import numpy as np
import pandas as pd

from .column_types import DECIMAL_INTEGERS, LOSSY, version_in_force
from .export_writers import write_csv as write_csv_natively
from .export_writers import write_dta as write_dta_natively
from .user_missing import code_mask

STATISTICAL_FORMATS: dict[str, str] = {".sav": "sav", ".zsav": "zsav", ".dta": "dta"}
PARQUET_SUFFIXES = frozenset({".parquet", ".pq"})
DATABASE_SUFFIXES = frozenset({".sqlite", ".sqlite3", ".db"})
WORKBOOK_SUFFIXES = frozenset({".xlsx", ".xls"})
MULTI_TABLE_SUFFIXES = WORKBOOK_SUFFIXES | DATABASE_SUFFIXES
TYPED_SUFFIXES = PARQUET_SUFFIXES | DATABASE_SUFFIXES
TABULAR_SUFFIXES = frozenset({".csv", *MULTI_TABLE_SUFFIXES, *PARQUET_SUFFIXES, *STATISTICAL_FORMATS})

MAX_PARQUET_UNCOMPRESSED_BYTES = 4 * 1024**3
_BATCH_ROWS = 65_536
_COLUMNS_PER_SCAN = 400
_SQLITE_HEADER = b"SQLite format 3\x00"

_SCAN_BYTES = 1 << 18
_EXACT = {"float_precision": "round_trip", "low_memory": False}
_PADDED_CELLS = 50_000_000
_SEPARATES = np.isin(np.arange(256), list(b',"\r\n'))
_PADDED_FIELD = re.compile(rb'[,\n" ]0[0-9]+[ \t]*"?(?=[,\r\n]|\Z)')
_PADDED_CELL = re.compile(rb"<(?:\w+:)?t(?:\s[^>]*)?>\s*0\d+\s*</")

_SPSS_MEASURES = {"nominal", "ordinal", "scale"}
_SPSS_MAX_DISCRETE_MISSING = 3
_VALID_NAME = re.compile(r"^[^\W\d]\w*$")


class StatisticalFileError(ValueError):
    """An SPSS/Stata file that cannot be read or written as requested."""


@functools.cache
def _pyreadstat() -> Any:
    try:
        import pyreadstat
    except ImportError as exc:  # pragma: no cover - declared dependency
        raise StatisticalFileError(
            "Reading SPSS/Stata files needs the pyreadstat package."
        ) from exc
    return pyreadstat


def statistical_format(path: Path | str, suffix: str | None = None) -> str | None:
    return STATISTICAL_FORMATS.get((suffix or Path(path).suffix).lower())


# ---------------------------------------------------------------- reading


def _read_native(path: Path | BinaryIO, fmt: str, **kwargs: Any) -> tuple[pd.DataFrame, Any]:
    module = _pyreadstat()
    source = str(path) if isinstance(path, (str, Path)) else path
    try:
        if fmt == "dta":
            return module.read_dta(source, **kwargs)
        return module.read_sav(source, user_missing=True, **kwargs)
    except Exception as exc:
        name = type(exc).__name__
        if name in {"ReadstatError", "PyreadstatError"} or isinstance(exc, (OSError, UnicodeError)):
            raise StatisticalFileError(
                f"{getattr(path, 'name', 'Verified source')} is not a readable {fmt.upper()} file ({exc})."
            ) from exc
        raise


def _restore_numeric_columns(frame: pd.DataFrame, *, stata_meta: Any = None) -> pd.DataFrame:
    """Give integer columns with missing values back their numeric dtype.

    pyreadstat returns a Stata integer column that has missing values as
    ``object`` holding Python ints and NaN. Downstream that reads as text, so
    a numeric variable would be treated as categorical or dropped.
    """

    for column in frame.columns:
        series = frame[column]
        if series.dtype != object:
            continue
        values = series.dropna()
        if values.empty and stata_meta is not None:
            storage = stata_meta.readstat_variable_types.get(column)
            display = stata_meta.original_variable_types.get(column) or ""
            if storage in {"int8", "int16", "int32"} and re.match(r"%[-~]?\d", display):
                frame[column] = pd.to_numeric(series)
        elif len(values) and all(
            isinstance(value, (int, float)) and not isinstance(value, bool) for value in values
        ):
            frame[column] = pd.to_numeric(series)
    return frame


def read_statistical(
    path: Path | BinaryIO, fmt: str, *, nrows: int | None = None, usecols: list[str] | None = None
) -> pd.DataFrame:
    kwargs: dict[str, Any] = {"apply_value_formats": False}
    if nrows is not None:
        if nrows == 0:
            frame, _meta = _read_native(path, fmt, metadataonly=True, usecols=usecols)
            return frame
        kwargs["row_limit"] = nrows
    if usecols is not None:
        kwargs["usecols"] = list(usecols)
    frame, _meta = _read_native(path, fmt, **kwargs)
    return _restore_numeric_columns(frame)


def _key(value: object) -> str:
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _number(value: float) -> int | float:
    return int(value) if float(value).is_integer() else float(value)


def read_statistical_labels(path: Path, fmt: str) -> dict[str, Any]:
    """The file's metadata, expressed as run ``labels``."""

    _frame, meta = _read_native(path, fmt, metadataonly=True)
    return _statistical_labels(meta, fmt)


def read_statistical_columns_with_labels(
    path: BinaryIO, fmt: str, usecols: list[str], *, labels: dict[str, Any] | None = None
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Read projected raw columns and their declarations in the same decoder pass."""
    frame, meta = _read_native(path, fmt, apply_value_formats=False, usecols=usecols)
    frame = _restore_numeric_columns(frame, stata_meta=meta if fmt == "dta" else None)
    return frame, _statistical_labels(meta, fmt) if labels is None else labels


def _statistical_labels(meta: Any, fmt: str) -> dict[str, Any]:
    labels: dict[str, Any] = {}
    variable_labels = {
        str(column): str(label)
        for column, label in (meta.column_names_to_labels or {}).items()
        if isinstance(label, str) and label.strip()
    }
    if variable_labels:
        labels["variable_labels"] = variable_labels
    value_labels = {
        str(column): {_key(value): str(label) for value, label in mapping.items() if str(label).strip()}
        for column, mapping in (meta.variable_value_labels or {}).items()
        if mapping
    }
    value_labels = {column: mapping for column, mapping in value_labels.items() if mapping}
    if value_labels:
        labels["value_labels"] = value_labels
    if fmt != "dta":
        levels = {
            str(column): str(measure)
            for column, measure in (meta.variable_measure or {}).items()
            if measure in _SPSS_MEASURES
        }
        if levels:
            labels["measurement_level"] = levels
        missing: dict[str, list[Any]] = {}
        for column, ranges in (meta.missing_ranges or {}).items():
            codes: list[Any] = []
            for item in ranges or ():
                low, high = item.get("lo"), item.get("hi")
                if isinstance(low, str) or isinstance(high, str):
                    if low == high and low:
                        codes.append(str(low))
                    continue
                if low is None or high is None:
                    continue
                if low == high:
                    codes.append(_number(low))
                else:
                    codes.append({"low": _number(low), "high": _number(high)})
            if codes:
                # SPSS stores the range first; list discrete codes first, as
                # people declare them.
                missing[str(column)] = [c for c in codes if not isinstance(c, dict)] + [
                    c for c in codes if isinstance(c, dict)
                ]
        if missing:
            labels["user_missing_values"] = missing
    return labels


def statistical_row_count(path: Path, fmt: str) -> int:
    _frame, meta = _read_native(Path(path), fmt, metadataonly=True)
    return int(meta.number_rows or 0)


def read_table(
    path: Path | BinaryIO,
    *,
    suffix: str | None = None,
    nrows: int | None = None,
    usecols: list[str] | None = None,
    sheet_name: str | None = None,
    column_dtypes: Mapping[str, str] | None = None,
) -> pd.DataFrame:
    """Read any supported tabular file. ``nrows=0`` reads the header only."""

    if not hasattr(path, 'read'):
        path = Path(path)
    normalized = (suffix or getattr(path, 'suffix', '')).lower()
    fmt = STATISTICAL_FORMATS.get(normalized)
    if fmt is not None:
        return read_statistical(path, fmt, nrows=nrows, usecols=usecols)
    if normalized == ".csv":
        return read_csv(path, nrows=nrows, usecols=usecols, dtype=column_dtypes or None)[0]
    if normalized in {".parquet", ".pq"}:
        frame = pd.read_parquet(path, columns=usecols)
        return frame if nrows is None else frame.iloc[:nrows]
    if normalized in {".xlsx", ".xls"}:
        return pd.read_excel(path, sheet_name=sheet_name or 0, nrows=nrows, usecols=usecols, dtype=column_dtypes or None)
    if normalized in DATABASE_SUFFIXES:
        return read_upload(path, suffix=normalized, nrows=nrows, usecols=usecols, sheet_name=sheet_name)
    raise ValueError(f"unsupported file type: {normalized or '<none>'}")


class _WiderRow(ValueError):
    """A later row holds more values than the first ones."""

    def __init__(self, values: int) -> None:
        super().__init__(f"A row holds {values} values.")
        self.values = values


def _plain_csv(source, limit):
    """Read only complete, unambiguous rectangles. Defer all other files to the full reader."""
    from .data_v2.bitmaps import library

    if limit is not None and (type(limit) is not int or limit < 1):
        return None
    if not isinstance(source, (str, Path)) and type(source) not in (io.BytesIO, io.BufferedReader):
        return None
    if isinstance(source, (str, Path)) and Path(source).suffix.lower() != ".csv":
        return None
    lib = library()
    if lib is None:
        return None
    with _bytes_of(source) as content:
        end = content.find(b"\n", 0, _SCAN_BYTES)
        if end < 1 or end + 1 == len(content) or len(content) > np.iinfo(np.uint32).max:
            return None
        header = content[:end].removesuffix(b"\r")
        if not header.removeprefix(b"\xef\xbb\xbf").strip() or any(ch in header for ch in (b"\r", b'"', b"\0")):
            return None
        rows = _count(content, b"\n") - int(content[-1] == 10)
        width = header.count(b",") + 1
        if (not rows or not width or (limit is not None and rows > limit)
                or rows * width > _PADDED_CELLS or 2 * rows * width > len(content) - end):
            return None
        names = _parsed_csv(io.BytesIO(header + b"\n"), nrows=0).columns
        if len(names) != width or not names.is_unique:
            return None
        numbers = np.zeros((width, rows), dtype=np.float64)
        kinds = np.zeros(width, dtype=np.uint8)
        labels = np.zeros((width, min(rows, 64), 2), dtype=np.uint32)
        data = np.frombuffer(content, dtype=np.uint8, offset=end+1)
        try:
            ok = lib.arboris_data_csv_numbers(data.ctypes.data, data.size, rows, width, numbers.ctypes.data,
                                              kinds.ctypes.data, labels.ctypes.data, labels.shape[1])
        finally:
            del data
        if ok != 1:
            return None
        columns = {}
        for name, kind, values, positions in zip(names, kinds, numbers, labels, strict=True):
            if kind < 2:
                columns[name] = values if kind else values.astype(np.int64)
            else:
                words = []
                for offset, size in positions[:int(kind)-1]:
                    start = end + 1 + int(offset)
                    word = content[start:start+int(size)].decode("ascii")
                    if word.lower() in {"false", "true", "na", "nan", "null", "none", "inf", "infinity"}:
                        return None
                    words.append(word)
                columns[name] = pd.Series(words).array.take(values.astype(np.intp))
        return pd.DataFrame(columns, copy=False)


def read_csv(source: Any, **options: Any) -> tuple[pd.DataFrame, int]:
    """The table under the rule in force, and how many blank values its widest row holds past the last named column.

    ``nrows=0`` needs only the header, which the rule does not change.
    """
    return _csv_frame(source, options, preserve_codes=False)


def _csv_frame(source, options, *, preserve_codes):
    if (version_in_force() >= DECIMAL_INTEGERS and not options.keys() - {"nrows", "dtype", "usecols"}
            and options.get("dtype") is None and options.get("usecols") is None):
        plain = _plain_csv(source, options.get("nrows"))
        if plain is not None:
            return plain, 0
    frame, blank = _checked_csv(source, **options)
    if preserve_codes:
        frame = keep_codes(frame, source, suffix=".csv", nrows=options.get("nrows"))
    return frame, blank


def _checked_csv(source, **options):
    if version_in_force() == LOSSY or options.get("nrows") == 0:
        return _parsed_csv(source, **options), 0
    _refuse_misread_line_endings(source)
    named, width = _first_widths(source)
    unchecked = options.get("usecols") is not None
    if unchecked:
        with _bytes_of(source) as content:
            unchecked = _may_hold_wider_row(content, named)
    if width == named and not unchecked:
        try:
            return _parsed_csv(source, **options, **_EXACT), 0
        except _WiderRow as wider:
            width = wider.values
    blank = _blank_past_header(source, named, width)
    if options.get("usecols") is None:
        options["usecols"] = list(range(named))
    return _parsed_csv(source, **options, **_EXACT, index_col=False), blank


def _parsed_csv(source: Any, **options: Any) -> pd.DataFrame:
    if hasattr(source, "seek"):
        source.seek(0)
    try:
        return pd.read_csv(source, **options)
    except pd.errors.ParserError as error:
        wider = re.search(r"Expected \d+ fields in line \d+, saw (\d+)", str(error))
        if version_in_force() == LOSSY or wider is None:
            raise
        raise _WiderRow(int(wider[1])) from error


def csv_options(source: Any) -> dict[str, Any]:
    """How pandas must read a CSV file that ``read_csv`` accepts. A code step passes these options.

    Each decimal becomes the nearest double, and all rows of a column decide its one type. pandas would take the first
    values of a row wider than the header as row labels, which moves every column, or stop at a later one; here the
    named columns keep their places and the values past them, all blank, are left out.
    """
    if version_in_force() == LOSSY:
        return {}
    _refuse_misread_line_endings(source)
    return {**_EXACT, "index_col": False, "usecols": list(range(_first_widths(source)[0]))}


def _first_widths(source: Any) -> tuple[int, int]:
    """How many columns the header names, and how many values the first row holds when that is more."""
    first = _parsed_csv(source, nrows=1, dtype="str")
    named = first.shape[1]
    return named, named if isinstance(first.index, pd.RangeIndex) else named + first.index.nlevels


def _blank_past_header(source: Any, named: int, width: int) -> int:
    """How many values the widest row holds past the last named column, as trailing commas leave. All must be blank."""
    with _bytes_of(source) as content:
        size, rows = len(content), max(_count(content, b"\n"), _count(content, b"\r"))
    while True:
        if (width - named) * rows > max(_PADDED_CELLS, size):
            raise ValueError(
                f"CSV_ROW_WIDER_THAN_HEADER: The header names {named} column{'s' * (named != 1)}, but a data row holds "
                f"{width} values. Remove the values or commas after the last column, then import the file again.")
        try:
            table = _parsed_csv(source, header=None, names=list(range(width)), index_col=False, dtype="str", low_memory=False)
            break
        except _WiderRow as wider:
            if wider.values <= width:
                raise
            width = wider.values
    filled = table.iloc[1:, named:].notna().any(axis=1)
    if filled.any():
        raise ValueError(
            f"CSV_ROW_WIDER_THAN_HEADER: The header names {named} column{'s' * (named != 1)}, but data row "
            f"{int(filled.to_numpy().argmax()) + 1} has a value after the last one, so values cannot be matched to "
            "columns. Name every column in the first line, put quotation marks around a value that contains a comma, or "
            "remove the extra value, then import the file again.")
    return width - named


def _may_hold_wider_row(content: Any, named: int) -> bool:
    """Whether a row could hold more values than the header names. pandas does not say so when it reads some columns.

    True also when a quotation mark stands inside a value, since the commas between values cannot be told apart then.
    """
    in_quotes, commas, before = 0, 0, ord("\n")
    values = np.frombuffer(content, dtype=np.uint8)
    for start in range(0, len(values), _SCAN_BYTES):
        block = values[start:start + _SCAN_BYTES]
        at = np.flatnonzero(_SEPARATES[block])
        marks = block[at]
        quotes = marks == ord('"')
        if in_quotes or quotes.any():
            open_after = (np.cumsum(quotes) + in_quotes) & 1
            opening = at[quotes & (open_after == 1)]
            if not _SEPARATES[np.where(opening > 0, block[opening - 1], before)].all():
                return True
            marks = marks[~quotes & (open_after == 0)]
            in_quotes = int(open_after[-1]) if len(at) else in_quotes
        ends = np.flatnonzero(marks != ord(","))
        in_rows = np.diff(ends, prepend=-1) - 1
        if len(ends):
            in_rows[0] += commas
            commas = 0
        commas += len(marks) - 1 - (ends[-1] if len(ends) else -1)
        if commas >= named or (len(ends) and in_rows.max() >= named):
            return True
        before = block[-1]
    return False


def _count(content: Any, byte: bytes) -> int:
    values = np.frombuffer(content, dtype=np.uint8)
    return sum(int(np.count_nonzero(values[start:start + _SCAN_BYTES] == ord(byte))) for start in range(0, len(values), _SCAN_BYTES))


def _refuse_misread_line_endings(source: Any) -> None:
    """Refuse a file that pandas would read into the wrong rows or columns without an error.

    After a carriage return that no line feed follows, pandas reads earlier rows again when the next line starts with
    a blank, and drops the first comma of a line that comes after an empty one.
    """
    with _bytes_of(source) as content:
        if not _has_lone_return(content) or _MISREAD_ENDING.search(content) is None:
            return
        if all(match[0].startswith(b'"') for match in _QUOTED_OR_MISREAD.finditer(content)):
            return
    raise ValueError(
        "CSV_LINE_ENDINGS: Some lines of this file end in a carriage return alone, as old Mac programs wrote them, and "
        "the line after one starts with a blank or an empty value. Its rows cannot be read reliably. Save the file with "
        "standard line endings, for example as CSV UTF-8 in Excel, then import it again.")


def _has_lone_return(content: Any) -> bool:
    if content.find(b"\r") < 0:
        return False
    values = np.frombuffer(content, dtype=np.uint8)
    for start in range(0, len(values), _SCAN_BYTES):
        returns = np.flatnonzero(values[start:start + _SCAN_BYTES] == ord("\r")) + start + 1
        if len(returns) and (returns[-1] == len(values) or (values[returns] != ord("\n")).any()):
            return True
    return False


def _literal_options(column, transposed):
    return ({"dtype": object if transposed else {column: object}, "keep_default_na": False, "na_values": [""]}
            if column else {})


def workbook_frame(excel, sheet, nrows, column=None, transposed=False, usecols=None):
    frame = pd.read_excel(excel, sheet_name=sheet, nrows=nrows, usecols=usecols,
                          **_literal_options(column, transposed))
    if not column or frame.empty:
        return frame
    if transposed:
        rows = np.flatnonzero(frame.iloc[:, 0].eq(column).fillna(False))
        if not len(rows):
            return frame
        i, j = rows[0], 1
        missing = frame.iloc[i, j:].isna()
    elif column in frame:
        i, j = 0, frame.columns.get_loc(column)
        missing = frame[column].isna()
    else:
        return frame
    if not missing.any():
        return frame
    if excel.engine == "openpyxl":
        cells = excel.book[sheet].iter_rows(min_row=i + 2, min_col=j + 1,
            max_row=i + 2 if transposed else len(frame) + 1, max_col=len(frame.columns) if transposed else j + 1)
        for r, row in enumerate(cells, i):
            for c, cell in enumerate(row, j):
                if cell.data_type == "e":
                    frame.iat[r, c] = str(cell.value)
    elif excel.engine == "xlrd":
        tab = excel.book.sheet_by_name(sheet)
        for pos in np.flatnonzero(missing):
            r, c = (i, j + pos) if transposed else (i + pos, j)
            if tab.cell_type(r + 1, c) == 5:
                frame.iat[r, c] = "#ERROR!"
    return frame


def restore_numeric(frame, column):
    if column and column in frame and frame.columns.is_unique:
        from .data_v2 import checked_numbers

        raw = frame[column]
        values = checked_numbers(raw)
        if raw.isna().equals(values.isna()) and not raw.astype("string").str.fullmatch(r"\s*0\d+\s*").any():
            frame[column] = values
    return frame


def read_upload(source: Path | BinaryIO, *, suffix: str | None = None, nrows: int | None = None,
                usecols: list[str] | None = None, sheet_name: str | None = None,
                literal_column: str | None = None, transposed: bool = False) -> pd.DataFrame:
    """Read an uploaded table of any supported format. ``nrows=0`` reads the header only."""

    kind = _kind(source, suffix)
    if kind in PARQUET_SUFFIXES:
        return _parquet_frame(source, nrows, usecols)
    if kind in DATABASE_SUFFIXES:
        return _database_frame(source, sheet_name, nrows, usecols)
    if kind == ".csv":
        options = _literal_options(literal_column, transposed) if literal_column else {}
        frame, _ = _csv_frame(source, dict(options, nrows=nrows, usecols=usecols), preserve_codes=True)
        return restore_numeric(frame, literal_column) if not transposed else frame
    if literal_column and kind in WORKBOOK_SUFFIXES:
        with pd.ExcelFile(source) as book:
            frame = workbook_frame(book, sheet_name or book.sheet_names[0], nrows, literal_column, transposed, usecols)
    else:
        frame = read_table(source, suffix=kind, nrows=nrows, usecols=usecols, sheet_name=sheet_name)
    if kind in STATISTICAL_FORMATS:
        return _whole_numbers_as_integers(frame)
    frame = keep_codes(frame, source, suffix=kind, nrows=nrows, sheet_name=sheet_name)
    return restore_numeric(frame, literal_column) if not transposed else frame


_LARGEST_EXACT_INTEGER = 2.0**53
_MISREAD = rb'\r(?!\n)(?:[\r\n]*[ \t]|[\r\n]+,)|(?:\A|[\r\n])[ \t]*\r(?!\n),'
_MISREAD_ENDING = re.compile(_MISREAD)
_QUOTED_OR_MISREAD = re.compile(rb'(?:(?<=[,\r\n])|\A)"(?:[^"]+|"")*"|' + _MISREAD)
_READ_AS_MISSING = b"9223372036854775808"
_WHOLE = r"\s*[+-]?\d+\s*"
_OVERFLOWS = r"\s*[+-]?\d{19,}\s*"
_NUMBER = r"\s*[+-]?(?:(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?|(?i:inf(?:inity)?))\s*"


def _whole_numbers_as_integers(frame: pd.DataFrame) -> pd.DataFrame:
    """Read a complete column of whole numbers as integers, as the CSV and Stata readers do.

    SPSS stores every number as a double, so an identifier such as 101 would arrive as 101.0.
    """
    if version_in_force() == LOSSY or not len(frame) or not frame.columns.is_unique:
        return frame
    whole = {}
    for name in frame.columns:
        values = frame[name]
        if values.dtype != "float64":
            continue
        numbers = values.to_numpy()
        if (np.abs(numbers) <= _LARGEST_EXACT_INTEGER).all() and (numbers == np.trunc(numbers)).all():
            whole[name] = values.astype("int64")
    return frame.assign(**whole) if whole else frame


def keep_codes(frame: pd.DataFrame, source: Any, *, suffix: str, nrows: int | None = None,
               sheet_name: str | None = None, workbook: Any = None) -> pd.DataFrame:
    """Give a column that writes a number with leading zeros, such as 00501, the text the file holds.

    Both parsers read such a value as 501. The whole file decides, so a preview of its first rows shows the
    type the analysis uses. A long whole number beside a blank keeps every digit too.
    """
    exact = _long_integers(frame, source, suffix, nrows)
    if exact:
        frame = frame.assign(**exact)
    codes = _codes(frame, source, suffix, sheet_name, workbook)
    if codes is None:
        return frame
    head = codes if nrows is None else codes.iloc[:nrows]
    return frame.assign(**{name: head[name].array for name in codes.columns})


def _long_integers(frame: pd.DataFrame, source: Any, suffix: str, nrows: int | None) -> dict[Any, pd.Series]:
    """The CSV columns whose whole numbers are too long for the type pandas gave them.

    Beside a blank such a column becomes decimals that round it, and the lowest 64-bit integer becomes missing, since
    pandas marks a blank with that value. When a number is beyond 64 bits and the others are negative, decimal, blank
    or text, pandas gives up on numbers and returns text in which a blank is no longer missing. When all are whole
    numbers it returns Python integers, and takes 1_000 for 1000 as Python source code does.
    """
    from .data_v2 import checked_numbers, decimal_integers, exact_whole_text, holds_wide_integer, needs_integer_contrasts

    if version_in_force() == LOSSY or suffix != ".csv" or not frame.columns.is_unique:
        return {}
    precise = version_in_force() >= DECIMAL_INTEGERS
    candidates = [name for name in frame if frame[name].dtype == "float64"
                  and (precise or _reads_as_whole_numbers(frame[name]))]
    lost = [name for name in candidates if frame[name].hasnans] if candidates and _holds(source, _READ_AS_MISSING) else []
    long = [name for name in candidates if name in lost or frame[name].abs().max() >= _LARGEST_EXACT_INTEGER]
    overflowed = [name for name in frame if _starts_with_number(frame[name]) and (
        frame[name].str.contains(r"[0-9]{16}|[eE][+-]?[0-9]+").any() if precise
        else frame[name].str.fullmatch(_OVERFLOWS).any())]
    integers = [name for name in frame.columns if frame[name].dtype == object and _reads_as_whole_numbers(frame[name])]
    integers = integers if integers and _holds(source, b"_") else []
    if not long and not overflowed and not integers:
        return {}
    text = _text_columns(source, suffix, [*long, *overflowed, *integers], None, nrows)
    if precise:
        read = {}
        for name in [*long, *overflowed, *integers]:
            tokens = text[name]
            present = tokens.dropna()
            whole = decimal_integers(tokens)
            if whole is not None:
                if needs_integer_contrasts(whole) or name in lost or name in overflowed:
                    read[name] = whole
            elif (not present.str.fullmatch(_NUMBER).all() or present.str.fullmatch(_WHOLE).all()
                  or checked_numbers(present).isna().any()):
                read[name] = tokens
            elif name in overflowed:
                read[name] = tokens.astype("float64")
        return read
    read = {name: exact_whole_text(text[name]) for name in long}
    read = {name: values for name, values in read.items() if values is not None
            and (holds_wide_integer(values) or values.isna().sum() != frame[name].isna().sum())}
    read |= {name: text[name] for name in integers if not text[name].dropna().str.fullmatch(_WHOLE).all()}
    for name in overflowed:
        present = text[name].dropna()
        if present.str.fullmatch(_WHOLE).all():
            whole = exact_whole_text(text[name])
            read[name] = text[name] if whole is None else whole
        else:
            read[name] = text[name].astype("float64") if present.str.fullmatch(_NUMBER).all() else text[name]
    return read


def _holds(source: Any, value: bytes) -> bool:
    with _bytes_of(source) as content:
        return content.find(value) >= 0


def _starts_with_number(series: pd.Series) -> bool:
    from .cleaning import MISSING_MARKERS

    if not isinstance(series.dtype, pd.StringDtype):
        return False
    first = next((value for value in series if isinstance(value, str) and value not in MISSING_MARKERS), "")
    return re.fullmatch(_NUMBER, first) is not None


def integer_columns(frame: pd.DataFrame, source: Any, *, suffix: str) -> dict[str, str]:
    """The type a reader must be told for each column that ``read_upload`` reads again as numbers."""
    return {str(name): str(values.dtype) for name, values in _long_integers(frame, source, suffix, None).items()
            if not isinstance(values.dtype, pd.StringDtype)}


def code_columns(frame: pd.DataFrame, source: Any, *, suffix: str, sheet_name: str | None = None) -> list[str]:
    """The columns a reader must be told to keep as text."""
    exact = _long_integers(frame, source, suffix, None)
    codes = _codes(frame.assign(**exact) if exact else frame, source, suffix, sheet_name, None)
    kept = [name for name, values in exact.items() if isinstance(values.dtype, pd.StringDtype)]
    return [str(name) for name in dict.fromkeys([*kept, *(() if codes is None else codes.columns)])]


def _codes(frame: pd.DataFrame, source: Any, suffix: str, sheet_name: str | None, workbook: Any) -> pd.DataFrame | None:
    if (version_in_force() == LOSSY or not len(frame) or not frame.columns.is_unique
            or not _holds_padded_number(source, suffix)):
        return None
    whole = [name for name in frame.columns if _reads_as_whole_numbers(frame[name])]
    if not whole:
        return None
    text = _text_columns(workbook or source, suffix, whole, sheet_name)
    padded = [name for name in whole if text[name].str.fullmatch(r"\s*0\d+\s*").eq(True).any()]
    return text[padded] if padded else None


def _reads_as_whole_numbers(series: pd.Series) -> bool:
    if series.dtype == object:
        present = series.dropna()
        return len(present) > 0 and all(type(value) is int for value in present)
    if pd.api.types.is_bool_dtype(series.dtype) or not pd.api.types.is_numeric_dtype(series.dtype):
        return False
    if pd.api.types.is_integer_dtype(series.dtype):
        return True
    present = series[series.notna()]
    return bool((present == present.round()).all())


def _text_columns(source: Any, suffix: str, names: list[Any], sheet_name: str | None,
                  nrows: int | None = None) -> pd.DataFrame:
    if suffix == ".csv":
        return _parsed_csv(source, **{**csv_options(source), "usecols": names}, dtype="str", nrows=nrows)
    if hasattr(source, "seek"):
        source.seek(0)
    return pd.read_excel(source, sheet_name=sheet_name or 0, usecols=names, dtype="str")


def _holds_padded_number(source: Any, suffix: str) -> bool:
    if suffix == ".csv":
        with _bytes_of(source) as content:
            start = _zero_before_digit(content)
            return start is not None and _PADDED_FIELD.search(content, start) is not None
    if suffix == ".xlsx":
        if hasattr(source, "seek"):
            source.seek(0)
        with zipfile.ZipFile(source) as archive:
            return any(_PADDED_CELL.search(archive.read(member)) for member in archive.namelist()
                       if member == "xl/sharedStrings.xml" or member.startswith("xl/worksheets/sheet"))
    return suffix == ".xls"


def _zero_before_digit(content: Any) -> int | None:
    """The first field that could be padded, found in bulk: a regular expression takes ten times as long."""
    values = np.frombuffer(content, dtype=np.uint8)
    for start in range(0, len(values) - 2, _SCAN_BYTES):
        block = values[start:start + _SCAN_BYTES + 2]
        before, zero, after = block[:-2], block[1:-1] == ord("0"), block[2:]
        zero &= after - ord("0") < 10
        zero &= (before == ord(",")) | (before == ord("\n")) | (before == ord('"')) | (before == ord(" "))
        if zero.any():
            return start + int(zero.argmax())
    return None


@contextmanager
def _bytes_of(source: Any) -> Iterator[Any]:
    if type(source) is io.BufferedReader and type(source.raw) is io.FileIO and version_in_force() >= DECIMAL_INTEGERS:
        info = os.fstat(source.fileno())
        if info.st_size and stat.S_ISREG(info.st_mode):
            with mmap.mmap(source.fileno(), 0, access=mmap.ACCESS_READ) as content:
                yield content
            source.seek(0, io.SEEK_END)
            return
    if hasattr(source, "seek"):
        source.seek(0)
        yield source.read()
        return
    path = Path(source)
    if not path.stat().st_size:
        yield b""
        return
    with path.open("rb") as handle, mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ) as content:
        yield content


def table_names(source: Path | BinaryIO, *, suffix: str | None = None) -> list[str]:
    """The worksheets or tables a file offers; empty for a format that holds one table."""

    kind = _kind(source, suffix)
    if kind in WORKBOOK_SUFFIXES:
        with pd.ExcelFile(source) as workbook:
            return [str(name) for name in workbook.sheet_names]
    if kind in DATABASE_SUFFIXES:
        with _database(source) as connection:
            return _tables(connection)
    return []


def upload_row_count(source: Path, *, sheet_name: str | None = None) -> int:
    """Count the rows of a Parquet file or a database table without reading their values."""

    if _kind(source, None) in PARQUET_SUFFIXES:
        return _parquet_file(source).metadata.num_rows
    with _database(source) as connection:
        return connection.execute(f"SELECT count(*) FROM {_quoted(_table(connection, sheet_name))}").fetchone()[0]


def script_frame(content: bytes, suffix: str, table: str | None) -> pd.DataFrame:
    """What the one-line pandas reader in an exported Python script returns for this file."""
    import io

    if suffix in PARQUET_SUFFIXES:
        return pd.read_parquet(io.BytesIO(content))
    with _database(io.BytesIO(content)) as connection:
        return pd.read_sql_query(f"SELECT * FROM {_quoted(_table(connection, table))} NOT INDEXED", connection)


def refuse_transpose(suffix: str) -> None:
    if suffix.lower() in TYPED_SUFFIXES:
        raise ValueError("Columns in a Parquet or SQLite file already have names and types, so they cannot be transposed.")


def _kind(source: Path | BinaryIO, suffix: str | None) -> str:
    return (suffix or getattr(source, "suffix", "")).lower()


def _refuse(column: str, reason: str):
    raise ValueError(f"Column {column!r} {reason}. Convert or remove that column in the file, then import it again.")


def _select(available: list[str], usecols: list[str] | None) -> list[str]:
    if missing := [name for name in usecols or () if name not in available]:
        raise ValueError(f"The file has no column named {', '.join(map(repr, missing))}.")
    return available if usecols is None else [name for name in available if name in set(usecols)]


def _plain(name: str, column: Any) -> Any:
    """Give an Arrow column the type a CSV would, or refuse it when a value would change."""
    import pyarrow as pa
    from pyarrow import types

    if types.is_dictionary(column.type):
        column = column.cast(column.type.value_type)
    kind = column.type
    if types.is_boolean(kind) or types.is_timestamp(kind):
        return column
    try:
        if types.is_integer(kind):
            return column.cast(pa.float64() if column.null_count else pa.int64())
        if types.is_floating(kind) or types.is_null(kind):
            return column.cast(pa.float64())
        if types.is_decimal(kind):
            return column.cast(pa.string()).cast(pa.float64())
        if types.is_date(kind):
            return column.cast(pa.timestamp("us"))
        if types.is_time(kind) or types.is_string(kind) or types.is_large_string(kind) or types.is_string_view(kind):
            return column.cast(pa.large_string())
    except pa.ArrowInvalid:
        _refuse(name, "holds whole numbers too large to keep exactly")
    _refuse(name, f"has the type {kind}, which a table of values cannot hold")


def _plain_frame(table: Any) -> pd.DataFrame:
    import pyarrow as pa

    names = table.column_names
    if repeated := {name for name in names if names.count(name) > 1}:
        raise ValueError(f"The file repeats the column name {', '.join(map(repr, sorted(repeated)))}.")
    columns = [_plain(name, column) for name, column in zip(names, table.columns, strict=True)]
    return pa.table(columns, names=names).to_pandas(ignore_metadata=True)


def _parquet_file(source: Path | BinaryIO) -> Any:
    import pyarrow as pa
    from pyarrow.parquet import ParquetFile

    try:
        file = ParquetFile(source)
    except (OSError, pa.ArrowException) as exc:
        raise ValueError(f"The Parquet file could not be read: {exc}") from exc
    groups = range(file.metadata.num_row_groups)
    if sum(file.metadata.row_group(group).total_byte_size for group in groups) > MAX_PARQUET_UNCOMPRESSED_BYTES:
        raise ValueError("The Parquet file expands beyond the size limit.")
    return file


def _parquet_frame(source: Path | BinaryIO, nrows: int | None, usecols: list[str] | None) -> pd.DataFrame:
    import pyarrow as pa

    file = _parquet_file(source)
    schema = file.schema_arrow
    names = _select(schema.names, usecols)
    schema = pa.schema([field for field in schema if field.name in set(names)])
    _plain_frame(schema.empty_table())
    wanted = file.metadata.num_rows if nrows is None else nrows
    batches, held = [], 0
    try:
        for batch in file.iter_batches(batch_size=min(_BATCH_ROWS, max(wanted, 1)), columns=names):
            if held >= wanted:
                break
            batches.append(batch.slice(0, wanted - held))
            held += batches[-1].num_rows
        return _plain_frame(pa.Table.from_batches(batches) if batches else schema.empty_table())
    except (OSError, pa.ArrowException) as exc:
        raise ValueError(f"The Parquet file could not be read: {exc}") from exc


@contextmanager
def _database(source: Path | BinaryIO) -> Iterator[Any]:
    """Open a database file for reading alone, without running anything its schema asks for."""
    import sqlite3

    if hasattr(source, "read"):
        content = source.read()
        header = content[:100]
    else:
        content = None
        with open(source, "rb") as file:
            header = file.read(100)
    if not header.startswith(_SQLITE_HEADER):
        raise ValueError("This is not a readable SQLite database. It may be damaged or encrypted.")
    if 2 in header[18:20]:
        raise ValueError(
            "This database keeps its newest rows in a separate -wal file, so this file alone may be missing some. Close the "
            "programs that use it, run PRAGMA journal_mode=DELETE on it, then import it again.")
    try:
        with closing(sqlite3.connect(":memory:") if content is not None else
                     sqlite3.connect(f"{Path(source).resolve().as_uri()}?mode=ro&immutable=1", uri=True)) as connection:
            if content is not None:
                connection.deserialize(content)
            for setting in ("trusted_schema=OFF", "query_only=ON", "cell_size_check=ON"):
                connection.execute(f"PRAGMA {setting}")
            yield connection
    except sqlite3.Error as exc:
        raise ValueError(f"The SQLite database could not be read: {exc}") from exc


def _quoted(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _tables(connection: Any) -> list[str]:
    """Ordinary tables in the order they were created. Views, virtual tables and SQLite's own tables are left out."""

    return [name for (name,) in connection.execute(
        "SELECT s.name FROM sqlite_schema AS s JOIN pragma_table_list AS l ON l.schema = 'main' AND l.name = s.name "
        "WHERE s.type = 'table' AND l.type = 'table' AND s.name NOT LIKE 'sqlite\\_%' ESCAPE '\\' ORDER BY s.rowid")]


def _table(connection: Any, requested: str | None) -> str:
    names = _tables(connection)
    if not names:
        raise ValueError("This database has no tables to import.")
    if requested and requested not in names:
        raise ValueError(f"The database has no table named {requested!r}. Its tables are: {', '.join(names)}.")
    return requested or names[0]


def _database_frame(source: Path | BinaryIO, table: str | None, nrows: int | None,
                    usecols: list[str] | None) -> pd.DataFrame:
    import pyarrow as pa

    with _database(source) as connection:
        table = _table(connection, table)
        names = _select([row[1] for row in connection.execute(f"PRAGMA table_xinfo({_quoted(table)})") if row[6] != 1], usecols)
        listed = ", ".join(map(_quoted, names))
        rows = f"SELECT {listed} FROM {_quoted(table)} NOT INDEXED" + ("" if nrows is None else f" LIMIT {int(nrows)}")
        stored = _stored_types(connection, names, rows)
        cursor, batches = connection.execute(rows), []
        while batch := cursor.fetchmany(_BATCH_ROWS):
            arrays = []
            for name, kind, values in zip(names, stored, zip(*batch), strict=True):
                if pa.types.is_large_string(kind):
                    values = [value if value is None or isinstance(value, str) else repr(value) for value in values]
                try:
                    arrays.append(pa.array(values, type=kind))
                except pa.ArrowInvalid:
                    _refuse(name, "holds whole numbers too large to keep exactly")
            batches.append(pa.record_batch(arrays, names=names))
        schema = pa.schema(list(zip(names, stored, strict=True)))
        return _plain_frame(pa.Table.from_batches(batches, schema=schema))


def _stored_types(connection: Any, names: list[str], rows: str) -> list[Any]:
    """SQLite types each value, not each column, so the values decide. Text beside numbers makes the column text."""
    import pyarrow as pa

    kinds = []
    for start in range(0, len(names), _COLUMNS_PER_SCAN):
        part = names[start:start + _COLUMNS_PER_SCAN]
        held = ", ".join(f"max(typeof({_quoted(name)}) = '{kind}')" for name in part
                         for kind in ("blob", "text", "real", "integer"))
        flags = connection.execute(f"SELECT {held} FROM ({rows})").fetchone()
        for position, name in enumerate(part):
            blob, text, real, integer = flags[4 * position:4 * position + 4]
            if blob:
                _refuse(name, "holds binary data, which a table of values cannot hold")
            kinds.append(pa.large_string() if text else pa.float64() if real or not integer else pa.int64())
    return kinds


# ---------------------------------------------------------------- writing


@dataclass
class ExportReport:
    """What the written file could not carry exactly as declared."""

    format: str
    renamed: dict[str, str] = field(default_factory=dict)
    notes: list[dict[str, str]] = field(default_factory=list)

    def note(self, column: str, field_name: str, message: str) -> None:
        self.notes.append({"column": column, "field": field_name, "message": message})

    def to_dict(self) -> dict[str, Any]:
        return {"format": self.format, "renamed": dict(self.renamed), "notes": list(self.notes)}


def _name_fits(name: str, fmt: str) -> bool:
    # SPSS limits names to 64 bytes; Stata to 32 characters. Both accept
    # Unicode letters (SPSS, Stata 14+), so Chinese names are kept as-is.
    if fmt == "dta":
        return len(name) <= 32
    return len(name.encode("utf-8")) <= 64


def _truncate(name: str, fmt: str, reserve: int = 0) -> str:
    while name and not _name_fits(name + "x" * reserve, fmt):
        name = name[:-1]
    return name


def _safe_names(columns: list[str], fmt: str, report: ExportReport) -> dict[str, str]:
    used: set[str] = set()
    mapping: dict[str, str] = {}
    for column in columns:
        name = str(column)
        candidate = name
        if not _VALID_NAME.match(candidate) or not _name_fits(candidate, fmt):
            candidate = re.sub(r"\W", "_", candidate) or "v"
            if not _VALID_NAME.match(candidate):
                candidate = f"v_{candidate}"
            candidate = _truncate(candidate, fmt)
        base, index = candidate, 1
        while candidate.lower() in used:
            suffix = f"_{index}"
            candidate = _truncate(base, fmt, reserve=len(suffix)) + suffix
            index += 1
        used.add(candidate.lower())
        mapping[name] = candidate
        if candidate != name:
            report.renamed[name] = candidate
            report.note(name, "name", f"renamed to {candidate}: not a valid {fmt.upper()} variable name")
    return mapping


EXPORT_FORMATS = ("sav", "zsav", "dta", "csv", "xlsx")
# pyreadstat's version argument -> the .dta release it writes and who reads it.
DTA_VERSIONS: dict[int, str] = {
    13: "Stata 13 (format 117)",
    14: "Stata 14-18 (format 118)",
    15: "Stata 15-18, over 32,767 variables (format 119)",
}
# Format 118 is what Stata 14-18 save by default; 119 is unreadable before 15.
DEFAULT_DTA_VERSION = 14
VALUE_LABEL_MODES = ("labels", "strings", "none")
MISSING_CODE_MODES = ("as_missing", "keep_codes")


def _codes_text(codes: list[Any]) -> str:
    """Declared missing codes as a person writes them: -99, 900 to 999."""

    def one(code: Any) -> str:
        if isinstance(code, dict):
            return f"{_number(code['low'])} to {_number(code['high'])}"
        return str(_number(code)) if isinstance(code, (int, float)) else repr(str(code))

    return ", ".join(one(code) for code in codes)


@dataclass
class PreparedExport:
    """A frame ready to write, the writer's options, and what was not carried."""

    data: pd.DataFrame
    fmt: str
    options: dict[str, Any]
    report: ExportReport


def _labelled_as_text(series: pd.Series, mapping: Mapping[str, Any]) -> pd.Series:
    by_key = {str(key): str(label) for key, label in mapping.items()}
    if pd.api.types.is_integer_dtype(series.dtype):
        return series.astype("string").replace(by_key)

    def text(value: Any) -> Any:
        if value is None or (isinstance(value, float) and pd.isna(value)):
            return None
        key = _key(value) if isinstance(value, (int, float)) else str(value)
        return by_key.get(key, key)

    return series.map(text).astype("string")


def prepare_export(
    frame: pd.DataFrame,
    labels: Mapping[str, Any],
    fmt: str,
    *,
    value_label_mode: str = "labels",
    missing_code_mode: str = "as_missing",
    dta_version: int = DEFAULT_DTA_VERSION,
    take_ownership: bool = False,
) -> PreparedExport:
    """Translate declared metadata into what ``fmt`` can hold; report the rest.

    ``value_label_mode``: ``labels`` writes codes with their label sets,
    ``strings`` replaces labelled codes by their label text, ``none`` writes
    codes only. ``missing_code_mode``: ``as_missing`` writes declared missing
    codes as missing (SPSS keeps them as native user-missing where it can),
    ``keep_codes`` writes them as ordinary values.

    An exclusively owned projection may be passed with ``take_ownership``.
    Preparation can then replace its columns and names in place.
    """

    if fmt not in (*EXPORT_FORMATS, "parquet"):
        raise StatisticalFileError(f"unsupported export format: {fmt}")
    if value_label_mode not in VALUE_LABEL_MODES:
        raise StatisticalFileError(f"value_label_mode must be one of {VALUE_LABEL_MODES}")
    if missing_code_mode not in MISSING_CODE_MODES:
        raise StatisticalFileError(f"missing_code_mode must be one of {MISSING_CODE_MODES}")
    if fmt == "dta" and dta_version not in DTA_VERSIONS:
        raise StatisticalFileError(f"dta_version must be one of {sorted(DTA_VERSIONS)}")
    statistical = fmt in {"sav", "zsav", "dta"}
    report = ExportReport(format=fmt)
    data = frame if take_ownership else frame.copy()
    if statistical:
        names = _safe_names([str(column) for column in data.columns], fmt, report)
        data.columns = [names[str(column)] for column in data.columns]
    else:
        names = {str(column): str(column) for column in data.columns}

    def target(column: str) -> str | None:
        return names.get(column)

    # Missing codes first: the label step may turn a column into text.
    missing_ranges: dict[str, list[Any]] = {}
    for column, codes in (labels.get("user_missing_values") or {}).items():
        name = target(column)
        if not name or not codes:
            continue
        discrete = [code for code in codes if not isinstance(code, dict)]
        ranges = [code for code in codes if isinstance(code, dict)]
        native = fmt in {"sav", "zsav"} and (
            (not ranges and len(discrete) <= _SPSS_MAX_DISCRETE_MISSING)
            or (len(ranges) == 1 and len(discrete) <= 1)
        ) and all(not isinstance(code, str) for code in discrete)
        if native:
            from .data_v2 import is_wide

            if any(is_wide(value) for value in discrete) or any(
                is_wide(bound) for interval in ranges for bound in interval.values()
            ):
                raise StatisticalFileError(
                    f"{column!r} has a missing code that {fmt.upper()} cannot store exactly. "
                    "Choose CSV with missing codes applied. Python can also write Parquet."
                )
            # SPSS keeps the values and knows they are missing: both modes agree.
            missing_ranges[name] = [
                *({"lo": code["low"], "hi": code["high"]} for code in ranges),
                *discrete,
            ]
            continue
        mask = code_mask(data[name], codes)
        count = int(mask.sum())
        if missing_code_mode == "keep_codes":
            where = {"dta": "Stata (declare them with mvdecode)", "csv": "the CSV file", "xlsx": "the Excel file", "parquet": "the Parquet file"}.get(
                fmt, "SPSS (at most three codes, or one range and one code, can be declared)"
            )
            report.note(
                column, "user_missing_values",
                f"{count} value(s) matching {_codes_text(codes)} kept as ordinary values, as chosen; {where} treats them as valid",
            )
            continue
        if count:
            source = data[name]
            if isinstance(source.dtype, np.dtype) and source.dtype.kind in "iu" and source.dtype.itemsize == 8:
                if source.ge(10**15).any() or source.le(-(10**15)).any():
                    source = source.astype("Int64" if source.dtype.kind == "i" else "UInt64")
            data[name] = source.mask(mask)
        reason = {
            "dta": "Stata has no user-missing codes",
            "csv": "CSV has no user-missing codes",
            "parquet": "Parquet has no user-missing codes",
            "xlsx": "Excel has no user-missing codes",
        }.get(fmt, "SPSS allows at most three codes, or one range and one code")
        report.note(column, "user_missing_values", f"{count} value(s) matching {_codes_text(codes)} written as missing: {reason}")

    value_labels: dict[str, dict[Any, str]] = {}
    for column, mapping in (labels.get("value_labels") or {}).items():
        name = target(column)
        if not name or not mapping:
            continue
        if value_label_mode == "none":
            report.note(column, "value_labels", "not written, as chosen: codes only")
            continue
        if value_label_mode == "strings" or not statistical:
            data[name] = _labelled_as_text(data[name], mapping)
            if value_label_mode != "strings":
                report.note(column, "value_labels", f"codes replaced by their labels: {fmt.upper()} has no value labels")
            continue
        series = data[name]
        numeric = pd.api.types.is_numeric_dtype(series) and not pd.api.types.is_bool_dtype(series)
        converted: dict[Any, str] = {}
        for raw, label in mapping.items():
            if numeric:
                try:
                    number = float(raw)
                except ValueError:
                    report.note(column, "value_labels", f"label for {raw!r} dropped: column is numeric")
                    continue
                if (not np.isfinite(number) or (abs(number) >= 2**53 and Decimal(raw) != number)
                        or (fmt == "dta" and not -(2**31) <= number < 2**31)):
                    raise StatisticalFileError(
                        f"{column!r} has a value label that {fmt.upper()} cannot store exactly. "
                        "Export labels as text or choose codes only."
                    )
                integral_column = pd.api.types.is_integer_dtype(series)
                if (fmt == "dta" or integral_column) and not number.is_integer():
                    # pyreadstat truncates 1.5 to 1 here without a word.
                    report.note(column, "value_labels", f"label for {raw!r} dropped: only integer values can be labelled here")
                    continue
                # pyreadstat requires keys of the column's own type.
                converted[int(number) if fmt == "dta" or integral_column else number] = str(label)
            elif fmt == "dta":
                report.note(column, "value_labels", f"label for {raw!r} dropped: Stata labels only numeric values")
            else:
                converted[str(raw)] = str(label)
        if converted:
            value_labels[name] = converted

    if statistical or fmt == "xlsx":
        from .data_v2 import holds_wide_integer

        for column, name in names.items():
            series = data[name]
            if not pd.api.types.is_integer_dtype(series.dtype):
                continue
            if fmt == "xlsx":
                if series.ge(10**15).any() or series.le(-(10**15)).any():
                    data[name] = series.astype("string")
                    report.note(column, "integer_precision", "Stored as text to preserve every digit in Excel.")
            elif holds_wide_integer(series):
                raise StatisticalFileError(
                    f"{fmt.upper()} cannot store all integers in {column!r} exactly as numbers. "
                    "Choose Excel or import the CSV column as text. Python can also write Parquet."
                )
    column_labels: dict[str, str] = {}
    for column, label in (labels.get("variable_labels") or {}).items():
        if target(column):
            if statistical:
                column_labels[target(column)] = str(label)
            else:
                report.note(column, "variable_labels", f"not stored: {fmt.upper()} has no variable labels")
    for original, renamed in report.renamed.items():
        column_labels.setdefault(renamed, original)

    options: dict[str, Any] = {}
    if column_labels:
        options["column_labels"] = column_labels
    if value_labels:
        options["variable_value_labels"] = value_labels
    if missing_ranges:
        options["missing_ranges"] = missing_ranges

    levels = labels.get("measurement_level") or {}
    if fmt in {"sav", "zsav"}:
        measures: dict[str, str] = {}
        for column, level in levels.items():
            name = target(column)
            if not name or level == "unspecified":
                continue
            if level == "count":
                measures[name] = "scale"
                report.note(column, "measurement_level", "count written as scale: SPSS has no count level")
            elif level in _SPSS_MEASURES:
                measures[name] = level
        if measures:
            options["variable_measure"] = measures
    else:
        for column, level in levels.items():
            if target(column) and level != "unspecified":
                software = "Stata" if fmt == "dta" else fmt.upper()
                report.note(column, "measurement_level", f"not stored: {software} has no measurement level")

    if fmt == "dta":
        options["version"] = dta_version
        if dta_version == 13:
            _ascii_for_stata13(data, options, report)
    return PreparedExport(data=data, fmt=fmt, options=options, report=report)


def _ascii_for_stata13(data: pd.DataFrame, options: dict[str, Any], report: ExportReport) -> None:
    """Stata 13 files are not Unicode; say which names and labels cannot survive."""

    for name in data.columns:
        if not str(name).isascii():
            report.note(str(name), "name", "Stata 13 files cannot hold non-ASCII names; choose Stata 14-18")
    for name, label in (options.get("column_labels") or {}).items():
        if not str(label).isascii():
            report.note(str(name), "variable_labels", "Stata 13 files cannot hold non-ASCII labels; choose Stata 14-18")


def write_prepared(prepared: PreparedExport, path: Path) -> ExportReport:
    path = Path(path)
    tmp = path.with_name(f".{path.name}.partial")
    fmt, options = prepared.fmt, dict(prepared.options)
    try:
        if fmt == "dta":
            if any(note["field"] in {"name", "variable_labels"} and "Stata 13" in note["message"]
                   for note in prepared.report.notes):
                raise StatisticalFileError(
                    "Stata 13 cannot hold this dataset's non-ASCII names or labels; export for Stata 14-18"
                )
            if not write_dta_natively(prepared.data, tmp, options, _pyreadstat()):
                _pyreadstat().write_dta(prepared.data, str(tmp), **options)
        elif fmt in {"sav", "zsav"}:
            _pyreadstat().write_sav(prepared.data, str(tmp), compress=(fmt == "zsav"), **options)
        elif fmt == "parquet":
            prepared.data.to_parquet(tmp, index=False)
        elif fmt == "csv":
            if not write_csv_natively(prepared.data, tmp):
                prepared.data.to_csv(tmp, index=False, encoding="utf-8")
        else:
            prepared.data.to_excel(tmp, index=False, engine="openpyxl")
        tmp.replace(path)
    except Exception as exc:
        tmp.unlink(missing_ok=True)
        if type(exc).__name__ in {"ReadstatError", "PyreadstatError"}:
            raise StatisticalFileError(f"could not write {fmt.upper()}: {exc}") from exc
        raise
    return prepared.report


def write_statistical(
    frame: pd.DataFrame, labels: Mapping[str, Any], path: Path, fmt: str
) -> ExportReport:
    """Write ``frame`` with its declared labels; report everything not carried."""

    if fmt not in {"sav", "zsav", "dta"}:
        raise StatisticalFileError(f"unsupported export format: {fmt}")
    return write_prepared(prepare_export(frame, labels, fmt), path)

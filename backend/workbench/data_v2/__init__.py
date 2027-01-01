"""Typed, projected buffers for estimators reading a registered source."""
from __future__ import annotations

import io
import re
from dataclasses import dataclass
from datetime import time
from decimal import Decimal, InvalidOperation
from pathlib import Path
from types import MappingProxyType
from typing import Mapping, Sequence

import numpy as np
import pandas as pd

from . import bitmaps, spss
from ..services.completion_products import sample_metadata
from ..column_types import DECIMAL_INTEGERS, LOSSY, checks_integer_promotion, version_in_force
from ..tabular_io import STATISTICAL_FORMATS, read_statistical_columns_with_labels, read_table
from ..user_missing import code_mask, normalize_user_missing


def _readonly(array):
    contiguous = np.ascontiguousarray(array).view()
    contiguous.flags.writeable = False
    return contiguous


@dataclass(frozen=True)
class Column:
    logical_type: str
    values: np.ndarray
    validity: np.ndarray
    levels: tuple | None
    ordered: bool
    value_labels: Mapping[str, str]


@dataclass(frozen=True)
class RegisteredColumns:
    artifact_id: str
    source_sha256: str
    row_count: int
    columns: Mapping[str, Column]

    def sample(self, names: Sequence[str]):
        """Select original positions using only required estimation columns."""
        _validate_names(names)
        valid = self.columns[names[0]].validity.copy()
        for name in names[1:]:
            valid &= self.columns[name].validity
        positions = bitmaps.positions(valid, self.row_count)
        return _readonly(positions), sample_metadata(positions, self.row_count)


def _column(series, missing_codes, value_labels, physical=None):
    valid = series.notna()
    if missing_codes and physical is not None:
        numeric_codes = [code for code in missing_codes if not isinstance(code, str)]
        valid &= ~code_mask(physical, numeric_codes)
        missing_codes = [code for code in missing_codes if isinstance(code, str)]
    if missing_codes:
        valid &= ~code_mask(series, missing_codes)
    dtype = series.dtype
    levels = None
    if isinstance(dtype, pd.CategoricalDtype):
        values = series.cat.codes.to_numpy()
        levels = tuple(series.cat.categories)
    elif isinstance(dtype, pd.ArrowDtype) and dtype.kind in "Mm":
        temporal = series.array.__arrow_array__().to_numpy(zero_copy_only=False)
        values = temporal.view(np.int64)
    elif isinstance(dtype, pd.ArrowDtype) and dtype.type is time:
        clocks = series.array.__arrow_array__()
        physical_type = "int32" if clocks.type.bit_width == 32 else "int64"
        ticks = clocks.cast(physical_type).fill_null(0)
        values = ticks.to_numpy().astype(np.int64, copy=False)
    elif dtype.kind == "b":
        values = series.to_numpy(dtype=np.bool_, na_value=False)
    elif pd.api.types.is_numeric_dtype(dtype):
        if dtype.kind == "c":
            raise ValueError(f"unsupported complex column: {series.name}")
        target = getattr(dtype, "numpy_dtype", dtype)
        values = series.to_numpy(dtype=target, na_value=0 if dtype.kind in "iu" else np.nan)
        if dtype.kind == "f" and np.any(np.isinf(values) & valid.to_numpy()):
            raise ValueError(f"nonfinite numeric column: {series.name}")
    elif pd.api.types.is_datetime64_any_dtype(dtype) or pd.api.types.is_timedelta64_dtype(dtype):
        values = series.array.asi8
    else:
        values, unique = pd.factorize(series, sort=False)
        levels = tuple(unique)
    validity = bitmaps.pack(valid.to_numpy(dtype=bool))
    ordered = isinstance(dtype, pd.CategoricalDtype) and dtype.ordered
    return Column(str(dtype), _readonly(values), _readonly(validity), levels, ordered,
                  MappingProxyType(dict(value_labels)))


def _validate_names(names):
    if (isinstance(names, str) or not names or not all(isinstance(name, str) for name in names)
            or len(set(names)) != len(names)):
        raise ValueError("expected distinct column names")


def _from_frame(record, frame, names, labels, physical=None):
    if not frame.columns.is_unique:
        raise ValueError("ambiguous source column names")
    labels = labels or {}
    missing = normalize_user_missing(labels.get("user_missing_values", {}))
    value_labels = labels.get("value_labels", {})
    physical = physical or {}
    columns = {name: _column(frame[name], missing.get(name), value_labels.get(name, {}), physical.get(name))
               for name in names}
    return RegisteredColumns(record["artifact_id"], record["sha256"], len(frame), MappingProxyType(columns))


def columns_from_registered_frame(pinned, artifact_id, frame, names: Sequence[str], *, labels=None):
    """Borrow columns of the trusted import frame, in original source row order.

    The importing caller owns the frame and keeps its values unchanged while
    the estimator borrows the buffers. Registration identifies the source file.
    """
    _validate_names(names)
    record = pinned.lmm_source_record(artifact_id=artifact_id)
    if record is None:
        raise ValueError("unknown registered source")
    return _from_frame(record, frame, names, labels)


def _read_parquet_projection(source, names):
    import pyarrow as pa
    import pyarrow.parquet as pq

    table = pq.read_table(source, columns=list(names), use_pandas_metadata=True)
    if table.schema.pandas_metadata is not None:
        return table.to_pandas()
    columns = {}
    for name, column in zip(table.column_names, table.columns, strict=True):
        if pa.types.is_integer(column.type) and column.null_count:
            columns[name] = pd.Series(column, dtype=pd.ArrowDtype(column.type))
        else:
            columns[name] = column.to_pandas()
    return pd.DataFrame(columns)


def read_registered_columns(pinned, artifact_id: str, names: Sequence[str], *, labels=None):
    """Project one verified snapshot, using embedded declarations unless run labels are supplied."""
    _validate_names(names)
    snapshot = pinned.read_lmm_analysis_source(artifact_id=artifact_id)
    if snapshot is None:
        raise ValueError("unknown registered source")
    record, raw = snapshot
    suffix = Path(record["path"]).suffix.lower()
    if suffix not in {".csv", ".parquet", ".pq", ".dta", ".sav", ".zsav"}:
        raise ValueError("unsupported registered source format")
    source = io.BytesIO(raw)
    physical = None
    if suffix in {".sav", ".zsav"}:
        frame, labels, physical = spss.read_projection(source, list(names), labels)
    elif suffix in STATISTICAL_FORMATS:
        frame, labels = read_statistical_columns_with_labels(
            source, STATISTICAL_FORMATS[suffix], list(names), labels=labels
        )
    elif suffix in {".parquet", ".pq"}:
        frame = _read_parquet_projection(source, names)
    else:
        from ..tabular_io import read_upload

        reader = read_upload if version_in_force() >= DECIMAL_INTEGERS else read_table
        frame = reader(source, suffix=suffix, usecols=list(names))
    return _from_frame(record, frame, names, labels, physical)


def _bounded_text_dictionary(values, limit):
    """Keep only non-null labels below the cap, stopping as soon as a batch reaches it."""
    import pyarrow as pa
    import pyarrow.compute as pc

    labels = pa.array([], type=values.type)
    batch_rows = 4096
    for start in range(0, len(values), batch_rows):
        batch = values.slice(start, batch_rows)
        labels = pc.drop_null(pc.unique(pa.chunked_array([labels, *batch.chunks])))
        if len(labels) >= limit:
            return None
    return labels


def _arrow_codes(values, labels):
    import pyarrow.compute as pc

    codes = pc.index_in(values, value_set=labels)
    dtype = np.float64 if codes.null_count else np.int64
    return np.require(codes.to_numpy(), dtype=dtype, requirements=["C", "A"])


def bounded_distinct_count(series: pd.Series, *, limit: int = 3, max_fallback_rows: int | None = None) -> int | None:
    """Stop at the cap. Optional hints can decline an unbounded pandas hash scan."""
    if type(limit) is not int or limit < 1:
        raise ValueError("expected a positive distinct count limit")
    if limit <= 32 and (native := _native_numbers(series)) is not None:
        values, lib = native
        args = (values.ctypes.data, len(values), int(values.dtype.kind == "f"))
        count = lib.arboris_data_distinct3(*args) if limit == 3 else lib.arboris_data_distinct_limit(*args, limit)
        if not 0 <= count <= min(limit, len(values)):
            raise ValueError("invalid native distinct count")
        return count
    if max_fallback_rows is not None and len(series) > max_fallback_rows:
        return None
    if limit <= 32 and isinstance(series.dtype, pd.StringDtype) and series.dtype.storage == "pyarrow":
        labels = _bounded_text_dictionary(series.array.__arrow_array__(), limit)
        return limit if labels is None else len(labels)
    return min(series.nunique(dropna=True), limit)


def _column_counts(series: pd.Series, *, key_only: bool):
    if (native := _native_numbers(series)) is None:
        return None
    values, lib = native
    counts = np.empty(2, dtype=np.uintp)
    status = lib.arboris_data_column_counts(
        values.ctypes.data, len(values), values.dtype.kind == "f", key_only, counts.ctypes.data,
    )
    if status == 1:
        return None
    if status != 0 or not counts[1] <= counts[0] <= len(values):
        raise RuntimeError("invalid column count buffers")
    return tuple(map(int, counts))


def observed_distinct_counts(series: pd.Series) -> tuple[int, int]:
    """Return nonmissing row and distinct value counts before user-defined missing rules."""
    counts = _column_counts(series, key_only=False)
    if counts is not None:
        return counts
    return len(series) - missing_count(series), int(series.nunique(dropna=True))


def is_complete_key(series: pd.Series) -> bool:
    """A primary key needs at least one row, no missing values and no duplicate labels."""
    counts = _column_counts(series, key_only=True)
    distinct = counts[1] if counts is not None else series.nunique(dropna=True)
    return distinct == max(len(series), 1)


def _all_values(values, predicate, reference):
    if values.dtype == np.float64 and values.flags.forc and values.flags.aligned:
        lib = bitmaps.library()
        if lib is not None:
            result = getattr(lib, predicate)(values.ctypes.data, values.size)
            if result not in (0, 1):
                raise RuntimeError(f"invalid input buffer for {predicate}")
            return bool(result)
    return bool(np.all(reference(values)))


def all_zero_one(values: np.ndarray) -> bool:
    """Accept only exact zeros and ones. Neither value needs to occur."""
    return _all_values(values, "arboris_data_all_zero_one", lambda v: (v == 0) | (v == 1))


def all_finite(values: np.ndarray) -> bool:
    return _all_values(values, "arboris_data_all_finite", np.isfinite)


def result_array(values: np.ndarray, convert) -> list:
    """Materialize a declared result once when its elements already satisfy scalar validation."""
    if type(values) is np.ndarray and values.ndim:
        dtype = values.dtype
        if dtype.kind in "biu" or (dtype.kind == "f" and dtype.itemsize <= 8 and all_finite(values)):
            return values.tolist()
    return [convert(item) for item in values.tolist()]


def threshold_flags(source: pd.Series, threshold: float | int | str, *, at_least: bool) -> tuple[pd.Series, dict[str, int]]:
    """Inclusive threshold with a nullable flag and exact true, false and missing counts."""
    if isinstance(threshold, str):
        from decimal import ROUND_CEILING, ROUND_FLOOR

        value = decimal_literal(threshold)
        if value is None or value.adjusted() > 19 or source.dtype.kind not in "iu":
            raise ValueError(f"Invalid exact percentile for {source.name}. Recompute it on the integer source.")
        threshold = int(value.to_integral_value(rounding=ROUND_CEILING if at_least else ROUND_FLOOR))
    values = source.to_numpy(copy=False) if source.dtype == np.dtype(float) else None
    if (values is not None and values.flags.c_contiguous and values.flags.aligned
            and (lib := bitmaps.library()) is not None):
        flags = np.empty(len(source), dtype=bool)
        mask = np.empty(len(source), dtype=bool)
        counts = np.empty(2, dtype=np.uintp)
        result = lib.arboris_data_threshold(
            values.ctypes.data, len(source), threshold, at_least,
            flags.ctypes.data, mask.ctypes.data, counts.ctypes.data,
        )
        if result != 0:
            raise RuntimeError("invalid threshold buffers")
        derived = pd.Series(pd.arrays.BooleanArray(flags, mask), index=source.index, copy=False)
        true, missing = map(int, counts)
    else:
        valid = source.notna()
        derived = pd.Series(pd.NA, index=source.index, dtype="boolean")
        complete = source.loc[valid]
        derived.loc[valid] = complete >= threshold if at_least else complete <= threshold
        true, missing = int(derived.sum()), len(source) - int(valid.sum())
    return derived, {"true": true, "false": len(source) - true - missing, "missing": missing}


def all_nonnegative_integers(values: np.ndarray) -> bool:
    """Per-value count validity, independent of total weight restrictions."""
    return _all_values(values, "arboris_data_all_counts",
                       lambda v: np.isfinite(v) & (v >= 0) & (v == np.floor(v)))


def missing_count(series: pd.Series) -> int:
    """Physical missing entries only. Declared missing codes stay a separate policy."""
    if isinstance(series.dtype, np.dtype) and series.dtype.kind in "iub":
        return 0
    if series.dtype == np.dtype(float):
        values = series.to_numpy(copy=False)
        if values.flags.c_contiguous and values.flags.aligned and (lib := bitmaps.library()) is not None:
            missing = lib.arboris_data_missing_count(values.ctypes.data, len(values))
            if not 0 <= missing <= len(values):
                raise RuntimeError("invalid native missing count")
            return missing
    return int(series.isna().sum())


def numeric_membership(series: pd.Series, targets: Sequence, *, exclude: bool, report_absent: bool = True):
    """A nonmissing row mask and absent requests, or None for pandas-only comparison semantics."""
    dtype = series.dtype
    if dtype == np.dtype(np.int64):
        if any(type(v) is not int or not -(2**63) <= v < 2**63 for v in targets):
            return None
    elif dtype == np.dtype(np.float64):
        if not all((type(v) is float and not np.isnan(v)) or (type(v) is int and abs(v) <= 2**53)
                   for v in targets):
            return None
    else:
        return None
    values = series.to_numpy(copy=False)
    if not values.flags.c_contiguous or not values.flags.aligned or (lib := bitmaps.library()) is None:
        return None
    keys = np.asarray(targets, dtype=dtype)
    mask = np.empty(len(series), dtype=bool)
    found = np.empty(len(keys), dtype=bool) if report_absent else None
    if lib.arboris_data_membership(values.ctypes.data, len(values), keys.ctypes.data, len(keys),
                                   dtype.kind == "f", exclude, mask.ctypes.data,
                                   found.ctypes.data if report_absent else None) != 0:
        raise RuntimeError("invalid membership buffers")
    absent = [targets[i] for i in np.flatnonzero(~found)] if report_absent else None
    return pd.Series(mask, index=series.index, name=series.name, copy=False), absent


def value_membership(series: pd.Series, targets: Sequence, *, exclude: bool):
    """A nonmissing row mask and absent requests. Each value compares as it does alone, so a date list reads its text."""
    mask = np.zeros(len(series), dtype=bool)
    absent = []
    for target in targets:
        rows = series.eq(target).fillna(False).to_numpy(dtype=bool)
        if not rows.any():
            absent.append(target)
        mask |= rows
    if exclude:
        mask = ~mask & series.notna().to_numpy(dtype=bool)
    return pd.Series(mask, index=series.index, name=series.name, copy=False), absent


_LONG_INTEGER = re.compile(r"[+-]?[1-9]\d{15,}")
_WRITTEN_NUMBER = re.compile(r"[+-]?\d[\d./:\-T ]*")
_TEXT_ORDER_HOLDS = re.compile(r"9+(?:\.9+)?|99(?::99)+|9999[-/.]99(?:[-/.]99)?(?:[T ]99(?::99)*(?:\.9+)?)?")


def exact_target(series: pd.Series, value):
    """A value to compare with a column: an integer column compares with an integer, written as 5.0 or as long text."""
    if not pd.api.types.is_integer_dtype(series.dtype):
        return value
    if type(value) is float and value.is_integer():
        return int(value)
    return int(value) if isinstance(value, str) and _LONG_INTEGER.fullmatch(value) else value


def _in_column_type(dtype, value):
    if isinstance(dtype, pd.CategoricalDtype):
        if not dtype.ordered:
            raise ValueError("the categories have no order")
        place = int(dtype.categories.get_indexer([value])[0])
        if place < 0:
            raise ValueError(f"{value!r} is not a category")
        return place
    if not isinstance(value, str):
        return value
    if isinstance(dtype, pd.PeriodDtype):
        return pd.Period(value, freq=dtype.freq)
    if pd.api.types.is_timedelta64_dtype(dtype):
        return pd.Timedelta(value)
    return pd.Timestamp(value, tz=getattr(dtype, "tz", None)) if pd.api.types.is_datetime64_any_dtype(dtype) else value


def _sorts_as_written(values: Sequence[str]) -> bool:
    """Whether the numbers and dates among these texts have one shape, whose text order is their order."""
    shapes = {re.sub(r"\d", "9", value) for value in values if _WRITTEN_NUMBER.fullmatch(value)}
    longest = max(shapes, key=len, default="")
    return all(_TEXT_ORDER_HOLDS.fullmatch(shape) for shape in shapes) and (
        len(shapes) < 2 or all(shape.startswith("9999") and longest.startswith(shape) for shape in shapes))


def boolean_columns(frame: pd.DataFrame, names) -> list[str]:
    return [name for name in names if name and pd.api.types.is_bool_dtype(frame[name])]


def comparison_values(series: pd.Series) -> tuple[pd.Series, str]:
    if isinstance(series.dtype, pd.CategoricalDtype):
        series = pd.Series(series.cat.categories, name=series.name)
    return series, pd.api.types.infer_dtype(series, skipna=True)


def check_order(series: pd.Series, bounds: Sequence) -> None:
    """Refuse bounds that are empty, reversed in the type of the column, or compared as text with numbers or dates."""
    placed = [_in_column_type(series.dtype, bound) for bound in bounds]
    if any(bound is None or pd.isna(bound) for bound in placed):
        raise ValueError("a bound is empty")
    if any(isinstance(bound, str) and _WRITTEN_NUMBER.fullmatch(bound.strip()) for bound in bounds) and not (
            isinstance(series.dtype, pd.CategoricalDtype)) and (
            pd.api.types.is_string_dtype(series.dtype) or pd.api.types.is_object_dtype(series.dtype)):
        held = [value.strip() for value in series.dropna().unique() if isinstance(value, str)]
        if not _sorts_as_written([*held, *(bound.strip() for bound in bounds if isinstance(bound, str))]):
            example = next((value for value in held if _WRITTEN_NUMBER.fullmatch(value)), None)
            if example is not None and _sorts_as_written(held):
                raise ValueError(f"the column holds text such as {example}, so write the bound the same way or convert the column first")
            raise ValueError("the column holds numbers or dates as text, and text order differs from their order. "
                             "Convert the column first")
    if len(placed) == 2 and placed[0] > placed[1]:
        raise ValueError("lower bound must not exceed upper bound")


def _borrowed_column(series: pd.Series, kinds: str, *, allow_strided=False):
    dtype = series.dtype
    if not (isinstance(dtype, np.dtype) and dtype.isnative and dtype.itemsize == 8 and dtype.kind in kinds):
        return None
    values = series.to_numpy(copy=False)
    return values if (allow_strided or values.flags.c_contiguous) and values.flags.aligned else None


def first_inexact_integer(series: pd.Series, missing: pd.Series) -> int | None:
    """Position of the first retained integer that cannot be represented exactly by a float64."""
    column = _borrowed_column(series, "iu")
    flags = missing.to_numpy(dtype=bool, copy=False)
    if len(flags) != len(series):
        raise ValueError("expected one missing flag per row")
    if column is not None and flags.flags.c_contiguous and (lib := bitmaps.library()) is not None:
        row = lib.arboris_data_first_inexact(
            column.ctypes.data, flags.ctypes.data, len(column), column.dtype.kind == "i",
        )
        if not 0 <= row <= len(column):
            raise RuntimeError("invalid integer retention buffers")
        return row if row < len(column) else None
    checked = checks_integer_promotion()
    dtype = getattr(series.dtype, "numpy_dtype", series.dtype)
    values = None if checked and not isinstance(series.dtype, np.dtype) else series.to_numpy(copy=False)
    for start in range(0, len(series), 65536):
        rows = slice(start, start + 65536)
        block = series.iloc[rows].to_numpy(dtype=dtype, na_value=0) if values is None else values[rows]
        decimals = block.astype(np.float64)
        if checked:
            changed = decimals >= np.iinfo(block.dtype).max + 1
            decimals[changed] = 0
            changed |= decimals.astype(block.dtype) != block
        else:
            with np.errstate(invalid="ignore"):
                changed = decimals.astype(block.dtype) != block
        changed &= ~flags[rows]
        if changed.any():
            return start + int(changed.argmax())
    return None


def exact_contrast_unit(series, low, high):
    """A binary unit on which both levels and the entire range fit in a double's significand."""
    size = max(abs(low), abs(high), high - low)
    unit = 1 << max(0, size.bit_length() - 53)
    if unit == 1:
        return unit
    dtype = getattr(series.dtype, "numpy_dtype", series.dtype)
    bits = series.to_numpy(dtype=dtype, na_value=0, copy=False)
    return unit if int(np.bitwise_or.reduce(bits)) % unit == 0 else None


def needs_integer_contrasts(series):
    if holds_wide_integer(series):
        return True
    high = series.max()
    if pd.isna(high):
        return False
    low, high = int(series.min()), int(high)
    return high - low > 2**54 and exact_contrast_unit(series, low, high) is None


def holds_wide_integer(series: pd.Series) -> bool:
    """Whether an integer column has a value that a decimal cannot hold exactly."""
    native = getattr(series.dtype, "numpy_dtype", series.dtype)
    if not isinstance(native, np.dtype) or native.kind not in "iu" or native.itemsize < 8:
        return False
    missing = pd.Series(np.zeros(len(series), dtype=bool))
    if native is not series.dtype and not checks_integer_promotion():
        series = pd.Series(series.to_numpy(dtype=native, na_value=0))
    return first_inexact_integer(series, missing) is not None


def is_wide(value) -> bool:
    return type(value) is int and not -(2**53) <= value <= 2**53 and int(float(value)) != value


def _integer_type(low: int, high: int) -> str | None:
    if -(2**63) <= low and high < 2**63:
        return "Int64"
    return "UInt64" if 0 <= low and high < 2**64 else None


def exact_integers(values: pd.Series) -> pd.Series | None:
    """An object column of whole numbers and blanks as one integer type, or None when no such type holds them."""
    present = values.dropna()
    if not len(present) or not all(isinstance(value, (int, np.integer)) and not isinstance(value, bool) for value in present):
        return None
    kind = _integer_type(int(min(present)), int(max(present)))
    if kind is None:
        return None
    result = values.where(values.notna(), None).astype(kind)
    return result if len(present) < len(values) else result.astype(kind.lower())


def decimal_integers(text):
    """Parse bounded whole literals in Arrow, retaining the integer buffer across nulls."""
    import pyarrow as pa
    import pyarrow.compute as pc

    tokens = text.astype("string").str.strip()
    if tokens.str.len().gt(38).any() or not tokens.str.fullmatch(
            r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?(?:[012]?[0-9]|3[0-8]))?").all():
        return None
    try:
        numbers = pc.cast(pa.array(tokens, type=pa.string()), pa.decimal256(20, 0))
        high = pc.max(numbers).as_py()
        kind = pa.uint64() if high is not None and high >= 2**63 else pa.int64()
        values = pc.cast(numbers, kind)
    except pa.ArrowInvalid:
        return None
    if values.null_count:
        data = pc.fill_null(values, 0).to_numpy(zero_copy_only=False)
        data = pd.arrays.IntegerArray(data.copy(), pc.is_null(values).to_numpy(zero_copy_only=False))
    else:
        data = values.to_numpy(zero_copy_only=False, writable=True)
    return pd.Series(data, index=text.index, name=text.name)


def exact_whole_text(text: pd.Series) -> pd.Series | None:
    """Whole numbers written as text, as integers, when one is too long for a decimal. None when a plain reading is exact."""
    if not (pd.api.types.is_string_dtype(text.dtype) or pd.api.types.is_object_dtype(text.dtype)):
        return None
    present = text.dropna()
    if not all(isinstance(value, str) for value in present) or not present.str.fullmatch(r"\s*[+-]?\d{16,}\s*").any():
        return None
    if not present.str.fullmatch(r"\s*[+-]?\d+\s*").all():
        return None
    return exact_integers(present.map(int).astype(object).reindex(text.index))


_NUMBER = r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?"


def decimal_literal(value):
    raw = str(value).strip()
    if len(raw) <= 1024 and re.fullmatch(_NUMBER, raw):
        try:
            return Decimal(raw)
        except InvalidOperation:
            return None
    return None


def numeric_literal(text):
    """Keep integral decimals exact, or require a finite nonzero round trip for the fractional boundary."""
    number = decimal_literal(text.replace("_", ""))
    if number is not None:
        if not number:
            return 0
        if -324 <= number.adjusted() <= 308:
            if number == number.to_integral_value() and number.copy_abs() <= Decimal.from_float(float(np.finfo(float).max)):
                return int(number)
            if Decimal(str(float(number))) == number:
                return float(number)
    raise ValueError("Use an exact integer or rescale the measurement.")


def panel_values(column, *, cohort=False):
    """Validate distinct labels before a cast can turn text into a different exposure."""
    if column.dtype.kind not in "OUS":
        return pd.to_numeric(column, errors="coerce")

    def parse(text):
        if len(text) > 1024:
            return np.nan
        try:
            number = float(text)
            value = Decimal(text) if cohort else decimal_literal(text)
            if value == number or (value == Decimal(str(number)) and
                    (not number.is_integer() or abs(number) >= 2**64 and value.as_tuple().exponent > 0)):
                return number
        except (ValueError, InvalidOperation, OverflowError):
            pass
        return np.nan

    tokens = column.astype("string")
    return tokens.map({text: parse(text) for text in tokens.dropna().unique()}).astype(float)


def checked_numbers(raw):
    """Mark a failed conversion separately from an actual absence in the caller's raw column."""
    if raw.dtype.kind in "bMmc":
        return pd.Series(np.nan, index=raw.index)
    if raw.dtype.kind == "f":
        return raw
    text = raw.dtype.kind not in "iu"
    if text:
        tokens = raw.astype("string").str.strip()
        valid = tokens.str.fullmatch(_NUMBER) | tokens.str.lower().isin(
            ("inf", "-inf", "+inf", "infinity", "-infinity", "+infinity")
        )
        parsed = numbers_from_text(tokens.where(valid))
    else:
        parsed = raw
    numeric = parsed.to_numpy(dtype=float, na_value=np.nan)
    boundary = np.abs(numeric) >= 2**53
    if text:
        zero = numeric == 0
        if zero.any():
            boundary[zero] = tokens[zero].str.contains("[1-9]", regex=True).to_numpy(dtype=bool)
    if not boundary.any():
        return parsed
    positions = np.flatnonzero(boundary)
    for pos in positions:
        literal = decimal_literal(raw.iloc[pos])
        boundary[pos] = literal != numeric[pos] if literal is not None else not np.isinf(numeric[pos])
    return parsed.mask(boundary)


def numbers_from_text(text: pd.Series) -> pd.Series:
    """``pd.to_numeric`` with unreadable values missing, and with each decimal the double nearest to its text.

    pandas reads a decimal of many digits to about 15 of them. Python's own reading is exact, but refuses a few
    spellings that pandas accepts, such as ``1.5E 3``; a column that holds one keeps the pandas reading.
    """
    numbers = pd.to_numeric(text, errors="coerce")
    if version_in_force() == LOSSY or numbers.dtype != "float64" or pd.api.types.is_numeric_dtype(text.dtype):
        return numbers
    read = numbers.notna()
    try:
        return numbers.where(~read, text.where(read).astype("float64"))
    except (TypeError, ValueError):
        return numbers


def stacked_integers(parts: Sequence[pd.Series]) -> list[pd.Series] | None:
    """Columns about to share one type, brought to an integer type when a decimal would round them.

    None when no integer type holds every value.
    """
    numeric = all(pd.api.types.is_numeric_dtype(part) and not pd.api.types.is_bool_dtype(part) for part in parts)
    if not numeric or not any(holds_wide_integer(part) for part in parts):
        return list(parts)
    if pd.api.types.is_integer_dtype(pd.concat([part.iloc[:0] for part in parts]).dtype):
        return list(parts)
    lows, highs = [], []
    for part in parts:
        present = part.dropna()
        if not len(present):
            continue
        if not pd.api.types.is_integer_dtype(present):
            numbers = present.to_numpy(dtype=np.float64)
            if not np.isfinite(numbers).all() or (numbers != np.trunc(numbers)).any():
                return None
        lows.append(int(present.min()))
        highs.append(int(present.max()))
    kind = _integer_type(min(lows), max(highs))
    return None if kind is None else [part.astype(kind) for part in parts]


def integer_arithmetic(left: pd.Series, right: pd.Series, operate) -> pd.Series:
    """Add, subtract or multiply two columns. Integers keep their usual type when it holds the result."""
    usual = operate(left, right)
    if not all(pd.api.types.is_integer_dtype(part) for part in (left, right)) or not len(usual):
        return usual
    ends = [[int(part.min()), int(part.max())] if part.notna().any() else [0, 0] for part in (left, right)]
    corners = [operate(a, b) for a in ends[0] for b in ends[1]]
    if pd.api.types.is_integer_dtype(usual):
        limits = np.iinfo(getattr(usual.dtype, "numpy_dtype", usual.dtype))
        if limits.min <= min(corners) and max(corners) <= limits.max:
            return usual
    elif max(map(abs, [*corners, *ends[0], *ends[1]])) <= 2**53:
        return usual
    known = (left.notna() & right.notna()).to_numpy()
    whole = np.full(len(usual), None, dtype=object)
    whole[known] = operate(left[known].astype(object).to_numpy(), right[known].astype(object).to_numpy())
    if not known.any():
        return usual
    low, high = min(whole[known]), max(whole[known])
    if pd.api.types.is_integer_dtype(usual) and limits.min <= low and high <= limits.max:
        return usual
    result = exact_integers(pd.Series(whole, index=usual.index, name=usual.name))
    if result is None:
        raise ValueError("the result is beyond the 64-bit integer range. Rescale a column first")
    return result


def numeric_interval_codes(series: pd.Series, intervals: Sequence[tuple | None], *, missing_code: int = 0):
    """First closed interval per row (1-based), zero for no match. None covers all nonmissing values."""
    values = _borrowed_column(series, "if")
    if values is None or not 0 <= missing_code <= len(intervals) <= 255:
        return None
    floating = values.dtype.kind == "f"
    extent = (-np.inf, np.inf) if floating else (-(2**63), 2**63 - 1)
    pairs = [extent if interval is None else interval for interval in intervals]
    for low, high in pairs:
        for value in (low, high):
            if floating:
                if type(value) is not float and not (type(value) is int and abs(value) <= 2**53):
                    return None
            elif type(value) is not int or not -(2**63) <= value < 2**63:
                return None
    if (lib := bitmaps.library()) is None:
        return None
    bounds = np.asarray(pairs, dtype=values.dtype)
    codes = np.empty(len(values), dtype=np.uint8)
    uncovered = lib.arboris_data_interval_codes(
        values.ctypes.data, len(values), bounds.ctypes.data, len(bounds), floating, missing_code, codes.ctypes.data,
    )
    if not 0 <= uncovered <= len(values):
        raise RuntimeError("invalid numeric interval buffers")
    return codes, uncovered


def numeric_interval_labels(
    series: pd.Series, intervals: Sequence[tuple | None], labels: Sequence, *,
    missing_code: int = 0, require_coverage: bool,
) -> np.ndarray | None:
    """Gather homogeneous numeric labels without boxing rows. Defer unmatched diagnostics to the caller."""
    if series.empty or len(labels) != len(intervals) or not len(labels):
        return None
    integers = all(type(value) is int and abs(value) <= 2**53 for value in labels)
    if not integers and not all(type(value) is float and np.isfinite(value) for value in labels):
        return None
    matched = numeric_interval_codes(series, intervals, missing_code=missing_code)
    if matched is None:
        return None
    codes, uncovered = matched
    if (require_coverage and uncovered) or (not require_coverage and not codes.any()):
        return None
    if integers and codes.min() > 0:
        return np.asarray([0, *labels], dtype=np.int64)[codes]
    return np.asarray([np.nan, *labels], dtype=np.float64)[codes]


def _native_numbers(series: pd.Series):
    values = _borrowed_column(series, "fiu")
    if values is not None and (lib := bitmaps.library()) is not None:
        return values, lib
    return None


def group_positions(series: pd.Series, levels: list, has_missing: bool):
    """Use stable row indices when positions and codes cost less than one mask per level."""
    groups = len(levels) + int(has_missing)
    text = isinstance(series.dtype, pd.StringDtype)
    code_bytes = np.dtype(np.intp).itemsize if text else 1
    if groups <= np.dtype(np.intp).itemsize + code_bytes or len(levels) > 255:
        return None
    if text and bitmaps.library() is not None:
        expected = pd.Index([*levels, pd.NA] if has_missing else levels, dtype=series.dtype)
        if series.dtype.storage == "pyarrow":
            codes = _arrow_codes(series.array.__arrow_array__(), expected.array.__arrow_array__())
        else:
            codes = expected.get_indexer(series)
        if codes.dtype.kind != "i" or not expected.is_unique:
            raise RuntimeError("text group levels do not cover the selected rows")
        positions, offsets = group_slices(codes, groups)
        if (np.diff(offsets) == 0).any():
            raise RuntimeError("text group levels do not cover the selected rows")
        return [positions[offsets[i]:offsets[i + 1]] for i in range(groups)]
    return _group_buckets(series, levels, len(levels), has_missing)


def _group_buckets(series, levels, limit, has_missing):
    if (native := _native_numbers(series)) is None:
        return None
    values, lib = native
    keys = np.asarray(levels, dtype=values.dtype) if levels is not None else None
    positions = np.empty(len(values), dtype=np.intp)
    offsets = np.empty(limit + 2, dtype=np.uintp)
    status = lib.arboris_data_group_positions(
        values.ctypes.data, len(values), None if keys is None else keys.ctypes.data,
        limit, values.dtype.kind == "f", positions.ctypes.data, offsets.ctypes.data,
    )
    groups = limit + int(has_missing)
    if status != 0 or offsets[-1] != len(values) or (levels is not None and offsets[groups] != len(values)):
        raise RuntimeError("numeric group levels do not cover the selected rows")
    if levels is None and offsets[groups] < len(values):
        positions.resize(int(offsets[groups]), refcheck=False)
    return [positions[offsets[i]:offsets[i + 1]] for i in range(groups)]


def first_group_positions(series: pd.Series, *, limit: int):
    """Yield stable row positions for the first nonmissing groups, ignoring later new keys."""
    if type(limit) is not int or not 1 <= limit <= 255:
        raise ValueError("expected a group limit between 1 and 255")
    groups = _group_buckets(series, None, limit, False)
    if groups is not None:
        return (positions for positions in groups if len(positions))
    levels = series.drop_duplicates().dropna().head(limit)
    return (np.flatnonzero((series == key).to_numpy(dtype=bool, na_value=False)) for key in levels)


def ordered_page(series: pd.Series, *, offset: int, limit: int, descending: bool) -> np.ndarray:
    """Positions in a stable value order, with missing rows last in either direction."""
    positions = numeric_ordered_page(series, offset=offset, limit=limit, descending=descending)
    if positions is not None:
        return positions
    values = pd.Series(series.array, copy=False)
    order = values.sort_values(ascending=not descending, kind="mergesort", na_position="last")
    return order.index[offset:offset + limit].to_numpy(dtype=np.intp, copy=True)


def numeric_ordered_page(series: pd.Series, *, offset: int, limit: int, descending: bool) -> np.ndarray | None:
    """Stable partial rank selection, or None when the caller needs its original sort."""
    if offset < 0 or limit < 1:
        raise ValueError("expected nonnegative offset and positive page size")
    if (native := _native_numbers(series)) is None:
        return None
    values, lib = native
    count = max(0, min(limit, len(values) - offset))
    positions = np.empty(count, dtype=np.intp)
    if count and lib.arboris_data_ordered_page(values.ctypes.data, len(values), ord(values.dtype.kind),
                                                descending, offset, count, positions.ctypes.data) != 0:
        raise RuntimeError("invalid ordered page buffers")
    return positions


def sorted_run_bins(series: pd.Series, max_bins: int):
    """Split sorted nonmissing levels equally, returning each bin's first row, last level start and stop.

    Missing values must be last. An unsupported column returns None for pandas grouping.
    """
    if max_bins < 0 or (native := _native_numbers(series)) is None:
        return None
    values, lib = native
    bounds = np.empty((min(len(values), max_bins), 3), dtype=np.intp)
    distinct = lib.arboris_data_sorted_run_bins(values.ctypes.data, len(values), values.dtype.kind == "f",
                                                 bounds.ctypes.data, len(bounds))
    if not 0 <= distinct <= len(values):
        raise RuntimeError("invalid ordered bin buffers")
    return distinct, bounds[:distinct]


def duplicate_count(frame: pd.DataFrame, subset: list[str] | None = None, *, stop_at_first: bool = False) -> int:
    """Count repeats after each first occurrence, optionally stopping at one."""
    names = frame.columns if subset is None else subset
    if len(names) > 1 and frame.columns.is_unique and frame.columns.nlevels == 1:
        columns = []
        for name in names:
            values = _borrowed_column(frame[name], "fiuMm")
            if values is None:
                break
            columns.append(values)
        else:
            if (lib := bitmaps.library()) is not None:
                pointers = np.asarray([c.ctypes.data for c in columns], dtype=np.uintp)
                floating = np.asarray([c.dtype.kind == "f" for c in columns], dtype=np.uint8)
                count = lib.arboris_data_duplicate_count(pointers.ctypes.data, floating.ctypes.data,
                                                         len(columns), len(frame), stop_at_first)
                if not 0 <= count <= (1 if stop_at_first else len(frame)):
                    raise RuntimeError("invalid duplicate count buffers")
                return count
    repeats = frame.duplicated(subset=subset)
    return int(repeats.any() if stop_at_first else repeats.sum())


@dataclass(frozen=True)
class NumericTraits:
    observed: int
    positive: bool
    integral: bool
    binary: bool


def numeric_traits(series: pd.Series) -> NumericTraits | None:
    """Scan nonmissing numeric values. Infinite values retain the caller's conversion semantics."""
    if (native := _native_numbers(series)) is None:
        return None
    values, lib = native
    result = np.empty(4, dtype=np.uintp)
    status = lib.arboris_data_numeric_traits(values.ctypes.data, len(values), ord(values.dtype.kind), result.ctypes.data)
    if status == 1:
        return None
    if status != 0:
        raise RuntimeError("invalid numeric traits buffers")
    return NumericTraits(int(result[0]), bool(result[1]), bool(result[2]), bool(result[3]))


def numeric_group_sizes(
    keys: pd.Series, observed: pd.Series | None = None, *, max_groups: int | None = None,
) -> tuple[int, int, int] | tuple[()] | None:
    """Return level count and min/max observed size, an empty tuple above the cap, or None for pandas."""
    if not isinstance(keys, pd.Series) or (keys.name is not None and keys.name in keys.index.names):
        return None
    if (native := _native_numbers(keys)) is None:
        return None
    column = None
    if observed is not None:
        if not isinstance(observed, pd.Series) or not observed.index.equals(keys.index):
            return None
        if _nullable_columns([observed]):
            column = _borrowed_column(observed, "f")
            if column is None:
                return None
    values, lib = native
    sizes = np.empty(3, dtype=np.uintp)
    status = lib.arboris_data_group_sizes(
        values.ctypes.data, len(values), values.dtype.kind == "f",
        None if column is None else column.ctypes.data,
        len(values) if max_groups is None else max_groups, sizes.ctypes.data,
    )
    if status == 1 and max_groups is not None:
        return ()
    if status:
        raise RuntimeError("invalid numeric group buffers")
    return tuple(map(int, sizes))


@dataclass(frozen=True)
class FiniteSeries:
    count: int
    first: int
    stop: int
    first_gap: int
    infinite: int
    zeros: int
    negatives: int
    max_abs: float
    min_nonzero_abs: float


def finite_series(values: np.ndarray) -> FiniteSeries:
    """Summarize finite rows and their extent. Missing positions use len(values)."""
    if values.ndim != 1 or values.dtype != np.float64:
        raise ValueError("expected a float64 vector")
    if (lib := bitmaps.library()) is not None:
        data = np.require(values, requirements=["C", "A"])
        out = np.empty(9, dtype=np.uint64)
        if lib.arboris_data_finite_series(data.ctypes.data, len(data), out.ctypes.data):
            raise RuntimeError("invalid finite series buffers")
        return FiniteSeries(*map(int, out[:7]), *map(float, out[7:].view(np.float64)))
    valid = np.isfinite(values)
    finite = values[valid]
    first = int(valid.argmax()) if finite.size else len(values)
    stop = len(values) - int(valid[::-1].argmax()) if finite.size else len(values)
    gap = first + int(valid[first:stop].argmin()) if stop - first > len(finite) else len(values)
    magnitude = np.abs(finite)
    return FiniteSeries(len(finite), first, stop, gap, int(np.isinf(values).sum()),
                        int(np.count_nonzero(finite == 0)), int(np.count_nonzero(finite < 0)),
                        float(magnitude.max(initial=0)), float(magnitude.min(where=magnitude > 0, initial=np.inf)))


def group_variation(keys: pd.Series, *columns: pd.Series, sort: bool):
    """First rows, counts and per-column variation, treating missing values as one level."""
    numeric = isinstance(keys.dtype, np.dtype) and keys.dtype.kind in "iufb" and keys.dtype.itemsize <= 8
    if (not len(keys) or not columns or not (numeric or isinstance(keys.dtype, pd.StringDtype))
            or keys.hasnans or (lib := bitmaps.library()) is None):
        return None
    arrays = []
    for column in columns:
        if len(column) != len(keys):
            raise ValueError("grouped columns must have equal lengths")
        values = _borrowed_column(column, "iuf")
        if values is None:
            if not isinstance(column.dtype, pd.StringDtype):
                return None
            values = np.require(pd.factorize(column, sort=False)[0], dtype=np.int64, requirements=["C", "A"])
        arrays.append(values)
    codes, levels = pd.factorize(keys, sort=sort)
    codes = np.require(codes, dtype=np.intp, requirements=["C", "A"])
    descriptors = np.array([(a.ctypes.data, a.dtype.kind == "f") for a in arrays], dtype=np.uintp)
    result = np.empty((2 + len(columns), len(levels)), dtype=np.intp)
    status = lib.arboris_data_group_variation(codes.ctypes.data, len(keys), descriptors.ctypes.data,
                                               len(columns), len(levels), result.ctypes.data)
    if status:
        raise RuntimeError("invalid grouped variation buffers")
    return levels, result[0], result[1], result[2:].astype(bool)


def binary_paths(entities: pd.Series, times: pd.Series, states: pd.Series):
    """Summarize unique entity-time observations, or defer nonbinary and nonnumeric paths."""
    if not (len(entities) == len(times) == len(states)):
        raise ValueError("path columns must have equal lengths")
    timestamps = _borrowed_column(times, "if")
    if (timestamps is None or not len(times) or entities.hasnans or states.dtype.kind not in "ifub"
            or isinstance(entities.dtype, pd.CategoricalDtype)
            or (lib := bitmaps.library()) is None):
        return None
    codes, levels = pd.factorize(entities, sort=True)
    codes = np.require(codes, dtype=np.intp, requirements=["C", "A"])
    values = np.require(states.to_numpy(dtype=np.float64, na_value=np.nan), requirements=["C", "A"])
    result = np.empty((len(levels), 4), dtype=np.float64)
    status = lib.arboris_data_binary_paths(
        codes.ctypes.data, timestamps.ctypes.data, values.ctypes.data, len(codes),
        timestamps.dtype.kind == "f", result.ctypes.data, len(levels),
    )
    if status == 1:
        return None
    if status:
        raise RuntimeError("invalid binary path buffers")
    return pd.DataFrame(result, index=levels, copy=False,
                        columns=["baseline", "first_switch", "first_on", "turned_off"])


def finite_labels(values: np.ndarray, *, replacement: float):
    """Copy float64 labels, replacing nonfinite rows without counting the replacement."""
    if values.ndim != 1 or values.dtype != np.float64:
        raise ValueError("expected one-dimensional float64 labels")
    filled = values.copy()
    if (lib := bitmaps.library()) is None:
        valid = np.isfinite(filled)
        observed = filled[valid]
        filled[~valid] = replacement
        _, first, counts = np.unique(observed, return_index=True, return_counts=True)
        return filled, {observed[i]: int(n) for i, n in zip(first, counts)}
    counts = np.empty(len(filled), dtype=np.intp)
    status = lib.arboris_data_finite_labels(filled.ctypes.data, len(filled), replacement, counts.ctypes.data)
    if status:
        raise RuntimeError("invalid finite label buffers")
    first = np.flatnonzero(counts)
    return filled, {filled[i]: int(counts[i]) for i in first[np.argsort(filled[first])]}


def weighted_frequencies(series: pd.Series, weights: pd.Series, limit: int) -> tuple[pd.Series, int, int]:
    """Rank positive sums of validated integer weights, breaking ties by first row even at zero weight."""
    if limit < 0 or not series.index.equals(weights.index):
        raise ValueError("expected aligned weights and a nonnegative frequency limit")
    amounts = _borrowed_column(weights, "i")
    if amounts is None or (native := _native_numbers(series)) is None:
        present = series.notna()
        valid_weights = weights[present]
        counts = valid_weights.groupby(series[present], observed=True, sort=False).sum()
        counts = counts[counts > 0].sort_values(ascending=False, kind="stable")
        return counts.head(limit), len(counts), int(valid_weights.sum())
    values, lib = native
    limit = min(len(series), limit)
    table = np.empty((limit + 1, 2), dtype=np.int64)
    status = lib.arboris_data_weighted_frequencies(values.ctypes.data, amounts.ctypes.data, len(values),
                                                   values.dtype.kind == "f", table.ctypes.data, limit)
    if status != 0:
        raise RuntimeError("invalid weighted frequency buffers")
    distinct, valid = map(int, table[0])
    shown = table[1:distinct + 1]
    labels = pd.Index(values[shown[:, 0]], name=series.name)
    return pd.Series(shown[:, 1], index=labels, name=weights.name, copy=False), distinct, valid


def _nullable_columns(columns):
    return [column for column in columns
            if not (isinstance(column.dtype, np.dtype) and column.dtype.kind in "iub")]


def missing_profile(frame: pd.DataFrame, columns: Sequence[str], *, patterns=False):
    """Nonzero column counts and either a missing-row mask or packed, most-significant-bit-first patterns."""
    width = (len(columns) + 7) // 8 if patterns else 1
    marks = np.zeros((len(frame), width), dtype=np.uint8)
    counts = {}
    for i, name in enumerate(columns):
        column = frame[name]
        if isinstance(column.dtype, np.dtype) and column.dtype.kind in "iub":
            continue
        target = marks[:, i // 8 if patterns else 0]
        flag = 128 >> (i % 8) if patterns else 1
        values = _borrowed_column(column, "f", allow_strided=True)
        if values is not None and (lib := bitmaps.library()) is not None:
            count = lib.arboris_data_mark_missing(
                values.ctypes.data, len(frame), values.strides[0] if len(frame) > 1 else 0,
                target.ctypes.data, width, flag,
            )
            if not 0 <= count <= len(frame):
                raise RuntimeError("invalid missing profile buffers")
        else:
            missing = column.isna().to_numpy(dtype=bool)
            count = int(np.count_nonzero(missing))
            np.bitwise_or(target, flag, out=target, where=missing)
        if count:
            counts[name] = count
    return counts, marks if patterns else marks[:, 0].view(np.bool_)


def _joint_observations(nullable, *, select: bool):
    arrays = [_borrowed_column(column, "f", allow_strided=True) for column in nullable]
    if any(a is None for a in arrays) or (lib := bitmaps.library()) is None:
        return None
    rows = len(nullable[0])
    pointers = np.asarray([a.ctypes.data for a in arrays], dtype=np.uintp)
    args = pointers.ctypes.data, len(arrays), rows
    mask = np.empty(rows, dtype=bool) if select else None
    if all(a.flags.c_contiguous for a in arrays):
        count = lib.arboris_data_complete_rows(*args, mask.ctypes.data) if select else lib.arboris_data_complete_count(*args)
    else:
        strides = np.asarray([a.strides[0] for a in arrays], dtype=np.intp)
        count = lib.arboris_data_complete_strided(
            pointers.ctypes.data, strides.ctypes.data, len(arrays), rows, mask.ctypes.data if select else None,
        )
    if not 0 <= count <= rows:
        raise RuntimeError("invalid complete-case buffers")
    return count, mask


def borrow_design_columns(frame: pd.DataFrame, names: Sequence[str]) -> pd.DataFrame:
    """Borrow ordered input columns for a read-only design, without consolidating numeric blocks."""
    if (frame.columns.nlevels != 1 or not frame.columns.is_unique or len(set(names)) != len(names)
            or any(name not in frame for name in names)):
        return frame.loc[:, list(names)]
    return pd.DataFrame({name: frame[name] for name in names}, index=frame.index, copy=False)


def binary_score_ranks(scores: np.ndarray, positive: np.ndarray, thresholds=()):
    """Sum positive average ranks and count positives and negatives at descending inclusive cuts."""
    if (scores.ndim != 1 or scores.dtype != np.float64 or positive.dtype != np.bool_
            or scores.shape != positive.shape or not positive.flags.c_contiguous
            or not scores.flags.c_contiguous or not scores.flags.aligned
            or len(scores) * (len(scores) + 1) > 2**53 or (lib := bitmaps.library()) is None):
        return None
    cuts = np.require(thresholds, dtype=np.float64, requirements=["C", "A"])
    if cuts.ndim != 1:
        raise ValueError("expected a one-dimensional threshold vector")
    counts = np.empty((len(cuts), 2), dtype=np.uint64)
    doubled = lib.arboris_data_score_ranks(
        scores.ctypes.data, positive.ctypes.data, len(scores), cuts.ctypes.data, len(cuts), counts.ctypes.data,
    )
    if doubled == -2:
        return None
    if not 0 <= doubled <= len(scores) * (len(scores) + 1):
        raise RuntimeError("invalid binary score ranking buffers or threshold order")
    return doubled / 2., counts


def regular_grid(values: np.ndarray, *, step=None, tolerance=0.) -> bool | None:
    """Check equal integer increments or a floating grid. None means an invalid floating increment."""
    if values.ndim != 1 or len(values) < 2:
        raise ValueError("a regular grid requires at least two coordinates")
    floating = step is not None
    if (values.dtype == (np.float64 if floating else np.int64)
            and values.flags.c_contiguous and values.flags.aligned and (lib := bitmaps.library()) is not None):
        status = lib.arboris_data_regular_grid(
            values.ctypes.data, len(values), floating, step if floating else 0., tolerance,
        )
        if status not in (0, 1, 2):
            raise RuntimeError("invalid regular grid buffers")
        return None if status == 2 else bool(status)
    with np.errstate(over="ignore", invalid="ignore"):
        differences = np.diff(values)
    if not floating:
        delta = int(values[1]) - int(values[0])
        span = int(values[-1]) - int(values[0])
        return span == delta * len(differences) and bool(np.all(differences == differences[0]))
    if not np.isfinite(differences).all() or np.any(differences <= 0):
        return None
    expected = float(values[0]) + step * np.arange(len(values), dtype=np.float64)
    return bool(np.all(np.abs(values - expected) <= tolerance))


def gather_numeric_column(source: np.ndarray, target: np.ndarray, positions=None, *,
                          finite=False, integer_limit=2**64 - 1) -> bool:
    """Write selected rows to a fresh float64 column subject to the requested range checks."""
    if not 0 <= integer_limit < 2**64:
        raise ValueError("invalid integer magnitude limit")
    if (source.ndim != 1 or not source.dtype.isnative or source.dtype.itemsize != 8
            or source.dtype.kind not in "iuf" or not source.flags.aligned
            or target.ndim != 1 or target.dtype != np.float64 or not target.flags.aligned
            or not target.flags.writeable or (len(target) > 1 and not target.strides[0])
            or np.may_share_memory(source, target)):
        return False
    if positions is not None and (
        positions.dtype != np.intp or positions.shape != target.shape or not positions.flags.c_contiguous
        or not positions.flags.aligned or np.may_share_memory(positions, target)
    ):
        return False
    if (lib := bitmaps.library()) is None:
        return False
    status = lib.arboris_data_gather_numeric(
        source.ctypes.data, len(source), source.strides[0], ord(source.dtype.kind),
        None if positions is None else positions.ctypes.data, len(target),
        target.ctypes.data, target.strides[0], finite, integer_limit,
    )
    if status == 1:
        raise ValueError("nonfinite numeric value")
    if status == 2:
        raise OverflowError("integer outside the requested range")
    if status:
        raise RuntimeError("invalid numeric gather buffers")
    return True


def complete_numeric_design(frame: pd.DataFrame, *, weighted=False):
    """Pack [outcome, intercept, terms, optional final weight] in native row-major buffers."""
    columns = [column for _, column in frame.items()]
    nullable = _nullable_columns(columns)
    observed = _joint_observations(nullable, select=True) if nullable else None
    project = bool(nullable) and observed is None

    def values(column):
        if project:
            return column.to_numpy(dtype=np.float64, na_value=np.nan, copy=False)
        return column.to_numpy(copy=False)

    if project:
        valid = np.ones(len(frame), dtype=bool)
        for column in nullable:
            if not weighted or column is not columns[-1]:
                valid &= ~np.isnan(values(column))
    else:
        valid = observed[1] if observed is not None and observed[0] != len(frame) else None
    if weighted:
        weights = values(columns[-1])
        if np.any(weights < 0) or np.isinf(weights).any():
            raise ValueError("analytic weights must be finite and nonnegative")
        if valid is None:
            valid = weights > 0
        else:
            valid &= weights > 0
    positions = np.arange(len(frame), dtype=np.intp) if valid is None else np.flatnonzero(valid)
    result = np.empty((len(columns) + 1, len(positions)), dtype=np.float64)
    result[1] = 1.
    for i, source in enumerate(columns):
        column = weights if weighted and source is columns[-1] else values(source)
        target = result[i + 1 if i else 0]
        if len(positions) == len(frame):
            target[:] = column
        elif not gather_numeric_column(column, target, positions):
            target[:] = column[positions]
    return positions, result


def complete_case_mask(frame: pd.DataFrame) -> np.ndarray:
    """A positional selection shared by model preparation and its sample provenance."""
    if not frame.columns.is_unique or frame.columns.nlevels != 1:
        return frame.notna().all(axis=1).to_numpy(dtype=bool)
    nullable = _nullable_columns(frame[name] for name in frame)
    if not nullable:
        return np.ones(len(frame), dtype=bool)
    result = _joint_observations(nullable, select=True)
    if result is not None:
        return result[1]
    _, excluded = missing_profile(frame, frame.columns)
    return np.logical_not(excluded, out=excluded)


def complete_cases(frame: pd.DataFrame, columns: Sequence[str] | None = None) -> pd.DataFrame:
    """Retain complete rows in original index order. Omit columns for a preselected read-only frame."""
    selected = frame if columns is None else frame.loc[:, list(columns)]
    if not selected.columns.is_unique or selected.columns.nlevels != 1:
        return selected.dropna()
    nullable = _nullable_columns(selected[column] for column in selected)
    if not nullable:
        return selected
    result = _joint_observations(nullable, select=True)
    if result is None:
        return selected.dropna()
    count, mask = result
    return selected if count == len(selected) else selected.iloc[mask]


def complete_case_count(columns: Sequence[pd.Series]) -> int:
    """Count rows observed on every aligned column without constructing a complete-case frame."""
    if not columns or any(not column.index.equals(columns[0].index) for column in columns[1:]):
        raise ValueError("expected one or more aligned columns")
    rows = len(columns[0])
    nullable = _nullable_columns(columns)
    if not nullable:
        return rows
    if len(nullable) == 1:
        return rows - missing_count(nullable[0])
    result = _joint_observations(nullable, select=False)
    if result is not None:
        return result[0]
    valid = np.ones(rows, dtype=bool)
    for column in nullable:
        valid &= column.notna().to_numpy(dtype=bool)
    return int(np.count_nonzero(valid))


def numeric_crosstab(left: pd.Series, right: pd.Series, *, max_levels: int,
                     selection: np.ndarray | None = None) -> pd.DataFrame | None:
    """Count complete numeric pairs, using exact dictionary codes for text labels."""
    if left.name == right.name or not left.index.equals(right.index) or not left.index.is_unique:
        return None
    if (lib := bitmaps.library()) is None:
        return None

    def buffer(series):
        if not isinstance(series.dtype, pd.StringDtype):
            return _borrowed_column(series, "fiu")
        if series.dtype.storage == "pyarrow":
            values = series.array.__arrow_array__()
            labels = _bounded_text_dictionary(values, max_levels + 1)
            return None if labels is None else _arrow_codes(values, labels)
        codes, labels = pd.factorize(series, sort=False)
        if len(labels) > max_levels:
            return None
        if -1 in codes:
            return np.where(codes == -1, np.nan, codes)
        return np.require(codes, dtype=np.int64, requirements=["C", "A"])

    if (x := buffer(left)) is None or (y := buffer(right)) is None:
        return None
    side = min(len(x), max_levels) + 1
    table = np.empty((side, side), dtype=np.int64)
    args = (x.ctypes.data, y.ctypes.data, len(x), x.dtype.kind == "f", y.dtype.kind == "f", table.ctypes.data, side)
    if selection is None:
        status = lib.arboris_data_crosstab(*args)
    else:
        if selection.dtype != np.bool_ or selection.shape != (len(x),) or not selection.flags.c_contiguous:
            raise ValueError("expected a contiguous boolean selection with one entry per row")
        status = lib.arboris_data_selected_crosstab(*args, selection.ctypes.data)
    if status == 1:
        return None
    if status != 0:
        raise RuntimeError("invalid contingency table buffers")

    def ordered_axis(series, positions):
        slots = np.flatnonzero(positions)
        labels = pd.Index(series.array.take(positions[slots] - 1), name=series.name)
        order = labels.argsort()
        return labels.take(order), slots[order]

    index, rows = ordered_axis(left, table[:, 0])
    columns, cols = ordered_axis(right, table[0])
    return pd.DataFrame(table[np.ix_(rows, cols)], index=index, columns=columns, copy=False)


def factorized_labels(series: pd.Series):
    """Factor nonmissing scalar labels with distinct signed zeros, or defer to caller formatting."""
    dtype = series.dtype
    if pd.api.types.is_integer_dtype(dtype) or isinstance(dtype, pd.StringDtype) or dtype == np.dtype(bool):
        return pd.factorize(series, sort=False)
    if isinstance(dtype, np.dtype) and dtype.isnative and dtype.kind == "f" and dtype.itemsize <= 8:
        bits = series.to_numpy(copy=False).view(f"u{dtype.itemsize}")
        codes, levels = pd.factorize(bits, sort=False)
        return codes, map(float, levels.view(dtype))
    return None


def group_slices(codes: np.ndarray, groups: int):
    """Arrange zero-based group codes in stable order and retain empty group offsets."""
    if codes.ndim != 1 or codes.dtype.kind != "i" or groups < 0:
        raise ValueError("expected one-dimensional integer group codes")
    codes = np.require(codes, dtype=np.intp, requirements=["C", "A"])
    if groups > len(codes) or (lib := bitmaps.library()) is None:
        positions = np.argsort(codes, kind="stable")
        ordered = codes[positions]
        if len(ordered) and (ordered[0] < 0 or ordered[-1] >= groups):
            raise RuntimeError("invalid group code buffers")
        return positions, np.searchsorted(ordered, np.arange(groups + 1))
    positions = np.empty_like(codes)
    offsets = np.empty(groups + 1, dtype=np.intp)
    status = lib.arboris_data_group_codes(codes.ctypes.data, len(codes), groups,
                                           positions.ctypes.data, offsets.ctypes.data)
    if status != 0:
        raise RuntimeError("invalid group code buffers")
    return positions, offsets


def stable_groups(keys: np.ndarray):
    """Yield first-seen keys and stable row positions. Missing labels retain equality selection."""
    lib = bitmaps.library()
    if lib is not None:
        codes, levels = pd.factorize(keys, sort=False, use_na_sentinel=False)
        if not pd.isna(levels).any():
            positions, offsets = group_slices(codes, len(levels))
            return ((key, positions[offsets[i]:offsets[i + 1]]) for i, key in enumerate(levels))
    return ((key, np.flatnonzero(keys == key)) for key in pd.unique(keys))


def sylvester_weights(base: np.ndarray, pairs, order: int):
    """Stream default balanced half-samples when each row belongs to exactly one sampling unit."""
    if (base.ndim != 1 or base.dtype != np.float64 or not base.flags.c_contiguous or not base.flags.aligned
            or (lib := bitmaps.library()) is None):
        return None
    codes = np.zeros(len(base), dtype=np.intp)
    assigned = 0
    for index, (first, second) in enumerate(pairs, 1):
        assigned += first.size + second.size
        codes[first] = index
        codes[second] = -index
    if assigned != len(base) or np.count_nonzero(codes) != len(base):
        return None

    def columns():
        for replicate in range(order):
            weights = np.empty_like(base)
            status = lib.arboris_data_sylvester_weights(base.ctypes.data, codes.ctypes.data, len(base),
                                                        replicate, weights.ctypes.data)
            if status:
                raise RuntimeError("invalid balanced replicate buffers")
            yield weights

    return columns()

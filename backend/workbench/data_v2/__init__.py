"""Typed, projected buffers for estimators reading a registered source."""
from __future__ import annotations

import io
from dataclasses import dataclass
from datetime import time
from pathlib import Path
from types import MappingProxyType
from typing import Mapping, Sequence

import numpy as np
import pandas as pd

from . import bitmaps, spss
from ..services.completion_products import sample_metadata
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
        frame = read_table(source, suffix=suffix, usecols=list(names))
    return _from_frame(record, frame, names, labels, physical)


def bounded_distinct_count(series: pd.Series) -> int:
    """Count nonmissing distinct values, stopping at three for native 64-bit columns."""
    dtype = series.dtype
    if isinstance(dtype, np.dtype) and dtype.isnative and dtype.itemsize == 8 and dtype.kind in "fiu":
        values = series.to_numpy(copy=False)
        if values.flags.c_contiguous and values.flags.aligned and (lib := bitmaps.library()) is not None:
            count = lib.arboris_data_distinct3(values.ctypes.data, len(values), int(dtype.kind == "f"))
            if not 0 <= count <= min(3, len(values)):
                raise ValueError("invalid native distinct count")
            return count
    return min(series.nunique(dropna=True), 3)

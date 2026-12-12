"""Reading, writing and describing the data files that operations produce."""

from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
from typing import BinaryIO, Mapping
import pandas as pd
from ..artifacts import durable_file, read_json, sha256_file, write_json
from ..tabular_io import TABULAR_SUFFIXES, read_table
from .specs import DataCastTarget, DataColumnCastValidationError, _SCHEMA_SIDECAR_SUFFIX


def read_column_names(path: Path) -> list[str] | None:
    """A tabular artifact's column names without reading its rows; None when the format needs a full read."""

    suffix = path.suffix.lower()
    if suffix == ".csv":
        return [str(column) for column in pd.read_csv(path, nrows=0).columns]
    if suffix in {".parquet", ".pq"}:
        import pyarrow.parquet as parquet

        return [str(name) for name in parquet.read_schema(path).names]
    return None


def _read_frame(path: Path, *, stream: BinaryIO | None = None) -> pd.DataFrame:
    """Read a tabular artifact, restoring exact dtypes from a schema sidecar.

    CSV and Excel both lose pandas dtypes on read (a string column of digits
    re-infers as int64). When a derived artifact was written by a data
    operation we co-locate a ``<stem>.schema.json`` recording the exact dtypes,
    so re-reads (e.g. a chained cast on a cast child) are dtype-exact. Source
    artifacts without a sidecar (parquet is already self-describing) read as
    before.
    """

    suffix = path.suffix.lower()
    if suffix not in TABULAR_SUFFIXES:
        raise DataColumnCastValidationError(
            f"unsupported tabular artifact format: {path.suffix or '<none>'}"
        )
    # The source view passes its already-open, verified file. The path still
    # supplies the format and locates the separate schema sidecar.
    frame = read_table(stream if stream is not None else path, suffix=suffix)
    return _apply_schema_sidecar(path, frame)


def _schema_sidecar_path(data_path: Path) -> Path:
    return data_path.with_name(data_path.stem + _SCHEMA_SIDECAR_SUFFIX)


def _apply_schema_sidecar(data_path: Path, frame: pd.DataFrame) -> pd.DataFrame:
    sidecar = _schema_sidecar_path(data_path)
    if not sidecar.is_file():
        return frame
    dtypes = read_json(sidecar).get("dtypes", {})
    for column, dtype in dtypes.items():
        if column in frame.columns:
            frame[column] = _coerce_to_dtype(frame[column], str(dtype))
    return frame


def _coerce_to_dtype(series: pd.Series, dtype: str) -> pd.Series:
    if dtype.startswith("datetime64"):
        return pd.to_datetime(series, errors="coerce")
    try:
        return series.astype(dtype)
    except (TypeError, ValueError):
        return series


def _frame_dtypes(frame: pd.DataFrame) -> dict[str, str]:
    return {str(name): str(frame[name].dtype) for name in frame.columns}


class _CsvDigest(io.RawIOBase):
    def __init__(self):
        super().__init__()
        self.digest = hashlib.sha256()

    def writable(self):
        return True

    def write(self, data):
        self.digest.update(data)
        return len(data)


def _csv_matches(path: Path, frame: pd.DataFrame) -> bool:
    sink = _CsvDigest()
    with io.BufferedWriter(sink) as stream:
        frame.to_csv(stream, index=False, encoding="utf-8")
    return sink.digest.hexdigest() == sha256_file(path)


def _write_frame_artifact(data_path: Path, frame: pd.DataFrame, fmt: str) -> None:
    """Stream to a sibling file and publish its schema before the table."""
    if fmt not in ("csv", "xlsx"):
        raise DataColumnCastValidationError(f"unsupported output format: {fmt!r}")
    sidecar = _schema_sidecar_path(data_path)
    schema = {"dtypes": _frame_dtypes(frame)}
    existing_schema = sidecar.exists()
    if existing_schema and read_json(sidecar) != schema:
        raise DataColumnCastValidationError("deterministic cast schema path is occupied")
    if data_path.exists():
        if not (fmt == "csv" and _csv_matches(data_path, frame)) and not _read_frame(data_path).equals(frame):
            raise DataColumnCastValidationError("deterministic cast artifact path is occupied")
        if not existing_schema:
            write_json(sidecar, schema)
        return
    with durable_file(data_path, binary=True) as stream:
        if fmt == "csv":
            frame.to_csv(stream, index=False, encoding="utf-8")
        else:
            frame.to_excel(stream, index=False)
        if not existing_schema:
            write_json(sidecar, schema)


def write_derived_artifact(path, frame, fmt, recipe_path, recipe):
    """Reject an occupied deterministic recipe before modifying its data or metadata."""
    existing = recipe_path.exists()
    if existing and read_json(recipe_path) != recipe:
        raise DataColumnCastValidationError("deterministic data operation recipe path is occupied")
    _write_frame_artifact(path, frame, fmt)
    if not existing:
        write_json(recipe_path, recipe)


def _convert_strict(series: pd.Series, target_dtype: DataCastTarget) -> tuple[pd.Series, pd.Series]:
    if target_dtype == "numeric":
        converted = pd.to_numeric(series, errors="coerce")
    elif target_dtype == "datetime":
        converted = pd.to_datetime(series, errors="coerce")
    else:
        converted = series.astype("string")
    failures = series.notna() & converted.isna()
    return converted, failures


def _schema_fingerprint(frame: pd.DataFrame, dtypes: Mapping[str, str] | None = None) -> str:
    dtypes = dtypes or {}
    payload = {
        "columns": [{"name": str(name), "dtype": dtypes.get(name) or str(frame[name].dtype)} for name in frame.columns],
        "row_count": len(frame),
    }
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
            "utf-8"
        )
    ).hexdigest()

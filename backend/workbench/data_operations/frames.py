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
from .source_cache import schema_snapshot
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
    """Bind declared text columns before decoding a verified stream to preserve identifiers."""
    suffix = path.suffix.lower()
    if suffix not in TABULAR_SUFFIXES:
        raise DataColumnCastValidationError(
            f"unsupported tabular artifact format: {path.suffix or '<none>'}"
        )
    _, raw = schema_snapshot(_schema_sidecar_path(path), include_bytes=True)
    dtypes = json.loads(raw.decode("utf-8")).get("dtypes", {}) if raw is not None else {}
    text = {name: kind for name, kind in dtypes.items() if kind in ("str", "string")}
    frame = read_table(stream if stream is not None else path, suffix=suffix, text_dtypes=text)
    for column, dtype in dtypes.items():
        if column in frame.columns and str(frame[column].dtype) != dtype:
            frame[column] = _coerce_to_dtype(frame[column], str(dtype))
    return frame


def _schema_sidecar_path(data_path: Path) -> Path:
    return data_path.with_name(data_path.stem + _SCHEMA_SIDECAR_SUFFIX)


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


def write_frame_artifact(data_path: Path, frame: pd.DataFrame, fmt: str, *, exact_csv=False, checkpoint=None) -> None:
    """Stream to a sibling file and publish its schema before the table."""
    if fmt not in ("csv", "xlsx"):
        raise DataColumnCastValidationError(f"unsupported output format: {fmt!r}")
    sidecar = _schema_sidecar_path(data_path)
    schema = {"dtypes": _frame_dtypes(frame)}
    if sidecar.is_symlink() or data_path.is_symlink():
        raise DataColumnCastValidationError("dataset or schema path is occupied")
    existing_schema = sidecar.exists()
    if existing_schema and read_json(sidecar) != schema:
        raise DataColumnCastValidationError("deterministic cast schema path is occupied")
    if data_path.exists():
        if not (fmt == "csv" and _csv_matches(data_path, frame)) and (exact_csv or not _read_frame(data_path).equals(frame)):
            raise DataColumnCastValidationError("deterministic cast artifact path is occupied")
        if not existing_schema:
            write_json(sidecar, schema)
        return
    with durable_file(data_path, binary=True, require_identical=True) as stream:
        if fmt == "csv":
            frame.to_csv(stream, index=False, encoding="utf-8")
        else:
            frame.to_excel(stream, index=False)
        if checkpoint:
            checkpoint()
        if not existing_schema:
            write_json(sidecar, schema)


_write_frame_artifact = write_frame_artifact


def write_derived_artifact(path, frame, fmt, recipe_path, recipe):
    """Reject an occupied deterministic recipe before modifying its data or metadata."""
    existing = recipe_path.exists()
    if existing and read_json(recipe_path) != recipe:
        raise DataColumnCastValidationError("deterministic data operation recipe path is occupied")
    write_frame_artifact(path, frame, fmt)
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
    return schema_fingerprint(((str(n), dtypes.get(n) or str(frame[n].dtype)) for n in frame.columns), len(frame))


def schema_fingerprint(types, rows):
    payload = {"columns": [{"name": name, "dtype": dtype} for name, dtype in types], "row_count": rows}
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
            "utf-8"
        )
    ).hexdigest()

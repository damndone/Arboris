"""Reading, writing and describing the data files that operations produce."""

from __future__ import annotations

import hashlib
import io
import json
import re
from pathlib import Path
from typing import Any, BinaryIO, Mapping

import numpy as np
import pandas as pd

from ..artifacts import durable_file, read_json, sha256_file, write_json
from ..column_types import applying, raw_file_version, saved_table_version
from ..data_v2 import exact_whole_text, numbers_from_text
from ..tabular_io import MULTI_TABLE_SUFFIXES, PARQUET_SUFFIXES, TABULAR_SUFFIXES, read_table, read_upload
from .source_cache import schema_snapshot
from .specs import DataCastTarget, DataColumnCastValidationError, _SCHEMA_SIDECAR_SUFFIX


_WIDE_INTEGERS = {"Int64": np.dtype("int64"), "UInt64": np.dtype("uint64")}


def read_column_names(path: Path) -> list[str] | None:
    """A tabular artifact's column names without reading its rows; None when the format needs a full read."""

    suffix = path.suffix.lower()
    if suffix == ".csv":
        return [str(column) for column in pd.read_csv(path, nrows=0).columns]
    if suffix in {".parquet", ".pq"}:
        import pyarrow.parquet as parquet

        return [str(name) for name in parquet.read_schema(path).names]
    return None


def recorded_table_options(path: Path) -> dict[str, Any]:
    """The worksheet and orientation a run recorded for its uploaded file.

    A registered upload keeps its original bytes, so these options decide which table it is. Files
    that operations write are already that table and have none.
    """
    if path.parent.name != "raw_snapshot":
        return {}
    from ..lineage.recorded_inputs import RecordedInputError, verify_recorded_inputs
    from ..lineage.run_inputs import RUN_INPUTS_FILENAME, read_run_inputs

    run_root = path.parent.parent
    if not (run_root / RUN_INPUTS_FILENAME).is_file():
        return {}
    inputs = read_run_inputs(run_root)
    form = inputs.get("form") or {}
    options = {"sheet_name": form.get("sheet_name") or None, "transpose": form.get("transpose") == "true"}
    if path.suffix.lower() not in MULTI_TABLE_SUFFIXES:
        options.pop("sheet_name")
        if not options["transpose"]:
            return {}
    try:
        verify_recorded_inputs(run_root.name, read_json(run_root / "run_manifest.json"), inputs)
    except RecordedInputError as exc:
        raise DataColumnCastValidationError(str(exc)) from exc
    return options


def is_uploaded_parquet(path: Path) -> bool:
    """Whether a registered file is a person's own Parquet file, which has no pandas types to restore."""
    from ..lineage.recorded_inputs import holds_uploaded_file

    return (path.suffix.lower() in PARQUET_SUFFIXES and path.parent.name == "raw_snapshot"
            and holds_uploaded_file(path.parent.parent))


def read_typed(source: Path | BinaryIO, suffix: str, dtypes: Mapping[str, str], *,
               sheet_name: str | None = None, date_storage_version=1) -> pd.DataFrame:
    """Read a saved table under its declared types. Text is bound first, since a guess loses digits, and so are wide
    integers: pandas would bring a value that their type cannot hold back into range by changing it."""
    wide = {name: kind for name, kind in dtypes.items() if suffix == ".csv" and kind in _WIDE_INTEGERS}
    text = {name: kind for name, kind in dtypes.items() if kind in ("str", "string")}
    frame = read_table(source, suffix=suffix, sheet_name=sheet_name, column_dtypes={**text, **dict.fromkeys(wide, "str")})
    for name in wide.keys() & set(frame.columns):
        frame[name] = _declared_integers(frame[name], wide[name])
    if type(date_storage_version) is not int or date_storage_version not in (1, 2):
        raise DataColumnCastValidationError("Unknown date storage version. Restore the original table and schema.")
    if date_storage_version == 2:
        for name, dtype in dtypes.items():
            if name in frame and dtype.startswith("datetime64") and str(frame[name].dtype) != dtype:
                try:
                    frame[name] = restored_time(frame[name], dtype)
                except ValueError as exc:
                    raise DataColumnCastValidationError(str(exc)) from exc
    return _restore_types(frame, dtypes)


def restored_time(series, dtype):
    try:
        target = pd.api.types.pandas_dtype(dtype)
        zone = getattr(target, "tz", None)
        if zone is not None and not pd.api.types.is_datetime64_any_dtype(series):
            if not series.dropna().astype("string").str.contains(r"(?:Z|[+-]\d\d:?\d\d)$").all():
                raise ValueError
        parsed = pd.to_datetime(series, format="ISO8601", utc=zone is not None, errors="raise")
        if zone is not None:
            parsed = parsed.dt.tz_convert(zone)
        unit = dtype.split("[", 1)[1].split("]", 1)[0].split(",", 1)[0]
        parsed = parsed.dt.as_unit(unit, round_ok=False)
        if str(parsed.dtype) == dtype and parsed.isna().equals(series.isna()):
            return parsed
    except (TypeError, AttributeError, ValueError, IndexError, KeyError, OverflowError):
        pass
    raise ValueError(f"Cannot restore time column {series.name!r} as {dtype}. Check the time zone and precision "
                     "or restore the original data and its schema.")


def _declared_integers(text: pd.Series, kind: str) -> pd.Series:
    import pyarrow as pa

    declared = _WIDE_INTEGERS[kind]
    try:
        whole = pa.array(text, type=pa.string(), from_pandas=True).cast(getattr(pa, declared.name)())
    except pa.ArrowInvalid:
        bounds = np.iinfo(declared)
        present = text.dropna()
        outside = next(value for value in present if not re.fullmatch(r"-?\d+", value) or not bounds.min <= int(value) <= bounds.max)
        raise DataColumnCastValidationError(_outside(text.name, outside, kind)) from None
    missing = text.isna().to_numpy()
    return pd.Series(pd.arrays.IntegerArray(whole.fill_null(0).to_numpy().copy(), missing.copy()), index=text.index, name=text.name)


def _outside(name: object, value: object, kind: str) -> str:
    return f"Column {str(name)!r} is declared as {kind}, which cannot hold its value {value}. The saved table was changed after it was written."


def _read_frame(path: Path, *, stream: BinaryIO | None = None, literal_column: str | None = None) -> pd.DataFrame:
    """Bind declared text columns before decoding a verified stream to preserve identifiers."""
    suffix = path.suffix.lower()
    if suffix not in TABULAR_SUFFIXES:
        raise DataColumnCastValidationError(
            f"unsupported tabular artifact format: {path.suffix or '<none>'}"
        )
    _, raw = schema_snapshot(_schema_sidecar_path(path), include_bytes=True)
    schema = json.loads(raw.decode("utf-8")) if raw is not None else {}
    dtypes = schema.get("dtypes", {})
    if is_uploaded_parquet(path):
        return read_upload(stream if stream is not None else path, suffix=suffix)
    options = recorded_table_options(path)
    if path.parent.name == "raw_snapshot" and suffix not in PARQUET_SUFFIXES:
        with applying(raw_file_version(path)):
            frame = read_upload(stream if stream is not None else path, suffix=suffix,
                                sheet_name=options.get("sheet_name"), literal_column=literal_column,
                                transposed=bool(options.get("transpose")))
    else:
        with applying(saved_table_version(path)):
            frame = read_typed(stream if stream is not None else path, suffix, dtypes,
                               sheet_name=options.get("sheet_name"), date_storage_version=schema.get("date_storage_version", 1))
    if options.get("transpose"):
        from ..ingestion import transposed_upload

        from ..tabular_io import restore_numeric

        frame = restore_numeric(transposed_upload(frame), literal_column)
    return _restore_types(frame, dtypes)


def read_registered_table(run_root: Path, relative_path: str, content: bytes, *, literal_column=None) -> pd.DataFrame:
    """A run's registered table from its verified bytes, decoded as the run decoded it."""
    return _read_frame(run_root / relative_path, stream=io.BytesIO(content), literal_column=literal_column)


def read_verified_parquet_head(path: Path, digest: str, limit: int) -> pd.DataFrame:
    from pyarrow.parquet import ParquetFile
    from .source_cache import load_verified_frame, workflow_source_scope

    schema = _schema_sidecar_path(path)

    def decode(stream):
        _, raw = schema_snapshot(schema, include_bytes=True)
        dtypes = json.loads(raw).get("dtypes", {}) if raw is not None else {}
        if is_uploaded_parquet(path):
            return read_upload(stream, suffix=path.suffix, nrows=limit)
        batch = next(ParquetFile(stream).iter_batches(batch_size=limit, use_threads=False), None)
        if batch is None or batch.num_rows != limit:
            raise ValueError("incomplete dataset prefix")
        return _restore_types(batch.to_pandas(), dtypes)

    with workflow_source_scope(enabled=False):
        return load_verified_frame(path, schema, digest, decode, cached=False)[1]


def _restore_types(frame, dtypes):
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
        converted = series.astype(dtype)
    except (TypeError, ValueError):
        return series
    if all(pd.api.types.is_integer_dtype(kind) or pd.api.types.is_float_dtype(kind) for kind in (series.dtype, converted.dtype)):
        _refuse_changed_integers(series, converted, dtype)
    return converted


def _refuse_changed_integers(series: pd.Series, converted: pd.Series, dtype: str) -> None:
    """An integer type keeps the low bits of a value it cannot hold, and the whole part of a decimal."""
    if not pd.api.types.is_integer_dtype(converted.dtype):
        return
    changed = ((converted != series) | ((converted < 0) != (series < 0))).fillna(False).to_numpy(dtype=bool)
    if changed.any():
        raise DataColumnCastValidationError(_outside(series.name, series.iloc[int(changed.argmax())], dtype))


def _frame_dtypes(frame: pd.DataFrame) -> dict[str, str]:
    return {str(name): str(frame[name].dtype) for name in frame.columns}


def date_storage(dtypes, fmt="csv"):
    if fmt == "csv" and any(str(t).startswith("datetime64") for t in dtypes):
        return {"date_storage_version": 2}
    return {}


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
    version = date_storage(schema["dtypes"].values(), fmt)
    if version and data_path.exists() and existing_schema and read_json(sidecar) == schema:
        raise DataColumnCastValidationError(
            "A previous result used an earlier time format. Create a new operation from the original data.")
    schema.update(version)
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
        converted = numbers_from_text(series)
        if pd.api.types.is_float_dtype(converted) and converted.abs().max() >= 2**53:
            exact = exact_whole_text(series)
            converted = converted if exact is None else exact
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

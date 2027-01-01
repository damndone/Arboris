from __future__ import annotations

import os
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory

import pandas as pd

from .artifacts import register_artifact
from .column_types import LOSSY, version_in_force
from .config import WorkbenchConfig
from .lineage.recorded_inputs import holds_uploaded_file
from .lineage.upload_store import UploadHashMismatch, copy_upload
from .tabular_io import (PARQUET_SUFFIXES, STATISTICAL_FORMATS, TYPED_SUFFIXES,
                         keep_codes, read_upload, refuse_transpose, restore_numeric, workbook_frame)


def _ensure_unique_basenames(paths: list[Path]) -> None:
    seen: set[str] = set()
    duplicates: set[str] = set()
    for path in paths:
        if path.name in seen:
            duplicates.add(path.name)
        seen.add(path.name)
    if duplicates:
        names = ", ".join(sorted(duplicates))
        raise ValueError(f"duplicate input filenames are not allowed: {names}")


_NUMERIC_HINT_TOKENS = frozenset({
    "year", "month", "age", "miles", "density", "score", "count",
    "claims", "days", "number", "num", "amount", "rate", "price",
    "cost", "value", "size", "weight", "volume", "sum",
})


def _coerce_datetime_to_numeric(frame: pd.DataFrame) -> None:
    if version_in_force() != LOSSY:
        return
    for col in frame.columns:
        if not pd.api.types.is_datetime64_any_dtype(frame[col]):
            continue
        if not any(token in col.lower() for token in _NUMERIC_HINT_TOKENS):
            continue
        numeric = pd.to_numeric(frame[col], errors="coerce")
        good = numeric.notna().sum()
        total = len(numeric)
        if total > 0 and (good / total) >= 0.9:
            frame[col] = numeric


# An .xlsx is a zip of XML. Spreadsheet XML deflates about 5-30x; a decompression
# bomb reaches 1000x. Checked before any parser opens the archive (2026-11-06 risk
# review, finding 4).
MAX_ARCHIVE_MEMBERS = 10_000
MAX_ARCHIVE_UNCOMPRESSED_BYTES = 4 * 1024**3
MAX_COMPRESSION_RATIO = 250
_RATIO_CHECKED_FROM_BYTES = 1024**2


def check_spreadsheet_archive(path: Path) -> None:
    """Refuse an .xlsx whose archive could exhaust memory when parsed."""

    try:
        with zipfile.ZipFile(path) as archive:
            members = archive.infolist()
    except zipfile.BadZipFile as exc:
        raise ValueError(f"not a readable .xlsx archive: {path.name}") from exc
    if len(members) > MAX_ARCHIVE_MEMBERS:
        raise ValueError(f"excel archive has too many parts: {path.name}")
    if sum(member.file_size for member in members) > MAX_ARCHIVE_UNCOMPRESSED_BYTES:
        raise ValueError(f"excel archive expands beyond the size limit: {path.name}")
    for member in members:
        if (member.file_size >= _RATIO_CHECKED_FROM_BYTES
                and member.file_size > MAX_COMPRESSION_RATIO * max(member.compress_size, 1)):
            raise ValueError(f"excel archive part {member.filename} exceeds the compression ratio limit: {path.name}")


def transposed_upload(frame: pd.DataFrame) -> pd.DataFrame:
    """Rows become columns; the first column's values name them."""

    frame = frame.transpose()
    frame.columns = frame.iloc[0]
    return frame.iloc[1:].reset_index(drop=True)


def _read_frame(
    path: Path,
    config: WorkbenchConfig,
    sheet_name: str | None = None,
    transpose: bool = False,
    *, literal_column: str | None = None,
) -> pd.DataFrame:
    if transpose:
        refuse_transpose(path.suffix)
    frame, truncated = read_frame_bounded(
        path,
        max_rows=config.max_rows,
        max_excel_sheets=config.max_excel_sheets,
        sheet_name=sheet_name,
        **({"literal_column": literal_column, "transposed": transpose} if literal_column else {}),
    )
    if truncated:
        raise ValueError(f"row count exceeds limit: {path.name}")
    return restore_numeric(transposed_upload(frame), literal_column) if transpose else frame


def read_frame_bounded(
    path: Path,
    *,
    max_rows: int,
    max_excel_sheets: int = 32,
    sheet_name: str | None = None,
    file_suffix: str | None = None,
    literal_column: str | None = None,
    transposed: bool = False,
) -> tuple[pd.DataFrame, bool]:
    """Read a supported tabular source with an explicit, observable row cap.

    The extra sentinel row makes truncation visible to inspection callers. It
    is deliberately read-only and does not accept a client-provided path
    policy; callers must resolve the path from a verified project identity.
    """

    if type(max_rows) is not int or max_rows < 1:
        raise ValueError("max_rows must be a positive integer")
    if type(max_excel_sheets) is not int or max_excel_sheets < 1:
        raise ValueError("max_excel_sheets must be a positive integer")
    suffix = (file_suffix or path.suffix).lower()
    if suffix == ".csv":
        options = {"literal_column": literal_column, "transposed": transposed} if literal_column else {}
        frame = read_upload(path, suffix=suffix, nrows=max_rows + 1, **options)
    elif suffix in {".xlsx", ".xls"}:
        if suffix == ".xlsx":
            check_spreadsheet_archive(path)
        with pd.ExcelFile(path) as excel:
            if len(excel.sheet_names) > max_excel_sheets:
                raise ValueError(f"excel sheet count exceeds limit: {path.name}")
            target_sheet = sheet_name if sheet_name else excel.sheet_names[0]
            frame = workbook_frame(excel, target_sheet, max_rows + 1, literal_column, transposed)
            frame = keep_codes(frame, path, suffix=suffix, nrows=max_rows + 1, sheet_name=target_sheet, workbook=excel)
            if literal_column and not transposed:
                restore_numeric(frame, literal_column)
        _coerce_datetime_to_numeric(frame)
    elif suffix in STATISTICAL_FORMATS:
        # Labels are not read here: they already travel with the run as
        # declared labels (see run_service._statistical_file_labels).
        frame = read_upload(path, suffix=suffix, nrows=max_rows + 1)
        _coerce_datetime_to_numeric(frame)
    elif suffix in TYPED_SUFFIXES:
        frame = read_upload(path, suffix=suffix, nrows=max_rows + 1, sheet_name=sheet_name)
    else:
        raise ValueError(f"unsupported file type: {path.suffix}")
    truncated = len(frame) > max_rows
    return frame.iloc[:max_rows].copy(), truncated


class VerifiedDatasetError(ValueError):
    def __init__(self, code, message):
        self.code = code
        super().__init__(message)


def read_verified_dataset_parquet(
    path: Path, run_root: Path, config: WorkbenchConfig, *, limit: int | None = None, raw_sha256: str | None = None,
) -> tuple[pd.DataFrame, bool]:
    """Read an internal run snapshot only through the matching registered dataset."""
    from pyarrow.parquet import ParquetFile
    from .artifacts import sha256_file
    from .data_operations.frames import read_verified_parquet_head
    from .data_operations.casts import read_verified_table
    from .data_operations.graph import locate_source
    from .services.server_run_artifacts import read_saved_run_inputs

    if limit is not None and (type(limit) is not int or limit < 1):
        raise ValueError("max_rows must be a positive integer")
    if path.stat().st_size > config.max_single_file_gb * 1024**3:
        raise VerifiedDatasetError("PARQUET_BYTE_LIMIT", "file exceeds size limit")
    inputs = read_saved_run_inputs(run_root)
    binding = inputs.get("dataset_source") if isinstance(inputs, dict) else None
    if not isinstance(binding, dict):
        raise VerifiedDatasetError("PARQUET_BINDING_INVALID", "parquet input requires a verified dataset source")
    digest = sha256_file(path)
    if raw_sha256 is not None and digest != raw_sha256:
        raise VerifiedDatasetError("RAW_ARTIFACT_HASH_MISMATCH", "raw parquet artifact digest changed")
    upload = inputs.get("upload")
    if not isinstance(upload, dict) or digest != upload.get("sha256"):
        raise VerifiedDatasetError("PARQUET_UPLOAD_MISMATCH", "parquet input does not match the pinned run upload")
    try:
        rows = ParquetFile(path).metadata.num_rows
    except (OSError, ValueError) as exc:
        raise VerifiedDatasetError("PARQUET_METADATA_INVALID", "cannot verify parquet metadata") from exc
    if rows > config.max_rows:
        raise VerifiedDatasetError("PARQUET_ROW_LIMIT", "row count exceeds limit")
    truncated = limit is not None and rows > limit
    try:
        _, _, _, artifact, registered = locate_source(
            run_root.parent.parent, str(binding.get("source_run_id", "")), str(binding.get("op_node_id", "")))
        if artifact["artifact_id"] != binding.get("source_artifact_id"):
            raise VerifiedDatasetError("PARQUET_BINDING_INVALID", "source artifact is not owned by the selected dataset node")
        if artifact.get("sha256") != digest or binding.get("source_sha256", digest) != digest:
            raise VerifiedDatasetError("PARQUET_BINDING_INVALID", "parquet input does not match its registered dataset source")
        frame = (read_verified_parquet_head(registered, digest, limit) if truncated
                 else read_verified_table(registered, digest)[1])
    except VerifiedDatasetError:
        raise
    except (KeyError, ValueError, OSError, TypeError) as exc:
        raise VerifiedDatasetError("PARQUET_BINDING_INVALID", "could not verify the registered dataset source") from exc
    if len(frame) != (limit if truncated else rows):
        raise VerifiedDatasetError("PARQUET_ROW_MISMATCH", "parquet row count does not match its metadata")
    return frame, truncated


def _read_verified_dataset_parquet(path: Path, run_root: Path, config: WorkbenchConfig) -> pd.DataFrame:
    return read_verified_dataset_parquet(path, run_root, config)[0]


def ingest_files(
    paths: list[Path],
    run_root: Path,
    config: WorkbenchConfig,
    sheet_name: str | None = None,
    transpose: bool = False,
    *,
    expected_upload_sha: str | None = None,
    literal_column: str | None = None,
) -> dict[str, pd.DataFrame]:
    if len(paths) > config.max_upload_files:
        raise ValueError(
            f"upload file count exceeds limit: {len(paths)} > {config.max_upload_files}"
        )
    _ensure_unique_basenames(paths)
    frames: dict[str, pd.DataFrame] = {}
    for path in paths:
        size_gb = path.stat().st_size / (1024**3)
        if size_gb > config.max_single_file_gb:
            raise ValueError(f"file exceeds size limit: {path.name}")
        target = run_root / "raw_snapshot" / path.name
        resolved_target = target.resolve()
        raw_snapshot_root = (run_root / "raw_snapshot").resolve()
        try:
            resolved_target.relative_to(raw_snapshot_root)
        except ValueError as exc:
            raise ValueError(f"raw snapshot path must stay inside raw_snapshot: {path.name}") from exc
        if resolved_target.exists():
            raise ValueError(f"raw snapshot already exists: {path.name}")
        with TemporaryDirectory(dir=raw_snapshot_root) as scratch:
            staged = Path(scratch) / path.name
            copy_upload(path, staged)
            if staged.stat().st_size > config.max_single_file_gb * 1024**3:
                raise ValueError(f"file exceeds size limit: {path.name}")
            if path.suffix.lower() in PARQUET_SUFFIXES and not holds_uploaded_file(run_root):
                if transpose or sheet_name:
                    raise ValueError("verified dataset parquet cannot apply upload table transforms")
                frame = _read_verified_dataset_parquet(staged, run_root, config)
            else:
                options = {"literal_column": literal_column} if literal_column else {}
                frame = _read_frame(staged, config, sheet_name, transpose, **options)
            os.link(staged, target)
        record = register_artifact(
            run_root, f"raw_{path.name}", target, "raw_data", "ingestion", []
        )
        if not frames and expected_upload_sha is not None and record.sha256 != expected_upload_sha:
            raise UploadHashMismatch(f"Raw snapshot differs from the registered upload: {path.name}")
        frames[path.name] = frame
    return frames

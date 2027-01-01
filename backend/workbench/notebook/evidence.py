"""Bounded, source-bound Data Evidence Packs for Notebook planning.

Evidence is a read-only projection. It can explain why an option was proposed,
but it cannot create a Draft, Run, Artifact, or Graph mutation. Paths are
resolved only from a persisted raw-data artifact or a content-addressed upload;
the serialized pack never contains the resolved path or raw file bytes.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import math
from pathlib import Path
from typing import Any, Mapping

import pandas as pd

from ..artifacts import read_json, sha256_file
from ..canonical import sha256_canonical
from ..column_types import applying, raw_file_version
from ..data_v2 import duplicate_count, missing_count
from ..config import load_config
from ..data_operations.frames import recorded_table_options
from ..ingestion import read_frame_bounded, read_verified_dataset_parquet
from ..lineage.recorded_inputs import holds_uploaded_file
from ..lineage.upload_store import verify_upload
from ..tabular_io import PARQUET_SUFFIXES


MAX_SOURCE_ROWS = 100_000
MAX_FORECAST_ROWS = 20_000
FORECAST_INSPECTION = "forecast_rolling_origin.v1"
MAX_SAMPLE_ROWS = 10
MAX_SAMPLE_COLUMNS = 8
MAX_CELL_CHARS = 128
MAX_RECORD_BYTES = 16 * 1024
MAX_PACK_BYTES = 48 * 1024

COMPARISON_INSPECTIONS = frozenset({"profile.v1", "quality.v1", "time_index.v1", "sample.v1"})


def comparison_evidence_pack(pack: DataEvidencePackV1) -> DataEvidencePackV1:
    """Select citable original records; never rewrite their immutable hashes."""
    return DataEvidencePackV1(pack.source_id, tuple(
        record for record in pack.records if record.inspection_id in COMPARISON_INSPECTIONS
    ), pack.pack_omissions)


def comparison_evidence_payload(pack: DataEvidencePackV1) -> dict[str, Any]:
    """Model-only projection. result_hash always identifies the ORIGINAL record.

    The projection hash identifies what was displayed. Raw packs remain intact
    on disk; omitting paired sample values also prevents recomputing a fit from
    the supposedly blinded input. New inspection fields are excluded by default.
    """
    fields = {
        "profile.v1": {"row_count", "source_rows_capped", "columns"},
        "quality.v1": {"row_count", "duplicate_row_count", "missing_counts"},
        "time_index.v1": {"candidate_column", "ordered", "duplicate_count", "gap_count", "regular"},
        "sample.v1": {"columns", "row_count"},
    }
    payload = comparison_evidence_pack(pack).to_dict()
    for record in payload["records"]:
        observations = record["observations"]
        record["observations"] = {key: value for key, value in observations.items() if key in fields[record["inspection_id"]]}
        if "columns" in record["observations"]:
            record["observations"]["columns"] = [
                {key: column[key] for key in ("name", "dtype", "row_count", "missing_count", "unique_count") if key in column}
                if isinstance(column, dict) else column
                for column in observations["columns"]
            ]
        record["metrics"] = {}
        record["warnings"] = []
    payload["projection_profile"] = "result-blind-evidence/v1"
    payload["hash_semantics"] = "result_hash and pack hashes refer to original evidence, not this projection"
    payload["projection_hash"] = "sha256:" + sha256_canonical(payload)
    return payload


class EvidenceError(ValueError):
    """Base for typed, fail-closed inspection errors."""

    code = "EVIDENCE_ERROR"


class UnsupportedEvidenceSource(EvidenceError):
    code = "UNSUPPORTED_SOURCE"


@dataclass(frozen=True)
class RunSource:
    run_id: str

    def __post_init__(self) -> None:
        _require_pathless(self.run_id, "run_id")

    @property
    def kind(self) -> str:
        return "run"


@dataclass(frozen=True)
class DatasetSource:
    upload_sha256: str
    filename: str
    sheet_names: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        _require_pathless(self.upload_sha256, "upload_sha256")
        if not self.filename or Path(self.filename).name != self.filename:
            raise ValueError("filename must be a safe basename")
        if not isinstance(self.sheet_names, tuple):
            raise ValueError("sheet_names must be a tuple")

    @property
    def kind(self) -> str:
        return "dataset"


@dataclass(frozen=True)
class InspectionRequest:
    inspection_id: str
    target_ref: str
    arguments: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.inspection_id or not isinstance(self.inspection_id, str):
            raise ValueError("inspection_id must be nonempty")
        if not self.target_ref or not isinstance(self.target_ref, str):
            raise ValueError("target_ref must be nonempty")
        if not isinstance(self.arguments, Mapping):
            raise ValueError("arguments must be a mapping")
        json.dumps(dict(self.arguments), ensure_ascii=False, allow_nan=False)


@dataclass(frozen=True)
class EvidenceRecord:
    evidence_id: str
    inspection_id: str
    source_refs: tuple[str, ...]
    protocol_version: str
    status: str
    observations: dict[str, Any] = field(default_factory=dict)
    metrics: dict[str, Any] = field(default_factory=dict)
    warnings: tuple[str, ...] = ()
    omissions: tuple[dict[str, Any], ...] = ()
    failure_code: str | None = None
    result_hash: str = ""

    def __post_init__(self) -> None:
        if self.status not in {"completed", "partial", "failed"}:
            raise ValueError("evidence status is invalid")
        if self.failure_code is not None and self.status != "failed":
            raise ValueError("failure_code is only valid for failed evidence")

    def _content(self) -> dict[str, Any]:
        return {
            "evidence_id": self.evidence_id,
            "inspection_id": self.inspection_id,
            "source_refs": list(self.source_refs),
            "protocol_version": self.protocol_version,
            "status": self.status,
            "observations": self.observations,
            "metrics": self.metrics,
            "warnings": list(self.warnings),
            "omissions": list(self.omissions),
            "failure_code": self.failure_code,
        }

    def matches_reference(self, ref) -> bool:
        return (self.evidence_id == ref.evidence_id and self.result_hash == ref.result_hash
                and tuple(self.source_refs) == tuple(ref.source_refs))

    def to_dict(self) -> dict[str, Any]:
        value = self._content()
        value["result_hash"] = self.result_hash or _hash(value)
        return value


@dataclass(frozen=True)
class DataEvidencePackV1:
    source_id: str
    records: tuple[EvidenceRecord, ...]
    pack_omissions: tuple[dict[str, Any], ...] = ()
    schema_version: str = "data-evidence-pack/v1"

    def completed_columns(self) -> tuple[str, ...]:
        return tuple(sorted({
            item["name"] for record in self.records
            if record.status == "completed" and isinstance(record.observations, Mapping)
            for item in (record.observations.get("columns") or ())
            if isinstance(item, Mapping) and isinstance(item.get("name"), str) and item["name"]
        }))

    def completed_refs(self):
        return [{"evidence_id": r.evidence_id, "result_hash": r.result_hash, "source_refs": list(r.source_refs)}
                for r in self.records if r.status == "completed"]

    def matches_projection(self, projection, head) -> bool:
        """Verify server-issued inspection records without re-reading the dataset."""
        if not projection or not self.records:
            return False
        if self.source_id == "unsupported":
            if any(r.status != "failed" for r in self.records):
                return False
        elif projection.get("kind") == "run":
            if self.source_id != f"run:{projection.get('run_id') or head}":
                return False
        elif projection.get("kind") != "dataset" or self.source_id != f"dataset:{projection.get('upload_sha256')}":
            return False
        for record in self.records:
            content = record._content()
            key = content.pop("evidence_id")
            if _record_identity(content) != (key, record.result_hash):
                return False
            if not record.source_refs:
                return False
            for ref in record.source_refs:
                if not isinstance(ref, str) or (ref != _profile_ref(self.source_id) and ref.partition(":")[2] != self.source_id):
                    return False
        return True

    @property
    def content_hash(self) -> str:
        return _hash(self._content())

    @property
    def evidence_pack_hash(self) -> str:
        return self.content_hash

    def _content(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "source_id": self.source_id,
            "records": [record.to_dict() for record in self.records],
            "pack_omissions": list(self.pack_omissions),
        }

    def to_dict(self) -> dict[str, Any]:
        value = self._content()
        value["content_hash"] = value["evidence_pack_hash"] = _hash(value)
        return value


@dataclass(frozen=True)
class _ResolvedSource:
    source_id: str
    path: Path
    suffix: str
    sheet_name: str | None = None
    parquet: tuple[pd.DataFrame, bool] | None = field(default=None, repr=False, compare=False)


def _require_pathless(value: str, label: str) -> None:
    if not isinstance(value, str) or not value or value in {".", ".."} or "/" in value or "\\" in value:
        raise ValueError(f"{label} must be pathless")


def _hash(value: Any) -> str:
    return "sha256:" + sha256_canonical(value)


def _record_identity(content):
    digest = _hash(content)
    return f"evidence:{digest.removeprefix('sha256:')}", digest


def _profile_ref(source_id):
    return f"dataset_profile:{source_id.removeprefix('run:').removeprefix('dataset:')}"


def _canonical_size(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8"))


def _inspection_cap(inspection_id):
    return MAX_FORECAST_ROWS if inspection_id == FORECAST_INSPECTION else MAX_SOURCE_ROWS


def _source_identity(project_root: Path, source: RunSource | DatasetSource, requests=()) -> _ResolvedSource:
    if isinstance(source, RunSource):
        run_root = (project_root / "runs" / source.run_id).resolve()
        if not run_root.is_dir():
            raise EvidenceError("RUN_NOT_FOUND")
        index_path = run_root / "artifacts_index.json"
        try:
            index = read_json(index_path)
        except (OSError, ValueError) as exc:
            raise EvidenceError("RAW_ARTIFACT_INDEX_UNAVAILABLE") from exc
        artifacts = index.get("artifacts") if isinstance(index, dict) else None
        matches = [item for item in artifacts or () if isinstance(item, dict) and item.get("artifact_type") == "raw_data"]
        if len(matches) != 1:
            raise EvidenceError("RAW_ARTIFACT_NOT_UNIQUE")
        artifact = matches[0]
        relative = artifact.get("path")
        if not isinstance(relative, str) or not relative or Path(relative).is_absolute():
            raise EvidenceError("RAW_ARTIFACT_PATH_INVALID")
        path = (run_root / relative).resolve()
        try:
            path.relative_to(run_root)
        except ValueError as exc:
            raise EvidenceError("RAW_ARTIFACT_OUTSIDE_RUN") from exc
        if not path.is_file():
            raise EvidenceError("RAW_ARTIFACT_MISSING")
        expected_hash = artifact.get("sha256")
        if path.suffix.lower() in PARQUET_SUFFIXES and not holds_uploaded_file(run_root):
            if not expected_hash or (run_root / relative) != path or run_root != project_root.resolve() / "runs" / source.run_id:
                raise EvidenceError("RAW_ARTIFACT_PATH_OR_HASH_INVALID")
            limits = []
            for request in requests:
                if request.target_ref != "run:active" or request.inspection_id not in INSPECTION_IDS:
                    continue
                cap = _inspection_cap(request.inspection_id)
                requested = request.arguments.get("max_rows", cap)
                if type(requested) is int and requested > 0:
                    limits.append(min(requested, cap))
            preview = read_verified_dataset_parquet(
                path, run_root, load_config(project_root / "config.yml"), limit=max(limits), raw_sha256=expected_hash,
            ) if limits else None
            return _ResolvedSource(f"run:{source.run_id}", path, ".parquet", parquet=preview)
        if expected_hash and sha256_file(path) != expected_hash:
            raise EvidenceError("RAW_ARTIFACT_HASH_MISMATCH")
        try:
            sheet_name = recorded_table_options(path).get("sheet_name")
        except ValueError as exc:
            raise EvidenceError("RAW_ARTIFACT_RECORD_INVALID") from exc
        return _ResolvedSource(f"run:{source.run_id}", path, path.suffix.lower(), sheet_name)
    if isinstance(source, DatasetSource):
        path = verify_upload(project_root, source.upload_sha256)
        sheet_name = source.sheet_names[0] if source.sheet_names else None
        return _ResolvedSource(f"dataset:{source.upload_sha256}", path, Path(source.filename).suffix.lower(), sheet_name)
    raise UnsupportedEvidenceSource("source must be RunSource or DatasetSource")


def _read_source(source: _ResolvedSource, inspection_id: str, arguments: Mapping[str, Any]) -> tuple[pd.DataFrame, list[dict[str, Any]]]:
    cap = _inspection_cap(inspection_id)
    requested = arguments.get("max_rows", cap)
    if type(requested) is not int or requested < 1:
        raise EvidenceError("BUDGET_INVALID")
    omissions: list[dict[str, Any]] = []
    limit = min(requested, cap)
    if requested > cap:
        omissions.append({"section": inspection_id, "included_count": cap, "available_count": requested, "reason": "inspection_input_cap"})
    if source.parquet is not None:
        sample, capped = source.parquet
        frame, truncated = sample.iloc[:limit], capped or len(sample) > limit
    else:
        with applying(raw_file_version(source.path)):
            frame, truncated = read_frame_bounded(
                source.path, max_rows=limit, sheet_name=source.sheet_name, file_suffix=source.suffix
            )
    if truncated:
        omissions.append({"section": inspection_id, "included_count": limit, "available_count": None, "reason": "source_row_cap"})
    return frame, omissions


def _record(
    request: InspectionRequest,
    source: _ResolvedSource,
    *,
    source_refs: tuple[str, ...],
    protocol: str,
    status: str = "completed",
    observations: dict[str, Any] | None = None,
    metrics: dict[str, Any] | None = None,
    warnings: tuple[str, ...] = (),
    omissions: list[dict[str, Any]] | None = None,
    failure_code: str | None = None,
) -> EvidenceRecord:
    content = {
        "inspection_id": request.inspection_id,
        "source_refs": list(source_refs),
        "protocol_version": protocol,
        "status": status,
        "observations": observations or {},
        "metrics": metrics or {},
        "warnings": list(warnings),
        "omissions": list(omissions or []),
        "failure_code": failure_code,
    }
    key, digest = _record_identity(content)
    return EvidenceRecord(
        evidence_id=key,
        inspection_id=request.inspection_id,
        source_refs=source_refs,
        protocol_version=protocol,
        status=status,
        observations=observations or {},
        metrics=metrics or {},
        warnings=warnings,
        omissions=tuple(omissions or ()),
        failure_code=failure_code,
        result_hash=digest,
    )


def _failure(request: InspectionRequest, source_id: str, code: str, detail: str | None = None) -> EvidenceRecord:
    warnings = (detail,) if detail else ()
    return _record(
        request,
        _ResolvedSource(source_id, Path("."), ""),
        source_refs=(f"inspection_failure:{source_id}",),
        protocol="inspection-error/v1",
        status="failed",
        warnings=warnings,
        failure_code=code,
    )


def _profile(request: InspectionRequest, source: _ResolvedSource) -> EvidenceRecord:
    frame, omissions = _read_source(source, request.inspection_id, request.arguments)
    columns = []
    for name in frame.columns:
        series = frame[name]
        columns.append({
            "name": str(name),
            "dtype": str(series.dtype),
            "row_count": int(len(series)),
            "missing_count": int(series.isna().sum()),
            "unique_count": int(series.nunique(dropna=True)),
        })
    source_refs = (_profile_ref(source.source_id),)
    observations = {"row_count": int(len(frame)), "columns": columns, "source_rows_capped": bool(omissions)}
    record = _record(request, source, source_refs=source_refs, protocol="profile/v1", status="partial" if omissions else "completed", observations=observations, omissions=omissions)
    if _canonical_size(record.to_dict()) <= MAX_RECORD_BYTES:
        return record
    ordered = sorted(columns, key=lambda item: str(item.get("name", "")))
    while ordered:
        ordered.pop()
        profile_omissions = list(omissions) + [{"section": "profile.columns", "included_count": len(ordered), "available_count": len(columns), "reason": "record_budget_exceeded"}]
        candidate = _record(request, source, source_refs=source_refs, protocol="profile/v1", status="partial", observations={"row_count": int(len(frame)), "columns": ordered, "source_rows_capped": bool(omissions)}, omissions=profile_omissions)
        if _canonical_size(candidate.to_dict()) <= MAX_RECORD_BYTES:
            return candidate
    return _fit_record(record)


def _quality(request: InspectionRequest, source: _ResolvedSource) -> EvidenceRecord:
    frame, omissions = _read_source(source, request.inspection_id, request.arguments)
    missing = {str(name): value for name, series in frame.items() if (value := missing_count(series))}
    observations = {"row_count": len(frame), "duplicate_row_count": duplicate_count(frame), "missing_counts": missing}
    return _record(request, source, source_refs=(f"quality:{source.source_id}",), protocol="quality/v1", status="partial" if omissions else "completed", observations=observations, omissions=omissions)


def _time_index(request: InspectionRequest, source: _ResolvedSource) -> EvidenceRecord:
    frame, omissions = _read_source(source, request.inspection_id, request.arguments)
    candidate = None
    parsed = None
    for name in frame.columns:
        lowered = str(name).lower()
        if not any(token in lowered for token in ("date", "time", "when", "period", "timestamp", "index")):
            continue
        converted = pd.to_datetime(frame[name], errors="coerce")
        if len(frame) and converted.notna().mean() >= 0.8:
            candidate, parsed = str(name), converted
            break
    observations: dict[str, Any] = {"candidate_column": candidate, "ordered": None, "duplicate_count": None, "gap_count": None}
    if candidate is not None and parsed is not None:
        values = parsed.dropna()
        diffs = values.sort_values().diff().dropna()
        observations.update({"ordered": bool(values.is_monotonic_increasing), "duplicate_count": int(values.duplicated().sum()), "gap_count": int((diffs > diffs.median()).sum()) if len(diffs) and diffs.median() > pd.Timedelta(0) else 0})
    return _record(request, source, source_refs=(f"time_index:{source.source_id}",), protocol="time-index/v1", status="partial" if omissions else "completed", observations=observations, omissions=omissions)


_IDENTIFIER_TOKENS = ("id", "uuid", "email", "phone", "ssn", "account", "patient", "user")


def _is_private_sample_column(name: str, series: pd.Series) -> bool:
    lowered = name.lower()
    if any(token in lowered.split("_") for token in _IDENTIFIER_TOKENS) or any(token in lowered for token in ("email", "phone", "uuid")):
        return True
    if pd.api.types.is_object_dtype(series) or pd.api.types.is_string_dtype(series):
        values = series.dropna().astype(str)
        if len(values) and (values.str.len().mean() > 48 or values.nunique() / len(values) > 0.8):
            return True
    return False


def _safe_cell(value: Any) -> Any:
    if pd.isna(value):
        return None
    if hasattr(value, "isoformat"):
        value = value.isoformat()
    if hasattr(value, "item"):
        value = value.item()
    if isinstance(value, str):
        return str(value)[:MAX_CELL_CHARS]
    if isinstance(value, (int, float, bool)) or value is None:
        return value if not isinstance(value, float) or math.isfinite(value) else None
    return str(value)[:MAX_CELL_CHARS]


def _sample(request: InspectionRequest, source: _ResolvedSource) -> EvidenceRecord:
    frame, omissions = _read_source(source, request.inspection_id, request.arguments)
    safe_columns = [str(name) for name in frame.columns if not _is_private_sample_column(str(name), frame[name])]
    if len(safe_columns) > MAX_SAMPLE_COLUMNS:
        omissions.append({"section": "sample.columns", "included_count": MAX_SAMPLE_COLUMNS, "available_count": len(safe_columns), "reason": "sample_column_cap"})
    safe_columns = safe_columns[:MAX_SAMPLE_COLUMNS]
    rows = [{column: _safe_cell(row[column]) for column in safe_columns} for _, row in frame.head(MAX_SAMPLE_ROWS).iterrows()]
    observations = {"columns": safe_columns, "rows": rows}
    return _record(request, source, source_refs=(f"sample:{source.source_id}",), protocol="sample/v1", status="partial" if omissions else "completed", observations=observations, omissions=omissions)


def _forecast_capability(arguments: Mapping[str, Any], capabilities: Mapping[str, Any] | None) -> tuple[dict[str, Any] | None, str | None]:
    capability_id = arguments.get("capability_id", "forecast.v1")
    declared = (capabilities or {}).get(capability_id) if isinstance(capabilities, Mapping) else None
    if not isinstance(declared, Mapping):
        return None, "CAPABILITY_NOT_REGISTERED"
    for key in ("cohort", "protocol_version", "horizon", "folds"):
        if key in arguments and declared.get(key) != arguments[key]:
            return None, "CAPABILITY_PROTOCOL_MISMATCH"
    if declared.get("cohort") != arguments.get("cohort") or declared.get("protocol_version") != arguments.get("protocol_version"):
        return None, "CAPABILITY_PROTOCOL_MISMATCH"
    return dict(declared), None


def _forecast(request: InspectionRequest, source: _ResolvedSource, capabilities: Mapping[str, Any] | None) -> EvidenceRecord:
    declared, error = _forecast_capability(request.arguments, capabilities)
    if error:
        return _failure(request, source.source_id, error)
    frame, omissions = _read_source(source, request.inspection_id, request.arguments)
    target = request.arguments.get("target_column")
    if not isinstance(target, str) or target not in frame.columns:
        return _failure(request, source.source_id, "TARGET_NOT_FOUND")
    horizon = int(request.arguments.get("horizon", declared.get("horizon", 1)))
    folds = int(request.arguments.get("folds", declared.get("folds", 1)))
    values = pd.to_numeric(frame[target], errors="coerce").dropna().tolist()
    if horizon < 1 or folds < 1 or len(values) < folds * horizon + 1:
        return _failure(request, source.source_id, "FORECAST_PROBE_INSUFFICIENT_ROWS")
    errors: list[float] = []
    for fold in range(folds):
        train_end = len(values) - (folds - fold) * horizon
        train = values[:train_end]
        actual = values[train_end:train_end + horizon]
        baseline = float(train[-1])
        errors.extend(abs(float(item) - baseline) for item in actual)
    mae = sum(errors) / len(errors)
    rmse = math.sqrt(sum(error * error for error in errors) / len(errors))
    return _record(request, source, source_refs=(f"forecast_rolling_origin:{source.source_id}",), protocol=str(declared["protocol_version"]), status="partial" if omissions else "completed", observations={"folds": folds, "horizon": horizon, "cohort": declared["cohort"]}, metrics={"mae": mae, "rmse": rmse}, omissions=omissions)


INSPECTIONS = {
    "profile.v1": _profile,
    "quality.v1": _quality,
    "time_index.v1": _time_index,
    "sample.v1": _sample,
}


INSPECTION_IDS = (*INSPECTIONS, FORECAST_INSPECTION)


def _fit_record(record: EvidenceRecord) -> EvidenceRecord:
    if _canonical_size(record.to_dict()) <= MAX_RECORD_BYTES:
        return record
    omissions = list(record.omissions) + [{"section": record.inspection_id, "included_count": 0, "available_count": None, "reason": "record_budget_exceeded"}]
    return _record(InspectionRequest(record.inspection_id, "bounded", {}), _ResolvedSource("bounded", Path("."), ""), source_refs=record.source_refs, protocol=record.protocol_version, status="partial", observations={}, metrics={}, warnings=record.warnings, omissions=omissions)


def _trace_failure(trace, record):
    trace.emit("evidence.inspection.failed", payload={
        "inspection_id": record.inspection_id, "failure_code": record.failure_code or "INSPECTION_FAILED",
        "evidence_id": record.evidence_id,
    })


def compile_evidence_pack(
    project_root: Path | str,
    *,
    source: RunSource | DatasetSource | Path,
    requests: tuple[InspectionRequest, ...],
    capabilities: Mapping[str, Any] | None = None,
    trace: Any | None = None,
) -> DataEvidencePackV1:
    """Execute only registered, bounded inspections and return an immutable pack."""

    root = Path(project_root)
    if not isinstance(requests, tuple):
        requests = tuple(requests)
    try:
        resolved = _source_identity(root, source, requests)  # type: ignore[arg-type]
    except (EvidenceError, UnsupportedEvidenceSource, FileNotFoundError, ValueError) as exc:
        source_id = "unsupported"
        records = tuple(_failure(request, source_id, getattr(exc, "code", "SOURCE_UNAVAILABLE"), str(exc)) for request in requests)
        if trace is not None:
            for record in records:
                _trace_failure(trace, record)
        return DataEvidencePackV1(source_id=source_id, records=records)

    records: list[EvidenceRecord] = []
    for request in requests:
        if trace is not None:
            trace.emit("evidence.inspection.requested", payload={"inspection_id": request.inspection_id, "target_ref": request.target_ref, "request_hash": _hash(dict(request.arguments))})
        target_valid = request.target_ref in {"run:active", "dataset:active"} and ((resolved.source_id.startswith("run:") and request.target_ref == "run:active") or (resolved.source_id.startswith("dataset:") and request.target_ref == "dataset:active"))
        if not target_valid:
            record = _failure(request, resolved.source_id, "TARGET_REF_INVALID")
        elif request.inspection_id == FORECAST_INSPECTION:
            record = _forecast(request, resolved, capabilities)
        else:
            handler = INSPECTIONS.get(request.inspection_id)
            if handler is None:
                record = _failure(request, resolved.source_id, "UNKNOWN_INSPECTION")
            else:
                try:
                    record = handler(request, resolved)
                except (EvidenceError, FileNotFoundError, OSError, ValueError, TypeError) as exc:
                    record = _failure(request, resolved.source_id, getattr(exc, "code", "INSPECTION_FAILED"), str(exc))
        records.append(record)
        if trace is not None:
            if record.status == "failed":
                _trace_failure(trace, record)
            else:
                trace.emit("evidence.inspection.completed", payload={"inspection_id": record.inspection_id, "evidence_id": record.evidence_id, "result_hash": record.result_hash, "status": record.status, "omissions": list(record.omissions)})

    pack = DataEvidencePackV1(source_id=resolved.source_id, records=tuple(records))
    if _canonical_size(pack.to_dict()) <= MAX_PACK_BYTES:
        return pack
    trimmed = tuple(_record(InspectionRequest(record.inspection_id, "bounded", {}), resolved, source_refs=record.source_refs, protocol=record.protocol_version, status="partial" if record.status != "failed" else "failed", observations={}, metrics={}, warnings=record.warnings, omissions=list(record.omissions) + [{"section": record.inspection_id, "included_count": 0, "available_count": None, "reason": "pack_budget_exceeded"}], failure_code=record.failure_code) for record in records)
    return DataEvidencePackV1(source_id=resolved.source_id, records=trimmed, pack_omissions=({"reason": "pack_budget_exceeded"},))


__all__ = [
    "DataEvidencePackV1",
    "DatasetSource",
    "EvidenceError",
    "EvidenceRecord",
    "INSPECTIONS",
    "INSPECTION_IDS",
    "InspectionRequest",
    "RunSource",
    "UnsupportedEvidenceSource",
    "compile_evidence_pack",
]

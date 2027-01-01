"""Filesystem reads over a project's ``runs/`` directory.

Pure path-resolution + JSON/artifact reads. Every function is side-effect free
apart from reading files. Not-found / invalid-path conditions raise
``WorkbenchAPIError`` so the HTTP layer maps them to the right status code.

Extracted verbatim from ``api.py`` in v1.6.10 (D1 decomposition, Phase 1); the
symbols are re-exported from ``workbench.api`` for backward-compatible imports.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from ..api_errors import (
    ERROR_ARTIFACT_NOT_FOUND,
    ERROR_INVALID_PATH,
    ERROR_PROJECT_NOT_FOUND,
    ERROR_REGISTRY_VERSION_INVALID,
    ERROR_REGISTRY_VERSION_UNSUPPORTED,
    ERROR_RUN_NOT_FOUND,
    WorkbenchAPIError,
)
from ..artifacts import read_json

# Highest artifacts_index.json schema_version this server understands.
SUPPORTED_REGISTRY_VERSION = 1


def require_project_root(raw: str) -> Path:
    root = Path(raw).expanduser().resolve()
    if not root.is_dir():
        raise WorkbenchAPIError(
            status_code=404,
            code=ERROR_PROJECT_NOT_FOUND,
            message="Workbench project was not found.",
            details={"project_root": str(root)},
        )
    return root


def _resolve_project_root(run_root: Path) -> Path:
    return run_root.parent.parent


def _resolve_project_runs_dir(project_root: str) -> Path:
    project = Path(project_root).resolve()
    runs_dir = project / "runs"
    if runs_dir.is_symlink() or not runs_dir.is_dir():
        raise WorkbenchAPIError(
            status_code=404,
            code=ERROR_PROJECT_NOT_FOUND,
            message=f"Project not found: {project}",
            details={"project_root": str(project)},
        )
    return runs_dir


def require_run_root(project_root: str, run_id: str) -> Path:
    runs_dir = _resolve_project_runs_dir(project_root)
    candidate = runs_dir / run_id
    if (not run_id or run_id != candidate.name or run_id in {".", ".."}
            or "\\" in run_id or "\x00" in run_id or candidate.is_symlink()):
        raise WorkbenchAPIError(
            status_code=400,
            code=ERROR_INVALID_PATH,
            message="run_id must resolve inside the project's runs directory",
            details={"run_id": run_id},
        )
    if not candidate.is_dir():
        raise WorkbenchAPIError(
            status_code=404,
            code=ERROR_RUN_NOT_FOUND,
            message=f"Run not found: {run_id}",
            details={"run_id": run_id, "project_root": str(runs_dir.parent)},
        )
    return candidate


_resolve_run_root = require_run_root


def _declared_run_roles(inputs, x) -> dict:
    from ..lineage.role_layer import canonicalize_focal_x
    from ..run_request import parse_column_selector

    form = inputs.get("form") if isinstance(inputs, dict) else None
    if not isinstance(form, dict):
        return {}
    roles = {}
    for key in ("focal_x", "iv_endog"):
        raw = form.get(key)
        try:
            columns = parse_column_selector(raw, key) if isinstance(raw, str) else raw
        except ValueError:
            continue
        if not isinstance(columns, list) or not all(isinstance(name, str) and name.strip() for name in columns):
            continue
        values = canonicalize_focal_x(columns, x if isinstance(x, list) and all(isinstance(c, str) for c in x) else []) if key == "focal_x" else list(dict.fromkeys(columns))
        if values:
            roles[key] = values
    return roles


def _summarize_manifest(manifest: dict, *, run_id: str | None = None, inputs: dict | None = None) -> dict:
    """Summarize one run manifest for the run list.

    The run directory name IS the run id (`runs/<run_id>/`), so a manifest that
    omits the field is incomplete, not unidentifiable — prefer the manifest and
    fall back to the directory. Emitting `run_id: null` would push a value no
    consumer can key, navigate to, or render.
    """

    return {
        "run_id": manifest.get("run_id") or run_id,
        "status": manifest.get("status"),
        "mode": manifest.get("mode"),
        "started_at": manifest.get("started_at"),
        "y": manifest.get("y"),
        "x": manifest.get("x"),
        **_declared_run_roles(inputs, manifest.get("x")),
    }


def _artifact_counts(run_root: Path) -> dict[str, int]:
    index = read_artifacts_index(run_root)
    counts: dict[str, int] = {}
    for record in index.get("artifacts", []):
        artifact_type = record.get("artifact_type", "unknown")
        counts[artifact_type] = counts.get(artifact_type, 0) + 1
    return counts


def read_artifacts_index(run_root: Path) -> dict:
    """Read a run's artifact index and enforce the supported registry version."""
    index_path = run_root / "artifacts_index.json"
    if not index_path.is_file():
        return {"artifacts": []}
    return validate_artifacts_index(read_json(index_path))


def validate_artifacts_index(data: dict) -> dict:
    """Apply the registry version contract to a decoded snapshot."""
    raw = data.get("schema_version", 1)
    if not isinstance(raw, int) or isinstance(raw, bool):
        raise WorkbenchAPIError(
            status_code=500,
            code=ERROR_REGISTRY_VERSION_INVALID,
            message="artifacts_index.json schema_version is not an integer",
            details={"found": raw, "type": type(raw).__name__},
        )
    if raw < 1:
        raise WorkbenchAPIError(
            status_code=500,
            code=ERROR_REGISTRY_VERSION_INVALID,
            message=f"artifacts_index.json schema_version must be >= 1, got {raw}",
            details={"found": raw},
        )
    if raw > SUPPORTED_REGISTRY_VERSION:
        raise WorkbenchAPIError(
            status_code=500,
            code=ERROR_REGISTRY_VERSION_UNSUPPORTED,
            message=f"artifacts_index.json schema_version {raw} not supported",
            details={"found": raw, "supported": SUPPORTED_REGISTRY_VERSION},
        )
    return data


# Imported by the legacy workbench.api entry point and existing services.
_read_artifacts_index = read_artifacts_index


def _read_artifact_records(run_root: Path) -> list[dict]:
    return list(read_artifacts_index(run_root).get("artifacts", []))


def _group_artifacts(records: list[dict]) -> list[dict]:
    by_type: dict[str, list[dict]] = {}
    for record in records:
        artifact_type = record.get("artifact_type", "unknown")
        by_type.setdefault(artifact_type, []).append(
            {
                "artifact_id": record.get("artifact_id"),
                "path": record.get("path"),
                "artifact_type": artifact_type,
                "step": record.get("step"),
                "sha256": record.get("sha256"),
            }
        )
    return [
        {"artifact_type": artifact_type, "items": items}
        for artifact_type, items in sorted(by_type.items())
    ]


def _resolve_artifact_path(run_root: Path, record: dict) -> Path:
    relative = record.get("path")
    if not isinstance(relative, str) or relative == "":
        raise WorkbenchAPIError(
            status_code=404,
            code=ERROR_ARTIFACT_NOT_FOUND,
            message="Artifact has no path",
            details={"artifact_id": record.get("artifact_id")},
        )
    candidate = (run_root / relative).resolve()
    try:
        candidate.relative_to(run_root.resolve())
    except ValueError as exc:
        raise WorkbenchAPIError(
            status_code=400,
            code=ERROR_INVALID_PATH,
            message="Artifact path resolved outside run root",
            details={"artifact_id": record.get("artifact_id")},
        ) from exc
    if not candidate.is_file():
        raise WorkbenchAPIError(
            status_code=404,
            code=ERROR_ARTIFACT_NOT_FOUND,
            message=f"Artifact file missing on disk: {relative}",
            details={"artifact_id": record.get("artifact_id")},
        )
    return candidate


def _list_existing_artifacts(run_root: Path) -> list[str]:
    index_path = run_root / "artifacts_index.json"
    if not index_path.is_file():
        return []
    try:
        index = read_json(index_path)
        return [a.get("artifact_id", "?") for a in index.get("artifacts", [])]
    except Exception:
        return []


def _read_errors(run_root: Path) -> list[dict[str, Any]] | None:
    from ..services.pinned_run_directory import PinnedRunError, read_run_issues

    try:
        payload = read_run_issues(run_root)
    except (OSError, ValueError, PinnedRunError):
        return None
    return payload if isinstance(payload, list) else payload.get("issues")


def _detect_failed_stage(run_root: Path, existing: list[str]) -> str:
    if "report_html" in existing:
        return "report_registered_but_file_missing"
    if "poisson_1" in existing or "logit_1" in existing or "ols_1" in existing:
        return "model_fit_succeeded_report_build_failed"
    if "cleaned_dataset" in existing:
        return "data_cleaned_model_fit_failed_or_report_not_built"
    if "data_profile" in existing:
        return "data_profiled_cleaning_or_later_failed"
    return "early_failure"

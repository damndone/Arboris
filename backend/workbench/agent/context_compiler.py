"""Bounded Agent inspection of Workbench evidence and user-owned notebook context."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from ..artifacts import read_json
from ..services.model_evidence import model_evidence_ref, registered_model_completion_ref
from ..services.server_run_artifacts import (
    registered_records as registered_artifact_records, VerifiedCompletionArtifact, read_completion_artifact,
)
from ..services.research_history import completion_candidate_refs, read_workflow_artifact_index
from ..notebook.context import (
    CONTEXT_PROFILE,
    CONTEXT_SCHEMA_VERSION,
    CONTEXT_DATA_PROFILE_REF,
    INCIDENTAL_FIELDS,
    NotebookPlanningContextV1,
    generation_context_hash,
    FRESHNESS_DEPENDENCY_FIELDS,
    FRESHNESS_DEPENDENCY_LABELS,
    freshness_dependency_fingerprint,
    changed_freshness_dependencies,
    attach_domain_memory_projection,
    BudgetConfig,
    MUST_KEEP_WHOLE,
    omission,
    project_list,
    read_optional_json as _read_json,
    project_lineage as _project_lineage,
    compile_notebook_planning_context,
    notebook_planning_workbench_context,
)


def read_context_artifact_index(run_root: Path) -> Any:
    """Read the unprojected index so each context tool can report malformed evidence."""

    return read_json(run_root / "artifacts_index.json")


def has_context_artifact_index(run_root: Path) -> bool:
    """Distinguish an absent legacy index from an unreadable registered one."""

    try:
        (run_root / "artifacts_index.json").lstat()
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return True


def read_context_data_profile(run_root: Path) -> Any:
    return read_json(run_root / CONTEXT_DATA_PROFILE_REF)


def read_context_run_manifest(run_root: Path) -> Any:
    return read_json(run_root / "run_manifest.json")


def registered_artifacts_by_id(run_root: Path) -> dict[str, dict[str, Any]]:
    """A discovery snapshot for one inspection. Repeated IDs are ambiguous."""
    records = {}
    for entry in registered_artifact_records(run_root):
        key = entry.get("artifact_id")
        if isinstance(key, str) and key:
            records[key] = entry if key not in records else None
    return {key: item for key, item in records.items() if item is not None}


def resolve_registered_artifact(
    run_root: Path,
    artifact_id: str,
) -> tuple[str, str | None, dict[str, Any]] | None:
    """Resolve one registered JSON artifact without accepting a caller path.

    The compiler owns artifact-index reads.  Agent tools may request only a
    durable artifact id, then apply their own public result projection to this
    server-resolved payload.  A missing, malformed, escaping, or non-JSON
    artifact remains unavailable rather than becoming an alternate file-read
    capability.
    """
    from ..native_research import native_result_operation

    if native_result_operation(artifact_id) is not None:
        verified = read_completion_artifact(run_root, artifact_id)
        return ((verified.artifact_type, verified.sha256, verified.payload)
                if verified is not None and verified.payload is not None else None)

    from ..services.server_run_artifacts import read_registered_json

    return read_registered_json(run_root, artifact_id)


def read_garch_completion_product(run_root: Path, artifact: VerifiedCompletionArtifact):
    """Read a source-verified production GARCH child through its owner."""
    from ..services.time_series_result_adapter import read_garch_completion

    return read_garch_completion(run_root, artifact)


def read_model_results(run_root: Path, *, include_sample_rows=False) -> list[dict]:
    """Request only the public model facts and translate a stale source into a useful refusal."""
    from ..refusals import refuse
    from ..services.results_service import VersionedResultReadError, read_verified_model_results
    from .tools import ToolVisibleError

    try:
        return read_verified_model_results(run_root, include_sample_rows=include_sample_rows)
    except VersionedResultReadError as exc:
        raise refuse(ToolVisibleError, f"MODEL_RESULT_UNAVAILABLE: {exc.code}. Cannot verify the saved model.",
                     decide="Select a run with a unique, unchanged model result or request a new fit.") from exc

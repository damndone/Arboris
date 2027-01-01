"""Check what a completed run says it was given against the identity it was recorded under.

Two kinds of run record inputs. A run that executed a pipeline seals its upload and form in
``dag_hash``. A source-only run executes nothing: it registers an upload for later steps, and its
run ID is reserved from the upload digest, file name and worksheet. Each kind is checked against its
own complete identity; neither accepts the other's.
"""
from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ..column_types import RECORD_KEY
from .hashing import dag_hash
from .rerun_provenance import dataset_source
from .workflow_source import UPLOAD_SOURCE_RUN_MODE, ProjectionSource, reserve_dataset_upload_workflow_source


class RecordedInputError(ValueError):
    """The recorded inputs differ from the identity of their run."""


def _source_only_identity(run_id: str, manifest: Mapping[str, Any], inputs: Mapping[str, Any]) -> bool:
    upload, form = inputs["upload"], inputs["form"]
    if set(form) - {"sheet_name", RECORD_KEY}:
        return False
    reserved = reserve_dataset_upload_workflow_source(ProjectionSource(
        kind="dataset", upload_sha256=upload["sha256"], filename=upload["filename"],
        sheet_names=(form["sheet_name"],) if "sheet_name" in form else (),
    )).workflow_source
    return (
        reserved.run_id == run_id
        and inputs.get("dag_hash") == reserved.source_sha256
        and inputs.get("source_lineage") == {"kind": reserved.source_kind, "workflow_source_run_id": run_id}
        and not any(inputs.get(key) for key in ("rerun_of", "from_node", "dataset_source", "override_hash"))
        and [step for step in manifest.get("lineage", ()) if step.get("artifact_id") != reserved.artifact_id
             or step.get("source_sha256") != reserved.source_sha256] == []
        and bool(manifest.get("lineage"))
    )


def verify_recorded_inputs(run_id: str, manifest: Mapping[str, Any], inputs: Mapping[str, Any]) -> None:
    """Refuse a run whose recorded upload, form or run ID no longer agree."""
    try:
        if inputs["run_input_schema_version"] != 1:
            raise RecordedInputError(f"Run {run_id} records its inputs in an unsupported format")
        if manifest.get("mode") == UPLOAD_SOURCE_RUN_MODE:
            verified, subject = _source_only_identity(run_id, manifest, inputs), "source"
        else:
            verified = inputs["dag_hash"] == dag_hash(inputs["upload"]["sha256"], inputs["form"])
            subject = "executed"
    except (KeyError, TypeError, AttributeError) as exc:
        raise RecordedInputError(f"Run {run_id} has an incomplete input record") from exc
    if not verified:
        raise RecordedInputError(f"Recorded {subject} inputs of run {run_id} do not match its input hash")


def holds_uploaded_file(run_root: Path) -> bool:
    """Whether the raw data of a run is a file a person uploaded, not a snapshot that another run wrote.

    A rerun reads the same bytes as its parent, so the answer is the parent's. Every record on the way must agree;
    a missing, changed or incomplete one means no.
    """
    from ..services.server_run_artifacts import read_saved_run_inputs

    seen: set[str] = set()
    digest = None
    while run_root.name not in seen:
        seen.add(run_root.name)
        inputs = read_saved_run_inputs(run_root)
        if not isinstance(inputs, dict) or dataset_source(inputs) or dataset_source(inputs.get("source_lineage") or {}):
            return False
        try:
            sha = inputs["upload"]["sha256"]
            executed = inputs["dag_hash"] == dag_hash(sha, inputs["form"])
        except (KeyError, TypeError):
            return False
        if digest not in (None, sha):
            return False
        digest, parent = sha, inputs.get("rerun_of")
        if parent is None:
            uploaded = executed and inputs.get("rerun_reason") == "initial" and not inputs.get("from_node")
            return bool(uploaded or not executed and _registered_upload(run_root, inputs))
        if not executed or Path(str(parent)).name != parent:
            return False
        run_root = run_root.parent / parent
    return False


def _registered_upload(run_root: Path, inputs: Mapping[str, Any]) -> bool:
    from ..artifacts import read_json

    try:
        manifest = read_json(run_root / "run_manifest.json")
        return manifest.get("mode") == UPLOAD_SOURCE_RUN_MODE and _source_only_identity(run_root.name, manifest, inputs)
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False

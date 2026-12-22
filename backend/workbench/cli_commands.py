"""What the generated `workbench` commands do (V1812-CLI-FROM-CATALOG).

Each command uses the service the HTTP API or the Agent uses for the same
action, so the command line is not a second implementation: runs go through
``_submit_run``, post-estimation through the workflow engine, exports through
the script-export service, and the model list is the capability catalog.
Imported only when a command runs, so start-up stays light.
"""

from __future__ import annotations

import json
import shutil
import uuid
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any



class CommandError(Exception):
    """A refusal to report on stderr with a non-zero exit status."""

    def __init__(self, message: str, code: int = 2) -> None:
        super().__init__(message)
        self.code = code


def _project(project_root: Path) -> Path:
    root = Path(project_root).expanduser().resolve()
    if not (root / "config.yml").is_file() or not (root / "runs").is_dir():
        raise CommandError(f"{root} is not a Workbench project (create one with `workbench create`).")
    return root


def submit_run(
    project_root: Path,
    data_file: Path,
    values: Mapping[str, Any],
    *,
    on_event: Callable[[dict], None] = lambda _event: None,
) -> tuple[str, str]:
    """Submit a run as POST /runs does, wait for it, return (run_id, status)."""

    from .analysis_ledger import record_ui_action
    from .events import get_event_manager
    from .model_options import ModelOptionsError
    from .orchestrator._errors import WorkflowValidationError
    from .orchestrator._model_types import _validate_requested_model_type
    from .run_request import RunRequestError, form_from_request
    from .services.run_service import _submit_run

    root = _project(project_root)
    data = Path(data_file)
    if not data.is_file():
        raise CommandError(f"data file not found: {data}")
    try:
        form = form_from_request(values)
    except RunRequestError as exc:
        raise CommandError(exc.detail) from exc
    try:
        # The engine's own allowlist, checked before a run exists.
        _validate_requested_model_type(str(form.get("model_type") or "auto"))
    except WorkflowValidationError as exc:
        supported = ", ".join(exc.evidence.get("supported_types", []))
        raise CommandError(f"{exc.error_code}: {exc}" + (f"\nsupported: {supported}" if supported else "")) from exc

    events = get_event_manager()
    if not events.try_acquire_slot():
        raise CommandError("A run is already in progress.")
    run_id: str | None = None
    try:
        try:
            result = _submit_run(
                root, form=form, upload_file=data, upload_filename=data.name,
                started_at=datetime.now(timezone.utc).isoformat(), rerun_reason="initial",
            )
        except ModelOptionsError as exc:
            raise CommandError(exc.code) from exc
        except ValueError as exc:
            raise CommandError(str(exc)) from exc
        run_id = str(result["run_id"])
    except BaseException:
        events.release_slot(run_id)
        raise
    record_ui_action(
        root, source="workbench run (CLI)", steps=["run.submit"], produced_run_id=run_id,
        summary=json.dumps(
            {key: form.get(key) for key in ("model_type", "y", "x") if form.get(key)},
            ensure_ascii=False, sort_keys=True, default=str,
        )[:500],
    )
    return run_id, _wait_for_terminal(root, run_id, on_event)


def _wait_for_terminal(root: Path, run_id: str, on_event: Callable[[dict], None]) -> str:
    import time
    from .events import get_event_manager, run_key, terminal_status
    from .services.run_lifecycle import follow_run

    events = get_event_manager()
    key = run_key(run_id, root / "runs" / run_id)
    subscriber, history = events.subscribe(key)
    try:
        for event in follow_run(events, key, subscriber, history):
            if event is None:
                time.sleep(.1)
                continue
            on_event(event)
            if status := terminal_status(event):
                return status
    finally:
        events.unsubscribe(key, subscriber)
    raise CommandError("Workflow ended without a recorded result.")


def run_postestimation(project_root: Path, run_id: str, operation: str, spec: Mapping[str, Any],
                       *, request_id: str | None = None) -> dict[str, Any]:
    """Use the same review, pinned inputs and verified workflow receipt as a manual model action."""
    from .research_specifications import POSTESTIMATION_PREFIX

    source_run = str(spec.get("model_run_id") or run_id)
    result = _manual_cli_request(project_root, {
        "mode": "execute", "request_id": f"cli-{operation}-{uuid.uuid4().hex}" if request_id is None else request_id,
        "target": {"kind": "model_node", "run_id": source_run, "node_id": spec.get("model_ref")},
        "steps": [{"step_id": operation, "operation_id": POSTESTIMATION_PREFIX + operation, "spec": dict(spec)}],
    })
    if result["status"] == "awaiting_confirmation":
        return result
    if result["status"] != "completed":
        raise CommandError(f"postestimation {operation} {result['status']}: {result.get('error')}", code=1)
    return {key: result[key] for key in ("workflow_id", "status", "run_id", "artifact_ids", "results")}


def _artifact_records(root: Path, run_id: str) -> list[dict]:
    from .artifacts import read_json

    return list(read_json(root / "runs" / run_id / "artifacts_index.json").get("artifacts", []))


def export_targets(project_root: Path, run_id: str, model_target: str) -> dict[str, Any]:
    from .script_export.plan import ScriptExportRefusal
    from .services.script_export import list_script_export_targets

    root = _project(project_root)
    try:
        return list_script_export_targets(root, run_id, model_target)
    except ScriptExportRefusal as exc:
        raise CommandError(f"{exc.code}: {exc}") from exc


def export_script(
    project_root: Path, run_id: str, target: str, language: str, *, require_native: bool, output: Path | None,
) -> dict[str, Any]:
    """Export as POST /runs/{id}/script-export does; optionally copy the bundle out."""

    from .analysis_ledger import record_ui_action
    from .egress import EgressPolicyError
    from .script_export.plan import ScriptExportRefusal
    from .services.script_export import export_analysis_script

    root = _project(project_root)
    try:
        result = export_analysis_script(root, run_id, target, language, require_native=require_native)
    except EgressPolicyError as exc:
        raise CommandError(f"SCRIPT_EXPORT_EGRESS_DENIED: {exc}") from exc
    except ScriptExportRefusal as exc:
        raise CommandError(f"{exc.code}: {exc}") from exc
    record_ui_action(
        root, source="workbench export-script (CLI)", steps=["export.analysis_script"],
        run_id=run_id, node_id=target, summary="Local " + str(result["language"]) + " script export",
    )
    record = next((item for item in _artifact_records(root, run_id) if item["artifact_id"] == result["artifact_id"]), None)
    if record is None:
        raise CommandError(f"the exported bundle {result['artifact_id']} is not registered in run {run_id}", code=1)
    bundle = root / "runs" / run_id / str(record["path"])
    result = {key: value for key, value in result.items() if key != "download_url"}
    result["bundle_path"] = str(bundle)
    if output is not None:
        destination = Path(output).expanduser()
        if destination.is_dir():
            destination = destination / str(result["filename"])
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(bundle, destination)
        result["output_path"] = str(destination.resolve())
    return result


def catalog(model_type: str | None = None) -> dict[str, Any]:
    from .engine.capabilities import build_capabilities

    capabilities = build_capabilities()
    if model_type is None:
        return capabilities
    for entry in capabilities["model_types"]:
        if entry["key"] == model_type:
            return entry
    known = ", ".join(entry["key"] for entry in capabilities["model_types"])
    raise CommandError(f"unknown model type {model_type!r}; known: {known}")


def _manual_cli_request(project_root: Path, request: Mapping[str, Any]) -> dict[str, Any]:
    import re

    from .api_errors import WorkbenchAPIError
    from .services.manual_operations import run_manual_operation

    request_id = request.get("request_id")
    if not isinstance(request_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", request_id):
        raise CommandError("request-id must be a safe non-empty identifier of at most 128 characters")
    try:
        return run_manual_operation(_project(project_root), request, origin="cli")
    except WorkbenchAPIError as exc:
        raise CommandError(f"{exc.code}: {exc.message}") from exc


def _preview(project_root, prefix, request_id, target, **design):
    from .canonical import sha256_canonical

    semantic = {"target": dict(target), **design}
    identity = request_id if request_id is not None else prefix + sha256_canonical(semantic)[:32]
    return _manual_cli_request(project_root, {"mode": "preview", "request_id": identity, **semantic})


def _dataset_target(run_id, node, artifact):
    return {"kind": "dataset_node", "run_id": run_id, "node_id": node, "artifact_id": artifact}


def analysis_target(project, run, node, artifact, file, upload, filename, sheet, *, research=False):
    """Select one local input, preserving its immutable identity until confirmation."""
    if file is not None or upload is not None:
        if any(value is not None for value in (run, node, artifact)):
            raise CommandError("Choose a run or an upload, not both.")
        if file is not None:
            from .config import load_config
            from .lineage.upload_store import store_upload_file
            from .services.manual_operations import validate_upload_selection

            if upload is not None or filename is not None:
                raise CommandError("Use --file on its own, or --upload with --filename.")
            root = _project(project)
            file = file.expanduser()
            if file.is_symlink() or not file.is_file():
                raise CommandError("--file must name a regular data file.")
            if file.stat().st_size > load_config(root / "config.yml").max_single_file_gb * 1024**3:
                raise CommandError("The file exceeds the configured upload limit.")
            validate_upload_selection(file.name, [sheet] if sheet is not None else [])
            filename, upload = file.name, store_upload_file(root, file)
        if not filename or not upload:
            raise CommandError("Use --upload SHA256 with --filename for a stored file.")
        return {"kind": "upload", "upload_sha256": upload, "filename": filename,
                "sheet_names": [sheet] if sheet is not None else []}
    if sheet is not None or filename is not None or not run or not node:
        raise CommandError("Choose --run and --node, --file, or --upload with --filename.")
    if artifact:
        return _dataset_target(run, node, artifact)
    if research or artifact is not None:
        raise CommandError("A dataset node requires --artifact.")
    return {"kind": "model_node", "run_id": run, "node_id": node}


def preview_research(
    project_root: Path, run_id: str | None, node: str | None, artifact: str | None, intent: Mapping[str, Any],
    *, request_id: str | None = None, file=None, upload=None, filename=None, sheet=None,
) -> dict[str, Any]:
    target = analysis_target(project_root, run_id, node, artifact, file, upload, filename, sheet, research=True)
    return _preview(project_root, "cli-research-", request_id, target, intent=dict(intent))


def preview_data_operation(
    project_root: Path, run_id: str, source_node: str, source_artifact: str,
    operation_id: str, spec: Mapping[str, Any], *, request_id: str | None = None,
) -> dict[str, Any]:
    """Preview the same server-owned plan as POST /operations/run."""
    return _preview(project_root, "cli-data-", request_id, _dataset_target(run_id, source_node, source_artifact),
                    steps=[{"step_id": "operation", "operation_id": operation_id, "spec": dict(spec)}])


def preview_operation(
    project_root: Path, target: Mapping[str, Any], operation_id: str, spec: Mapping[str, Any],
    *, request_id: str | None = None,
) -> dict[str, Any]:
    """Preview any catalog workflow operation on an explicit dataset or model target."""
    return _preview(project_root, "cli-analyze-", request_id, target,
                    steps=[{"step_id": "operation", "operation_id": operation_id, "spec": dict(spec)}])


def confirm_data_operation(project_root: Path, request_id: str, preview_id: str, fingerprint: str) -> dict[str, Any]:
    """Confirm only the target and spec previously pinned by the service."""
    return _manual_cli_request(project_root, {
        "mode": "confirm", "request_id": request_id, "preview_id": preview_id, "fingerprint": fingerprint,
    })

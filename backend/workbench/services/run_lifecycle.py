"""Run recovery and observation shared by manual, command-line and Agent callers."""
from __future__ import annotations

import os
import queue
import time
from pathlib import Path

from ..api_errors import WorkbenchAPIError
from ..artifacts import write_json
from ..domain import GuardrailIssue, Severity, TERMINAL_RUN_STATUSES
from ..events import get_event_manager, progress_event, run_key, terminal_status
from .execution_profile import LMM_MODEL_TYPE
from .pinned_run_directory import PinnedRunError, _open_project_run, _workflow_metadata, claim_run, read_run_issues


def read_run_manifest(root: Path) -> dict:
    try:
        with _open_project_run(root) as pinned:
            manifest = _workflow_metadata(pinned, ("run_manifest.json",), detached=True)
    except (PinnedRunError, ValueError, OSError) as exc:
        raise WorkbenchAPIError(404, "RUN_NOT_FOUND", "Restore the source run manifest.") from exc
    if manifest.get("run_id", root.name) != root.name:
        raise WorkbenchAPIError(409, "SOURCE_CONTEXT_MISMATCH", "Source run identity changed.")
    return manifest


def existing_terminal(root):
    if (root / "run_manifest.json").exists():
        status = read_run_manifest(root).get("status")
        if status in TERMINAL_RUN_STATUSES:
            return status


def workflow_failure(exc, model_type, *, message=None):
    from ..econometrics.optional_deps import OptionalDependencyNotInstalled
    from ..orchestrator import WorkflowValidationError

    if isinstance(exc, OptionalDependencyNotInstalled):
        details = exc.to_issue_details()
        return GuardrailIssue(Severity.BLOCKER, details["error_code"], details["message"], {
            "step": details["step"], "engine": details["engine"], "model_type": details["model_type"], **details["details"]})
    if isinstance(exc, WorkflowValidationError):
        return exc.as_issue(model_type)
    return GuardrailIssue(Severity.BLOCKER, "WORKFLOW_FAILED", message or "Workflow failed before completion.",
                          {} if message else {"error": str(exc)})


def with_issue(root, issue):
    payload = read_run_issues(root)
    entries = payload if isinstance(payload, list) else payload.setdefault("issues", [])
    value = issue.to_dict()
    if value not in entries:
        entries.append(value)
    return payload


def observed_manifest(root: Path) -> dict:
    return reconcile_run(root, read_run_manifest(root))


def reconcile_run(root: Path, manifest: dict) -> dict:
    """Recheck running records under the exclusive claim protecting live writers."""
    if manifest.get("status") != "running" or get_event_manager().is_active(run_key(root.name, root)):
        return manifest
    lease = None
    try:
        try:
            lease = claim_run(root)
        except BlockingIOError:
            return manifest
        except (OSError, PinnedRunError):
            pass
        current = read_run_manifest(root)
        if current.get("status") != "running":
            return current
        if (lease is None or current.get("requested_model_type") == LMM_MODEL_TYPE
                or current.get("execution_profile") == "local_contained"):
            return dict(current, status="PERSISTENCE_INCOMPLETE")
        issue = GuardrailIssue(Severity.BLOCKER, "WORKFLOW_INTERRUPTED",
                               "Workflow interrupted because the server process stopped before completion.", {})
        try:
            write_json(root / "errors.json", with_issue(root, issue))
            current["status"] = "interrupted"
            write_json(root / "run_manifest.json", current)
        except (OSError, ValueError, PinnedRunError):
            current["status"] = "PERSISTENCE_INCOMPLETE"
        return current
    finally:
        if lease is not None:
            os.close(lease)


def follow_run(manager, key, subscriber, history):
    """Drain progress, yielding None while waiting. Only the durable result can finish a run."""
    run_id, path = key
    sequence = 0
    pending = iter(history)
    next_check = 0
    while True:
        try:
            event = next(pending, False)
            if event is False:
                event = subscriber.get_nowait()
        except queue.Empty:
            if manager.is_active(key) or time.monotonic() < next_check:
                yield None
                continue
            next_check = time.monotonic() + 0.5
            manager.refresh(key)
            if not subscriber.empty():
                continue
            event = None
        if event is not None and not terminal_status(event):
            sequence = event.get("sequence", sequence) + 1
            yield event
            continue
        status = observed_manifest(path.parent).get("status")
        if status in TERMINAL_RUN_STATUSES:
            if event is not None and status == terminal_status(event):
                yield event
            else:
                yield progress_event(run_id, sequence, {"event": f"workflow_{status}", "status": status,
                                                        "message": f"Workflow {status}"})
            return
        yield None

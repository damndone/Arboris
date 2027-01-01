"""Notebook HTTP lifecycle with optional Agent planning."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from pathlib import Path
import threading
from typing import Any

from fastapi import APIRouter, Request

from ..notebook.context import (
    NotebookPlanningContextV1,
    attach_domain_memory_projection,
    freshness_dependency_fingerprint,
    generation_context_hash,
)
from ..notebook.artifacts import notebook_workflow_capability_ids
from ..notebook import NotebookService, current_batch_id
from ..notebook.evidence import DataEvidencePackV1
from ..notebook.errors import NotebookOptionError
from ..notebook.proposal import OptionRevisionPins
from ..repository.notebooks import list_notes, save_note
from ..analysis_ledger import record_ui_action
from ..egress import egress_project
from ..notebook.trace import (
    TraceWriter,
    record_compiled_context,
    record_domain_memory_retrieval,
)
from ..api_errors import WorkbenchAPIError
from ..repository.run_repository import require_project_root as _project_root
from ..engine.capabilities import build_capabilities
from .responses.notebook import (
    Dispatched,
    ExecutionCompleted,
    Materialized,
    NotebookOptions,
    NotebookProjection,
    NotebookTrace,
    NotebookView,
    NotebookNoteView,
    OptionConfirmed,
    OptionDecisionRecorded,
    OptionRevalidated,
    PlanningCancelled,
    PlanningContextView,
)
from .typed_routes import TypedAPIRoute

from .notebook_route_models import (
    NotebookCreateRequest,
    NotebookProjectionRequest,
    RunDatasetNotebookProjectionRequest,
    NotebookFocusRequest,
    NotebookNoteRequest,
    ProposeOptionsRequest,
    RevalidateOptionRequest,
    RevalidateStoredOptionRequest,
    ConfirmOptionRequest,
    DecisionRequest,
    ExecuteOptionRequest,
)
from .notebook_domain_memory import _domain_memory_projection
from .notebook_packets import (  # noqa: F401  (moved; re-exported)
    _draft,
    _materializations_packet,
    _execution_results_packet,
    _stale_dependencies_packet,
)

router = APIRouter(route_class=TypedAPIRoute)


NOTEBOOK_PLANNING_DEADLINE_S: float | None = None
_ACTIVE_PLANNING_ATTEMPTS: dict[
    tuple[str, str, str], asyncio.Task[Any]
] = {}
_ACTIVE_PLANNING_ATTEMPTS_LOCK = threading.Lock()

_TRACE_VERSIONS = {
    "app_commit": "local-workbench",
    "model_id": "notebook-planner",
    "prompt_version": "notebook-plan/1",
    "vocabulary_version": "notebook/1",
    "context_profile": "notebook-plan/v1",
}


def _service(request: Request, project_root: str) -> tuple[Path, NotebookService]:
    root = _project_root(project_root)
    from .notebook_runtime import notebook_service_from_state
    return root, notebook_service_from_state(root, request.app.state)


def _trace(
    root: Path,
    notebook_id: str,
    run_family_id: str,
    *,
    trace_id: str | None = None,
) -> TraceWriter:
    return TraceWriter(
        root,
        scope={
            "project_id": root.name,
            "notebook_id": notebook_id,
            "run_family_id": run_family_id,
        },
        versions=dict(_TRACE_VERSIONS),
        trace_id=trace_id,
    )


def _notebook_trace(root: Path, service: NotebookService, notebook_id: str) -> TraceWriter:
    """Open the Notebook's persisted trace, creating it exactly once."""

    notebook = service.get_notebook(notebook_id)
    trace_id = service.store.ensure_trace_id(notebook_id)
    return _trace(
        root,
        notebook.notebook_id,
        notebook.run_family_id,
        trace_id=trace_id,
    )


def _compile(
    root: Path,
    service: NotebookService,
    notebook_id: str,
    *,
    focused_run_id: str | None = None,
    request: Request | None = None,
) -> tuple[NotebookPlanningContextV1, TraceWriter]:
    notebook = service.get_notebook(notebook_id)
    trace = _notebook_trace(root, service, notebook.notebook_id)
    context = replace(
        service.compile_context(notebook_id, focused_run_id=focused_run_id), trace_id=trace.trace_id
    )
    projection = _domain_memory_projection(
        request,
        root,
        service,
        notebook_id,
        context=context,
    )
    if projection is not None:
        context = attach_domain_memory_projection(context, projection)
        record_domain_memory_retrieval(trace, projection)
    record_compiled_context(trace, context)
    return context, trace


def _context_packet(context: NotebookPlanningContextV1) -> dict[str, Any]:
    """Serialize the context plus the two distinct contract fingerprints."""

    packet = context.to_dict()
    packet["generation_context_hash"] = generation_context_hash(context)
    packet["freshness_dependency_fingerprint"] = freshness_dependency_fingerprint(context)
    if NOTEBOOK_PLANNING_DEADLINE_S is not None:
        packet["planning_deadline_s"] = NOTEBOOK_PLANNING_DEADLINE_S
    return packet


def _notebook_error(exc: NotebookOptionError) -> WorkbenchAPIError:
    return WorkbenchAPIError(
        status_code=exc.status_code,
        code=exc.code,
        message=str(exc),
        details=exc.details,
    )


def _record_planning_terminal_error(
    trace: TraceWriter | None,
    *,
    code: str,
    fatal: bool,
    detail: str,
) -> None:
    """Persist one bounded terminal outcome for a planning attempt.

    A planning failure is a user-visible product event, not merely an HTTP
    response. Provider bodies and prompts never enter this record: the typed
    code is sufficient for replay, diagnosis, and the UI timeline.
    """

    if trace is not None:
        trace.emit(
            "operation.error",
            payload={"code": code, "fatal": fatal, "detail": detail},
        )


def _available_capabilities():
    admitted_native = set(notebook_workflow_capability_ids())
    return tuple(
        str(entry["key"])
        for entry in build_capabilities().get("model_types", [])
        if isinstance(entry, dict) and entry.get("key") in admitted_native
    )


def _request_error(exc: Exception) -> WorkbenchAPIError:
    return WorkbenchAPIError(
        status_code=422,
        code="NOTEBOOK_REQUEST_INVALID",
        message="The Notebook request could not be validated.",
        details={"reason": str(exc)},
    )


@router.post("/notebooks", status_code=201)
def create_notebook_endpoint(
    request: Request, project_root: str, body: NotebookCreateRequest
) -> NotebookView:
    _root, service = _service(request, project_root)
    try:
        return service.create_notebook(
            title=body.title,
            created_by=body.created_by,
            from_run_id=body.from_run_id,
            analysis_contract=body.analysis_contract,
            user_focus=body.user_focus,
            available_capabilities=body.available_capabilities,
        ).to_dict()
    except NotebookOptionError as exc:
        raise _notebook_error(exc) from exc
    except (OSError, ValueError, KeyError) as exc:
        raise _request_error(exc) from exc


@router.post("/notebooks/projection")
def ensure_notebook_projection_endpoint(
    request: Request, project_root: str, body: NotebookProjectionRequest
) -> NotebookProjection:
    """Ensure a source-bound default projection; this is the new UI boundary."""

    _root, service = _service(request, project_root)
    if (body.from_run_id is None) == (body.dataset is None):
        raise WorkbenchAPIError(
            status_code=422,
            code="NOTEBOOK_PROJECTION_SOURCE_INVALID",
            message="Provide exactly one of from_run_id or dataset.",
        )
    try:
        notebook = service.ensure_default_projection(
            from_run_id=body.from_run_id,
            dataset=(
                {"kind": "dataset", **body.dataset.model_dump()}
                if body.dataset is not None
                else None
            ),
            created_by=body.created_by,
            title=body.title,
            available_capabilities=_available_capabilities(),
        )
        return {
            **notebook.to_dict(),
            "current_family_head_run_id": (
                notebook.focused_run_id if notebook.projection_source and notebook.projection_source.kind == "run" else None
            ),
        }
    except NotebookOptionError as exc:
        raise _notebook_error(exc) from exc
    except (OSError, ValueError, KeyError) as exc:
        raise _request_error(exc) from exc


@router.post("/notebooks/projection/from-run-dataset")
def ensure_notebook_dataset_projection_from_run_endpoint(
    request: Request,
    project_root: str,
    body: RunDatasetNotebookProjectionRequest,
) -> NotebookProjection:
    """Start a fresh analysis from a selected run's server-verified upload."""

    _root, service = _service(request, project_root)
    try:
        notebook = service.ensure_dataset_projection_from_run(
            from_run_id=body.from_run_id,
            created_by=body.created_by,
            title=body.title,
            available_capabilities=_available_capabilities(),
        )
        return {
            **notebook.to_dict(),
            "current_family_head_run_id": None,
        }
    except NotebookOptionError as exc:
        raise _notebook_error(exc) from exc
    except (OSError, ValueError, KeyError) as exc:
        raise _request_error(exc) from exc


@router.get("/notebooks")
def list_notebooks_endpoint(request: Request, project_root: str) -> list[NotebookView]:
    _root, service = _service(request, project_root)
    return [notebook.to_dict() for notebook in service.list_notebooks()]


@router.get("/notebooks/{notebook_id}")
def get_notebook_endpoint(
    request: Request, project_root: str, notebook_id: str
) -> NotebookView:
    _root, service = _service(request, project_root)
    try:
        return service.get_notebook(notebook_id).to_dict()
    except NotebookOptionError as exc:
        raise _notebook_error(exc) from exc


@router.get("/notebooks/{notebook_id}/notes")
def list_notebook_notes_endpoint(
    request: Request, project_root: str, notebook_id: str,
) -> list[NotebookNoteView]:
    _root, service = _service(request, project_root)
    try:
        return [note.to_dict() for note in list_notes(service.store, notebook_id)]
    except NotebookOptionError as exc:
        raise _notebook_error(exc) from exc
    except (OSError, ValueError, KeyError) as exc:
        raise _request_error(exc) from exc


@router.post("/notebooks/{notebook_id}/notes")
def save_notebook_note_endpoint(
    request: Request, project_root: str, notebook_id: str, body: NotebookNoteRequest,
) -> NotebookNoteView:
    root, service = _service(request, project_root)
    try:
        note = save_note(service.store, notebook_id, **body.model_dump())
        record_ui_action(
            root, source="POST /notebooks/{notebook_id}/notes",
            steps=["notebook.note.save"],
            summary=f"notebook={notebook_id} note={note.note_id} source={note.source_ref}",
        )
        return note.to_dict()
    except NotebookOptionError as exc:
        raise _notebook_error(exc) from exc
    except OSError as exc:
        raise WorkbenchAPIError(
            status_code=500, code="NOTEBOOK_NOTE_SAVE_FAILED",
            message="The note could not be saved.", details={"reason": str(exc)},
        ) from exc
    except (ValueError, KeyError) as exc:
        raise _request_error(exc) from exc


@router.put("/notebooks/{notebook_id}/focus")
def set_notebook_focus_endpoint(
    request: Request,
    project_root: str,
    notebook_id: str,
    body: NotebookFocusRequest,
) -> NotebookView:
    """Persist the user's intent/mode before the planner proposes options."""

    _root, service = _service(request, project_root)
    try:
        notebook = service.get_notebook(notebook_id)
        supplied = body.model_fields_set
        if not ({"goal", "interaction_mode"} & supplied):
            raise ValueError("provide a goal or interaction_mode")
        focus = dict(notebook.user_focus)
        if "goal" in supplied:
            if body.goal is None:
                focus.pop("goal", None)
            else:
                focus["goal"] = body.goal.strip()
        if "interaction_mode" in supplied and body.interaction_mode is not None:
            focus["interaction_mode"] = body.interaction_mode
        return service.set_focus(notebook_id, user_focus=focus).to_dict()
    except NotebookOptionError as exc:
        raise _notebook_error(exc) from exc
    except (OSError, ValueError, KeyError) as exc:
        raise _request_error(exc) from exc


@router.post("/notebooks/{notebook_id}/context/compile")
def compile_notebook_context_endpoint(
    request: Request,
    project_root: str,
    notebook_id: str,
    focused_run_id: str | None = None,
) -> PlanningContextView:
    root, service = _service(request, project_root)
    try:
        context, trace = _compile(
            root,
            service,
            notebook_id,
            focused_run_id=focused_run_id,
            request=request,
        )
        return _context_packet(context)
    except NotebookOptionError as exc:
        raise _notebook_error(exc) from exc
    except (OSError, ValueError, KeyError) as exc:
        raise _request_error(exc) from exc


def _planning_attempt_key(
    root: Path,
    notebook_id: str,
    attempt_id: str,
) -> tuple[str, str, str]:
    return (str(root.resolve()), notebook_id, attempt_id)


async def _run_planning_agent(
    agent: Any,
    *,
    context: NotebookPlanningContextV1,
    initial_evidence: DataEvidencePackV1,
):
    plan_async = getattr(agent, "plan_async", None)
    if callable(plan_async):
        return await plan_async(context=context, initial_evidence=initial_evidence)
    return await asyncio.to_thread(
        agent.plan,
        context=context,
        initial_evidence=initial_evidence,
    )


@router.delete("/notebooks/{notebook_id}/planning/{attempt_id}")
async def cancel_planning_attempt_endpoint(
    request: Request,
    project_root: str,
    notebook_id: str,
    attempt_id: str,
) -> PlanningCancelled:
    root, service = _service(request, project_root)
    service.get_notebook(notebook_id)
    key = _planning_attempt_key(root, notebook_id, attempt_id)
    with _ACTIVE_PLANNING_ATTEMPTS_LOCK:
        task = _ACTIVE_PLANNING_ATTEMPTS.get(key)
    if task is None or task.done():
        return {"attempt_id": attempt_id, "status": "not_active"}
    task.get_loop().call_soon_threadsafe(task.cancel)
    return {"attempt_id": attempt_id, "status": "cancelled"}


@router.post("/notebooks/{notebook_id}/options/propose")
async def propose_options_endpoint(
    request: Request,
    project_root: str,
    notebook_id: str,
    body: ProposeOptionsRequest,
) -> NotebookOptions:
    root, service = _service(request, project_root)
    trace: TraceWriter | None = None
    planning_started = False
    planning = getattr(request.app.state, "notebook_planning", None)
    try:
        notebook = service.get_notebook(notebook_id)
        if planning is None and not body.drafts:
            raise WorkbenchAPIError(status_code=409, code="NOTEBOOK_PLANNING_UNAVAILABLE",
                message="Notebook planning requires the optional Agent. Submit a reviewed draft or use manual analysis.")
        if notebook.user_focus.get("interaction_mode") == "action":
            if body.count not in {None, 1} or len(body.drafts) > 1:
                raise ValueError(
                    "Action mode permits exactly one checked Draft path"
                )
        context, trace = _compile(
            root,
            service,
            notebook_id,
            request=request,
        )
        if body.drafts:
            service.propose_batch(
                notebook_id, context=context, drafts=[_draft(item) for item in body.drafts],
                trace=trace,
            )
        else:
            planning_started = True
            attempt_key = None
            current_task = None
            try:
                agent = planning.notebook_planner(root, service, notebook_id, context, trace)
                initial_evidence = planning.baseline_planning_evidence(
                    service, notebook_id, context, trace
                )
                attempt_key = (
                    _planning_attempt_key(root, notebook_id, body.attempt_id)
                    if body.attempt_id is not None
                    else None
                )
                current_task = asyncio.current_task()
                if attempt_key is not None and current_task is not None:
                    with _ACTIVE_PLANNING_ATTEMPTS_LOCK:
                        active = _ACTIVE_PLANNING_ATTEMPTS.get(attempt_key)
                        if active is not None and not active.done():
                            raise WorkbenchAPIError(
                                status_code=409,
                                code="NOTEBOOK_PLANNING_ATTEMPT_ACTIVE",
                                message="Notebook planning attempt is already active",
                            )
                        _ACTIVE_PLANNING_ATTEMPTS[attempt_key] = current_task
                with egress_project(root):
                    result = await _run_planning_agent(
                        agent,
                        context=context,
                        initial_evidence=initial_evidence,
                    )
            except planning.NotebookPlanningUnavailable as exc:
                _record_planning_terminal_error(trace, code=exc.code, fatal=True, detail="notebook planning failed")
                status = 422 if isinstance(exc, planning.NotebookPlanningContractError) else 409
                raise WorkbenchAPIError(status_code=status, code=exc.code, message=str(exc)) from exc
            except asyncio.CancelledError as exc:
                _record_planning_terminal_error(
                    trace,
                    code="NOTEBOOK_PLANNING_CANCELLED",
                    fatal=False,
                    detail="notebook planning cancelled by user",
                )
                raise WorkbenchAPIError(
                    status_code=409,
                    code="NOTEBOOK_PLANNING_CANCELLED",
                    message="Notebook planning was cancelled",
                ) from exc
            finally:
                if attempt_key is not None and current_task is not None:
                    with _ACTIVE_PLANNING_ATTEMPTS_LOCK:
                        if _ACTIVE_PLANNING_ATTEMPTS.get(attempt_key) is current_task:
                            _ACTIVE_PLANNING_ATTEMPTS.pop(attempt_key, None)
            if isinstance(result, planning.PlanningRefusal):
                failed = [f"{r.inspection_id}={r.failure_code}" for r in result.evidence_pack.records
                          if r.status == "failed" and r.failure_code]
                detail = f"planner refused: {result.reason_code}"
                if failed:
                    detail += " (" + ", ".join(dict.fromkeys(failed))[:280] + ")"
                _record_planning_terminal_error(
                    trace,
                    code="NOTEBOOK_PLAN_REFUSED",
                    fatal=False,
                    detail=detail,
                )
                raise WorkbenchAPIError(
                    status_code=422,
                    code="NOTEBOOK_PLAN_REFUSED",
                    message=result.message,
                    details={"reason_code": result.reason_code},
                )
            final_evidence = getattr(result, "evidence_pack", None)
            if isinstance(final_evidence, DataEvidencePackV1):
                service.store.append_evidence_pack(notebook_id, final_evidence.to_dict())
            recommendation_evidence = (
                final_evidence
                if isinstance(final_evidence, DataEvidencePackV1)
                else initial_evidence
            )
            context, trace = _compile(
                root,
                service,
                notebook_id,
                request=request,
            )
            service.submit_planned_options(
                notebook_id,
                context=context,
                drafts=tuple(result.option_drafts),
                batch_id=result.decision.batch_id,
                evidence_pack=recommendation_evidence,
                trace=trace,
            )
        return _option_packet(service, notebook_id, context, trace)
    except NotebookOptionError as exc:
        if planning_started:
            _record_planning_terminal_error(
                trace,
                code=exc.code,
                fatal=True,
                detail="notebook planning failed",
            )
        raise _notebook_error(exc) from exc
    except (OSError, ValueError, KeyError) as exc:
        if planning_started:
            _record_planning_terminal_error(
                trace,
                code="NOTEBOOK_REQUEST_INVALID",
                fatal=True,
                detail="notebook planning failed",
            )
        raise _request_error(exc) from exc


def _option_packet(service, notebook_id, context, trace):
    options = service.list_options(notebook_id, context=context)
    revisions = [
        replace(
            item.current_revision,
            lifecycle_status=item.lifecycle_status,
            freshness_status=item.freshness_status
            or item.current_revision.freshness_status,
        )
        for item in options
    ]
    return {
        "context": _context_packet(context),
        "options": [revision.to_dict() for revision in revisions],
        "materializations": _materializations_packet(service, notebook_id, revisions),
        "execution_results": _execution_results_packet(service, notebook_id, revisions),
        "stale_dependencies": _stale_dependencies_packet(service, notebook_id, revisions, context),
        "current_batch_id": current_batch_id(revisions),
        "trace_id": trace.trace_id,
    }


@router.post("/notebooks/{notebook_id}/options")
def list_options_endpoint(
    request: Request,
    project_root: str,
    notebook_id: str,
    focused_run_id: str | None = None,
) -> NotebookOptions:
    """Return the current options against one freshly compiled context.

    This is a display projection. It evaluates freshness for display and
    records the bounded context trace, but it never creates an option
    revision. That lets a browser remount without turning navigation into a
    new agent-generation event. Because it records the trace it is a POST:
    GET routes never write (V1812-LOCAL-API-SECURITY), and only
    state-changing methods are held to the local Origin check.
    """

    root, service = _service(request, project_root)
    try:
        context, trace = _compile(
            root,
            service,
            notebook_id,
            focused_run_id=focused_run_id,
            request=request,
        )
        return _option_packet(service, notebook_id, context, trace)
    except NotebookOptionError as exc:
        raise _notebook_error(exc) from exc
    except (OSError, ValueError, KeyError) as exc:
        raise _request_error(exc) from exc


@router.get("/notebooks/{notebook_id}/traces/{trace_id}")
def get_notebook_trace_endpoint(
    request: Request, project_root: str, notebook_id: str, trace_id: str
) -> NotebookTrace:
    """Replay the typed trace for a notebook without exposing other scopes."""

    root, service = _service(request, project_root)
    try:
        notebook = service.get_notebook(notebook_id)
        events = TraceWriter.replay(root, trace_id)
        if events and any(
            event.get("scope", {}).get("notebook_id") != notebook_id
            or event.get("scope", {}).get("run_family_id") != notebook.run_family_id
            for event in events
        ):
            raise WorkbenchAPIError(
                status_code=404,
                code="NOTEBOOK_TRACE_SCOPE_MISMATCH",
                message="The requested trace does not belong to this notebook.",
            )
        return {"trace_id": trace_id, "events": events}
    except NotebookOptionError as exc:
        raise _notebook_error(exc) from exc
    except (OSError, ValueError, KeyError) as exc:
        raise _request_error(exc) from exc


@router.post("/notebooks/{notebook_id}/options/{option_id}/revalidate")
def revalidate_option_endpoint(
    request: Request,
    project_root: str,
    notebook_id: str,
    option_id: str,
    body: RevalidateOptionRequest,
) -> OptionRevalidated:
    root, service = _service(request, project_root)
    try:
        context, trace = _compile(root, service, notebook_id)
        revision = service.revalidate_option(
            notebook_id,
            option_id,
            context=context,
            draft=_draft(body),
            trace=trace,
        )
        return {
            "context": _context_packet(context),
            "option": revision.to_dict(),
            "trace_id": trace.trace_id,
        }
    except NotebookOptionError as exc:
        raise _notebook_error(exc) from exc
    except (OSError, ValueError, KeyError) as exc:
        raise _request_error(exc) from exc


@router.post("/notebooks/{notebook_id}/options/{option_id}/revalidate-stored")
def revalidate_stored_option_endpoint(
    request: Request,
    project_root: str,
    notebook_id: str,
    option_id: str,
    body: RevalidateStoredOptionRequest,
) -> OptionRevalidated:
    """Revalidate the option as stored, for a person or the Agent who judges its reasoning still holds."""

    root, service = _service(request, project_root)
    try:
        context, trace = _compile(root, service, notebook_id, request=request)
        revision = service.revalidate_stored_option(
            notebook_id,
            option_id,
            context=context,
            option_revision=body.option_revision,
            actor=body.actor,
            trace=trace,
        )
        return {
            "context": _context_packet(context),
            "option": revision.to_dict(),
            "trace_id": trace.trace_id,
        }
    except NotebookOptionError as exc:
        raise _notebook_error(exc) from exc
    except (OSError, ValueError, KeyError) as exc:
        raise _request_error(exc) from exc


@router.post("/notebooks/{notebook_id}/options/{option_id}/confirm")
def confirm_option_endpoint(
    request: Request,
    project_root: str,
    notebook_id: str,
    option_id: str,
    body: ConfirmOptionRequest,
) -> OptionConfirmed:
    root, service = _service(request, project_root)
    try:
        context, trace = _compile(root, service, notebook_id)
        result = service.confirm_option(
            notebook_id,
            option_id,
            pins=OptionRevisionPins(body.option_revision, body.proposal_id, body.proposal_revision),
            context=context,
            trace=trace,
        )
        return {**result, "trace_id": trace.trace_id}
    except PermissionError as exc:
        raise WorkbenchAPIError(status_code=403, code="OPERATION_PERMISSION_DENIED", message=str(exc)) from exc
    except NotebookOptionError as exc:
        raise _notebook_error(exc) from exc
    except (OSError, ValueError, KeyError) as exc:
        raise _request_error(exc) from exc


@router.post("/notebooks/{notebook_id}/options/{option_id}/confirm-and-execute")
def confirm_and_execute_option_endpoint(
    request: Request,
    project_root: str,
    notebook_id: str,
    option_id: str,
    body: ConfirmOptionRequest,
) -> Dispatched:
    """Explicitly dispatch one low-risk bound option through server CF4.

    The request carries only the current option/proposal pins.  Authorization,
    Run intent, dispatch reservation, and all result facts are server-owned.
    """

    root, service = _service(request, project_root)
    try:
        context, trace = _compile(root, service, notebook_id)
        dispatch = service.confirm_and_execute(
            notebook_id,
            option_id,
            pins=OptionRevisionPins(body.option_revision, body.proposal_id, body.proposal_revision),
            context=context,
            trace=trace,
        )
        record_ui_action(
            root, source="POST /notebooks/{notebook_id}/options/{option_id}/confirm-and-execute",
            steps=["run.submit"], summary=f"notebook={notebook_id} option={option_id}",
        )
        return {"dispatch": dispatch.to_dict(), "trace_id": trace.trace_id}
    except PermissionError as exc:
        raise WorkbenchAPIError(status_code=403, code="OPERATION_PERMISSION_DENIED", message=str(exc)) from exc
    except NotebookOptionError as exc:
        raise _notebook_error(exc) from exc
    except (OSError, ValueError, KeyError) as exc:
        raise _request_error(exc) from exc


@router.post("/notebooks/{notebook_id}/options/{option_id}/materialize")
def materialize_option_endpoint(
    request: Request,
    project_root: str,
    notebook_id: str,
    option_id: str,
) -> Materialized:
    root, service = _service(request, project_root)
    try:
        context, trace = _compile(root, service, notebook_id)
        result = service.materialize_option(
            notebook_id,
            option_id,
            context=context,
            trace=trace,
        )
        record_ui_action(
            root, source="POST /notebooks/{notebook_id}/options/{option_id}/materialize",
            steps=["run.submit"], summary=f"notebook={notebook_id} option={option_id}",
        )
        return {**result.to_dict(), "trace_id": trace.trace_id}
    except NotebookOptionError as exc:
        raise _notebook_error(exc) from exc
    except (OSError, ValueError, KeyError) as exc:
        raise _request_error(exc) from exc


@router.post("/notebooks/{notebook_id}/options/{option_id}/decision")
def record_decision_endpoint(
    request: Request,
    project_root: str,
    notebook_id: str,
    option_id: str,
    body: DecisionRequest,
) -> OptionDecisionRecorded:
    root, service = _service(request, project_root)
    try:
        notebook = service.get_notebook(notebook_id)
        trace = _notebook_trace(root, service, notebook.notebook_id)
        option = service.record_decision(
            notebook_id,
            option_id,
            decision=body.decision,
            actor=body.actor,
            edited_fields=body.edited_fields,
            note_ref=body.note_ref,
            trace=trace,
        )
        return {**option.current_revision.to_dict(), "lifecycle_status": option.lifecycle_status}
    except NotebookOptionError as exc:
        raise _notebook_error(exc) from exc
    except (OSError, ValueError, KeyError) as exc:
        raise _request_error(exc) from exc


@router.post("/notebooks/{notebook_id}/options/{option_id}/execute")
def complete_option_execution_endpoint(
    request: Request,
    project_root: str,
    notebook_id: str,
    option_id: str,
    body: ExecuteOptionRequest,
) -> ExecutionCompleted:
    root, service = _service(request, project_root)
    try:
        if (
            body.execution_status is not None
            or body.produced_artifacts is not None
            or body.error_code is not None
        ):
            raise WorkbenchAPIError(
                status_code=409,
                code="NOTEBOOK_CLIENT_EXECUTION_FACTS_FORBIDDEN",
                message=(
                    "Notebook execution completion accepts only a server-owned "
                    "terminal run reference; status and artifact facts are not client-authored."
                ),
                details={"required_field": "run_id"},
            )
        if body.run_id is None:
            raise WorkbenchAPIError(
                status_code=422,
                code="NOTEBOOK_SERVER_RUN_REQUIRED",
                message="Notebook execution completion requires a server-owned run_id.",
            )
        notebook = service.get_notebook(notebook_id)
        trace = _notebook_trace(root, service, notebook.notebook_id)
        outcome = service.complete_execution_from_server_run(
            notebook_id,
            option_id,
            run_id=body.run_id,
            trace=trace,
        )
        return {**outcome.to_dict(), "trace_id": trace.trace_id}
    except NotebookOptionError as exc:
        raise _notebook_error(exc) from exc
    except (OSError, ValueError, KeyError) as exc:
        raise _request_error(exc) from exc


__all__ = ["router"]

"""agent operation routes: extracted HTTP responsibility."""
from __future__ import annotations
import asyncio
from pathlib import Path
from typing import Any
from ..agent.context_tools import NodeOperationContextProvider
from ..operation_approvals import OperationApprovalStore, OperationApprovalError
from .responses.agent import OperationApprovalRevoked
from ..agent.chains import session_owns_chain
from ..analysis_loop.lifecycle import confirm_analysis_loop_proposal
from ..analysis_loop.plan import PlanBindingError
from ..analysis_loop.resolver import resolve_analysis_loop_inputs
from ..analysis_loop.storage import PlanDiffStore
from ..agent.operation_outcome import OUTCOME_NAME, TERMINAL as OUTCOME_TERMINAL, outcome as operation_outcome, outcome_text as operation_outcome_text, unfinished_outcomes
from ..agent.navigation import AgentNavigationProjector
from ..agent.operations import OperationRecordStore
from ..contracts.common.errors import OperationValidationError
from ..agent.execution import OperationClaimConflict
from ..agent.orchestrator import WorkbenchOrchestrator
from ..agent.proposals import ProposalConfirmationError, ProposalStaleError, ProposalStore
from ..api_errors import WorkbenchAPIError
from ..data_operations.casts import cast_confirmation
from ..services.calculation_outcome import overall, public_calculation, record_calculations
from .responses.agent import AgentOperationProjection, OperationReconciled, ProposalConfirmed, ProposalDeclined, ProposalStatus
from .agent_route_context import (_authoritative_active_head, _ensure_main_session, _get_session, _project_root)
from .agent_route_permissions import _grant_for_session, _session_grant_class
from .agent_route_proposals import (_current_proposal_context_fingerprint, _proposal_for_session, _public_proposal)
from .agent_route_requests import (AgentProposalConfirmRequest, AgentProposalDeclineRequest, AgentProposalRevisionRequest)

from fastapi import APIRouter, Request
from .typed_routes import TypedAPIRoute

router = APIRouter(route_class=TypedAPIRoute)


def _record_view(record) -> dict[str, Any]:
    """The operation record beside what each of its steps computed."""
    steps = {key: public_calculation(item) for key, item in record_calculations(record).items()}
    return {**record.to_dict(), **({"calculation": {"state": overall(steps.values()), "steps": steps}} if steps else {})}


@router.get("/agent/sessions/{session_id}/operations/{record_id}")
def get_agent_operation_projection(
    session_id: str,
    record_id: str,
    project_root: str,
) -> AgentOperationProjection:
    root = _project_root(project_root)
    repository, _events, metadata = _get_session(root, session_id)
    store = OperationRecordStore(repository.root)
    try:
        record = store.get(record_id)
    except (KeyError, ValueError) as exc:
        raise WorkbenchAPIError(
            status_code=404,
            code="AGENT_NAVIGATION_NOT_FOUND",
            message="Agent operation projection was not found.",
            details={"record_id": record_id},
        ) from exc
    from ..agent.genesis_upload import is_bound
    main_upload = is_bound(record) and metadata["role"] == "main" and record.chain_id == f"project:{root}"
    if record.agent_session_id != session_id or (not main_upload and not session_owns_chain(repository, session_id=session_id, chain_id=record.chain_id)):
        raise WorkbenchAPIError(
            status_code=404,
            code="AGENT_NAVIGATION_NOT_FOUND",
            message="Agent operation projection was not found in this scope.",
            details={"record_id": record_id, "session_id": session_id},
        )
    projection = AgentNavigationProjector(root).operation(record_id)
    return {"operation": _record_view(record), "projection": projection.to_dict()}


@router.post("/agent/sessions/{session_id}/operations/{record_id}/revoke-approval")
def revoke_operation_approval(session_id: str, record_id: str, project_root: str) -> OperationApprovalRevoked:
    root = _project_root(project_root)
    repository, _events, _metadata = _get_session(root, session_id)
    try:
        record = OperationRecordStore(repository.root, create=False).get(record_id)
        if record.agent_session_id != session_id:
            raise KeyError(record_id)
        revoked = OperationApprovalStore(repository.root).revoke(record.execution["approval_id"], actor_type="user")
    except (KeyError, OperationApprovalError) as exc:
        raise WorkbenchAPIError(status_code=404, code="OPERATION_APPROVAL_NOT_FOUND",
                                message="The operation approval was not found in this session.") from exc
    return {"approval_id":revoked["approval_id"], "status":"revoked", "operation_record_id":record_id}


@router.post("/agent/sessions/{session_id}/proposals/{proposal_id}/decline")
def decline_agent_proposal(
    session_id: str,
    proposal_id: str,
    project_root: str,
    body: AgentProposalDeclineRequest | None = None,
) -> ProposalDeclined:
    root = _project_root(project_root)
    repository, events, metadata = _get_session(root, session_id)
    store = ProposalStore(repository.root)
    _proposal_for_session(
        store,
        proposal_id=proposal_id,
        session_id=session_id,
        chain_id=metadata.get("chain_id") if metadata["role"] == "chain" else None,
    )
    orchestrator = WorkbenchOrchestrator(
        repository,
        events,
        main_session_id=session_id if metadata["role"] == "main" else _ensure_main_session(repository, root),
        context_provider=NodeOperationContextProvider(root),
    )
    expected = (body.revision, body.fingerprint) if body is not None and body.revision is not None else None
    try:
        decision, continue_after_decline = orchestrator.decline_proposal(
            proposal_id,
            actor_type="user",
            reason=body.reason if body is not None else None,
            expected=expected,
        )
    except ProposalConfirmationError as exc:
        raise WorkbenchAPIError(
            status_code=409,
            code="AGENT_PROPOSAL_CONFLICT",
            message="The proposal is no longer declinable.",
            details={"proposal_id": proposal_id},
        ) from exc
    return {
        "proposal": _public_proposal(store, proposal_id),
        "status": decision.status,
        "continue_after_decline": continue_after_decline,
    }


@router.post("/agent/sessions/{session_id}/proposals/{proposal_id}/revise")
def revise_agent_proposal(
    session_id: str,
    proposal_id: str,
    project_root: str,
    body: AgentProposalRevisionRequest,
) -> ProposalStatus:
    root = _project_root(project_root)
    repository, events, metadata = _get_session(root, session_id)
    store = ProposalStore(repository.root)
    _proposal_for_session(
        store,
        proposal_id=proposal_id,
        session_id=session_id,
        chain_id=metadata.get("chain_id") if metadata["role"] == "chain" else None,
    )
    orchestrator = WorkbenchOrchestrator(
        repository,
        events,
        main_session_id=session_id if metadata["role"] == "main" else _ensure_main_session(repository, root),
        context_provider=NodeOperationContextProvider(root),
    )
    try:
        revised = orchestrator.revise_proposal(
            proposal_id,
            base_revision=body.base_revision,
            changes=body.changes,
            expected_effect=body.expected_effect,
            risks=body.risks,
        )
    except OperationValidationError as exc:
        raise WorkbenchAPIError(
            status_code=422,
            code="AGENT_PROPOSAL_INVALID",
            message="The revised proposal changes are not valid for this operation.",
            details={"proposal_id": proposal_id, "reason": str(exc)},
        ) from exc
    except ProposalConfirmationError as exc:
        raise WorkbenchAPIError(
            status_code=409,
            code="AGENT_PROPOSAL_CONFLICT",
            message="The proposal revision is no longer current or editable.",
            details={"proposal_id": proposal_id},
        ) from exc
    return {
        "proposal": _public_proposal(store, revised.proposal_id),
        "status": "pending",
    }


async def _run_read_only_proposal(root: Path, orchestrator: WorkbenchOrchestrator, proposal,
                                  actor: str | None = None) -> Any:
    """Confirm an allowed proposal and observe its original execution.

    The same checks as a user's confirmation -- current context fingerprint
    and authoritative active head -- with the policy as the actor, so the
    operation record says who allowed it. Waiting stays inside the Agent's
    existing command wall budget and cancellable tool task.
    """

    from ..agent.read_only_policy import ACTOR

    active_head_run_id = _authoritative_active_head(
        root,
        chain_id=str(proposal.chain_id),
        requested_active_head_run_id=proposal.preconditions.get("active_head_run_id"),
    )
    fingerprint = _current_proposal_context_fingerprint(
        root, proposal, active_head_run_id=active_head_run_id
    )
    record = orchestrator.confirm_proposal(
        proposal.proposal_id,
        revision=proposal.revision,
        fingerprint=proposal.fingerprint,
        actor_type=actor or ACTOR,
        current_context_fingerprint=fingerprint,
        current_active_head_run_id=active_head_run_id,
    )
    execution = {"project_root": root, "current_context_fingerprint": fingerprint,
                 "current_active_head_run_id": active_head_run_id}
    record = await orchestrator.execute_confirmed_operation(record.record_id, **execution)
    if record.status in OUTCOME_TERMINAL:
        return record
    from ..agent.operation_outcome import produced_run
    child_run_id = produced_run(record.to_dict())
    if child_run_id is None:
        # Preserve the real pending receipt for explicit takeover. Without a
        # bound child there is no run event this caller is authorized to await.
        return record
    from ..events import get_event_manager, run_key, terminal_status
    from ..services.run_lifecycle import follow_run

    manager = get_event_manager()
    key = run_key(child_run_id, root / "runs" / child_run_id)
    subscriber, history = manager.subscribe(key)
    try:
        record = await orchestrator.execute_confirmed_operation(
            record.record_id, **execution, allow_recovery=True)
        if record.status in OUTCOME_TERMINAL:
            return record
        for event in follow_run(manager, key, subscriber, history):
            if event is None:
                await asyncio.sleep(.1)
            elif terminal_status(event):
                return await orchestrator.execute_confirmed_operation(
                    record.record_id, **execution, allow_recovery=True)
        return record
    finally:
        manager.unsubscribe(key, subscriber)


@router.post("/agent/sessions/{session_id}/proposals/{proposal_id}/confirm")
@cast_confirmation()
async def confirm_agent_proposal(
    request: Request,
    session_id: str,
    proposal_id: str,
    project_root: str,
    body: AgentProposalConfirmRequest,
) -> ProposalConfirmed:
    root = _project_root(project_root)
    repository, events, metadata = _get_session(root, session_id)
    from .agent_route_runtime import _require_active_session
    _require_active_session(repository, session_id)
    store = ProposalStore(repository.root)
    proposal = _proposal_for_session(
        store,
        proposal_id=proposal_id,
        session_id=session_id,
        chain_id=metadata.get("chain_id") if metadata["role"] == "chain" else None,
    )
    from ..agent.genesis_upload import binding as draft_binding, is_bound as is_draft_fit
    from .notebook_runtime import notebook_service_from_state
    notebook_service = notebook_service_from_state(root, request.app.state)
    if is_draft_fit(proposal):
        if body.active_head_run_id is not None or body.grant_session:
            raise WorkbenchAPIError(status_code=409, code="AGENT_GENESIS_SCOPE",
                                    message="Confirm this selected upload individually without a run head.")
        try:
            draft_binding(repository, session_id, proposal)
        except (ValueError, KeyError, OSError) as exc:
            raise WorkbenchAPIError(status_code=409, code="AGENT_PROPOSAL_STALE", message=str(exc)) from exc
        authoritative_active_head_run_id = None
        current_context_fingerprint = proposal.preconditions["context_fingerprint"]
    else:
        if not body.active_head_run_id:
            raise WorkbenchAPIError(status_code=422, code="AGENT_ACTIVE_HEAD_REQUIRED",
                                    message="This proposal requires an active run head.")
        authoritative_active_head_run_id = _authoritative_active_head(
            root, chain_id=str(proposal.chain_id), requested_active_head_run_id=body.active_head_run_id)
        current_context_fingerprint = _current_proposal_context_fingerprint(
            root, proposal, active_head_run_id=authoritative_active_head_run_id, notebook_service=notebook_service)
    orchestrator = WorkbenchOrchestrator(
        repository,
        events,
        main_session_id=session_id if metadata["role"] == "main" else _ensure_main_session(repository, root),
        context_provider=NodeOperationContextProvider(root),
    )
    grant_class = None
    if body.grant_session:
        grant_class = _session_grant_class(repository, orchestrator.operation_registry, proposal, metadata)
        if grant_class is None:
            raise WorkbenchAPIError(status_code=409, code="AGENT_SESSION_GRANT_UNAVAILABLE",
                message="This proposal cannot grant a class for the conversation. Review and approve it individually.")
        if store.latest_status(proposal_id) != "pending" and {"class": grant_class} not in metadata.get("permission_grants", []):
            raise WorkbenchAPIError(status_code=409, code="AGENT_SESSION_GRANT_UNAVAILABLE",
                message="This proposal has already been decided. A new class grant needs a pending proposal.")
    is_analysis_loop = isinstance(proposal.preconditions.get("analysis_loop"), dict)
    try:
        if is_analysis_loop:
            cluster_variable = proposal.changes.get("entity_col")
            if type(cluster_variable) is not str or not cluster_variable:
                raise PlanBindingError(
                    "analysis-loop proposal has no exact cluster variable",
                    code="STALE_PLAN",
                )
            resolved = resolve_analysis_loop_inputs(
                root,
                run_id=str(proposal.target["run_id"]),
                cluster_variable=cluster_variable,
            )
            confirmed_payload_hash = (
                body.confirmed_payload_hash
                or proposal.preconditions.get("confirmed_payload_hash")
            )
            if type(confirmed_payload_hash) is not str or not confirmed_payload_hash:
                raise PlanBindingError(
                    "analysis-loop confirmation has no canonical payload hash",
                    code="CONFIRMED_PAYLOAD_MISMATCH",
                )
            record = confirm_analysis_loop_proposal(
                orchestrator=orchestrator,
                plan_store=PlanDiffStore(repository.root, create=False),
                proposal_id=proposal_id,
                current_source=resolved.source,
                current_source_context_fingerprint=current_context_fingerprint,
                current_active_head_run_id=authoritative_active_head_run_id,
                revision=body.revision,
                fingerprint=body.fingerprint,
                confirmed_payload_hash=confirmed_payload_hash,
            )
        else:
            record = orchestrator.confirm_proposal(
                proposal_id,
                revision=body.revision,
                fingerprint=body.fingerprint,
                actor_type="user",
                current_context_fingerprint=current_context_fingerprint,
                current_active_head_run_id=authoritative_active_head_run_id,
            )
    except PermissionError as exc:
        raise WorkbenchAPIError(status_code=403, code="OPERATION_PERMISSION_DENIED", message=str(exc)) from exc
    except PlanBindingError as exc:
        raise WorkbenchAPIError(
            status_code=409,
            code=exc.code,
            message=str(exc),
            details=getattr(exc, "details", {"proposal_id": proposal_id}),
        ) from exc
    except ProposalStaleError as exc:
        raise WorkbenchAPIError(
            status_code=409,
            code="AGENT_PROPOSAL_STALE",
            message="The proposal is stale and must be regenerated.",
            details={"proposal_id": proposal_id},
        ) from exc
    except (ProposalConfirmationError, KeyError) as exc:
        raise WorkbenchAPIError(
            status_code=409,
            code="AGENT_PROPOSAL_CONFLICT",
            message="The proposal revision or fingerprint is no longer confirmable.",
            details={"proposal_id": proposal_id},
        ) from exc
    if grant_class is not None:
        _grant_for_session(repository, session_id, grant_class)
    try:
        from ..agent.notebook.agent_bridge import find_binding, execute_binding

        binding = find_binding(repository, proposal)
        if binding is not None and record.status not in OUTCOME_TERMINAL:
            record = await asyncio.to_thread(execute_binding, notebook_service, orchestrator, binding, record)
        else:
            record = await orchestrator.execute_confirmed_operation(
                record.record_id,
                project_root=root,
                current_context_fingerprint=current_context_fingerprint,
                current_active_head_run_id=authoritative_active_head_run_id,
            )
    except PermissionError as exc:
        raise WorkbenchAPIError(status_code=403, code="OPERATION_PERMISSION_DENIED", message=str(exc)) from exc
    except ProposalStaleError as exc:
        raise WorkbenchAPIError(
            status_code=409,
            code="AGENT_PROPOSAL_STALE",
            message="The proposal became stale before execution.",
            details={"proposal_id": proposal_id},
        ) from exc
    except OperationApprovalError as exc:
        raise WorkbenchAPIError(status_code=409, code="OPERATION_APPROVAL_INVALID", message=str(exc)) from exc
    except OperationClaimConflict as exc:
        raise WorkbenchAPIError(
            status_code=409,
            code="AGENT_OPERATION_CONFLICT",
            message="Another confirmed operation is already executing against this Chain head.",
            details={"proposal_id": proposal_id},
        ) from exc
    _tell_agent_the_outcome(root, session_id, record)
    return {
        "proposal": _public_proposal(store, proposal_id),
        "operation": _record_view(record),
        "status": record.status,
    }


def _tell_agent_finished_outcomes(root: Path, session_id: str) -> None:
    """Before a turn: report operations that finished since the Agent was told
    they were still running (a confirmed rerun returns while it runs)."""

    try:
        repository, _events, _metadata = _get_session(root, session_id)
        pending = unfinished_outcomes(repository.get_branch(session_id, payload_entry_types=frozenset({"custom_message"})))
    except (WorkbenchAPIError, KeyError, OSError, ValueError):
        return
    if not pending:
        return
    store = OperationRecordStore(root / "workbench", create=False)
    for record_id in pending:
        try:
            record = store.get(record_id)
        except (KeyError, OSError, ValueError):
            continue
        if record.to_dict().get("status") in OUTCOME_TERMINAL:
            _tell_agent_the_outcome(root, session_id, record)


def _tell_agent_the_outcome(root: Path, session_id: str, record: Any) -> None:
    """The Agent's next turn knows what its confirmed proposal produced, its results,
    the plan step it completed and where delivery now stands."""

    from ..agent.operation_outcome import outcome_extras

    if getattr(record, "agent_session_id", session_id) != session_id:
        return
    if isinstance(record, dict):  # a stored receipt only: tell what it says
        if record.get("agent_session_id", session_id) != session_id:
            return
        facts = operation_outcome(root, record)
    else:
        facts = operation_outcome(root, record.to_dict())
        if hasattr(record, "changes") and facts.get("status") in OUTCOME_TERMINAL:
            facts.update(outcome_extras(root, session_id, record, receipt=facts))
    try:
        repository, _events, _metadata = _get_session(root, session_id)
        terminal = facts["status"] in OUTCOME_TERMINAL
        repository.append_once(session_id, "custom_message", {
            "message_type": "agent_operation_result",
            "audience": "model",
            "name": OUTCOME_NAME,
            "content": operation_outcome_text(facts),
            "metadata": facts,
        }, key=facts["operation_record_id"],
            stage="operation_outcome:terminal" if terminal else f"operation_outcome:{facts['status']}",
            closed_by=None if terminal else "operation_outcome:terminal")
    except (WorkbenchAPIError, KeyError, OSError, ValueError):
        # The execution is recorded in the ledger either way; the message is a courtesy.
        return


@router.post("/agent/sessions/{session_id}/operations/{record_id}/reconcile")
async def reconcile_agent_operation(
    request: Request,
    session_id: str,
    record_id: str,
    project_root: str,
) -> OperationReconciled:
    """Idempotently reconcile one confirmed operation against its child run.

    Non-terminal children leave the record `running` unchanged; a terminal
    child produces the deterministic diff/verification, the completed (or
    failed) record, and the child chain/fork activation. Safe to poll.
    """
    root = _project_root(project_root)
    repository, events, metadata = _get_session(root, session_id)
    store = OperationRecordStore(repository.root)
    try:
        record = store.get(record_id)
    except (KeyError, ValueError, FileNotFoundError) as exc:
        raise WorkbenchAPIError(
            status_code=404,
            code="AGENT_OPERATION_NOT_FOUND",
            message="Agent operation record was not found in this project.",
            details={"record_id": record_id},
        ) from exc
    if record.agent_session_id != session_id:
        raise WorkbenchAPIError(
            status_code=404,
            code="AGENT_OPERATION_NOT_FOUND",
            message="Agent operation record was not found in this session.",
            details={"record_id": record_id, "session_id": session_id},
        )
    if record.status in OUTCOME_TERMINAL:
        from ..analysis_ledger import record_operation
        try:
            record_operation(root, record, repository=repository)
        except ValueError as exc:
            raise WorkbenchAPIError(status_code=409, code="OPERATION_AUDIT_CONFLICT",
                message="Review the analysis ledger before reconciling this operation.") from exc
    elif record.operation_id != "graph.fork":
        orchestrator = WorkbenchOrchestrator(
            repository,
            events,
            main_session_id=session_id if metadata["role"] == "main" else _ensure_main_session(repository, root),
            context_provider=NodeOperationContextProvider(root),
        )
        from .notebook_runtime import notebook_service_from_state
        record = await orchestrator.execute_confirmed_operation(
            record_id,
            current_context_fingerprint=record.preconditions.get("context_fingerprint"),
            current_active_head_run_id=record.preconditions.get("active_head_run_id"),
            allow_recovery=True,
            project_root=root, notebook_service=notebook_service_from_state(root, request.app.state)
        )
    return {"operation": _record_view(record), "status": record.status}


"""Typed admission shared by Agent and deterministic operation adapters.

This boundary creates pending proposals only. Confirmation, risk authorization,
execution leases and idempotency remain with their existing owners.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from dataclasses import dataclass
from typing import Any, Literal

from ..contracts.common.envelope import FULL_REQUEST_FIELDS as FULL_REQUEST_FIELDS, OperationRequest
from ..repository.session_events import AgentEventStream
from ..repository.chains import session_owns_chain
from .operation_registry import OperationDefinition, OperationRegistry
from ..repository.proposals import INDEXED_PREFIXES, ProposalInvocation, ProposalRevision, ProposalStore
from ..repository.plans import activation_key
from ..repository.sessions import JsonlSessionRepository
from .operation_presentation import bounded_audit_content
from ..operation_approvals import is_uploaded_fit


@dataclass(frozen=True)
class OperationReceipt:
    """Admission outcome; pending never claims that execution has happened."""

    proposal: ProposalRevision
    status: Literal["pending"] = "pending"


def validate(request: OperationRequest, definition: OperationDefinition) -> None:
    """Apply an already-resolved declaration without persistence or authority."""

    definition.validate(
        target=request.target,
        preconditions=request.preconditions,
        changes=request.changes,
    )


def export_source(root, operation, run_id, node):
    """Bind either export to the files reviewed, without reading observations."""
    from .pinned_run_directory import valid_project_run_id

    if not valid_project_run_id(run_id):
        raise ValueError("Invalid export run identifier.")
    run = Path(root).resolve() / "runs" / run_id
    if run.resolve() != run or not run.is_dir():
        raise ValueError("Export run is unavailable.")
    if operation == "export.dataset":
        from ..data_operations.source_cache import dataset_export_fingerprint, source_generation
        from .research_history import registered_workflow_source

        source = registered_workflow_source(Path(root), {"run_id": run_id, "node_ref": node})
        table = source_generation(source.path, source.schema_sidecar)
        return source.artifact_id, dataset_export_fingerprint(run, source.sha256, table)
    if operation != "export.analysis_script":
        raise ValueError("Select a registered export operation.")
    from ..script_export.builder import script_approval_sources

    review = script_approval_sources(Path(root), run_id, node)
    return review.target_artifact_id, review.fingerprint


def selected_genesis(repository, session_id):
    metadata = repository.get_metadata(session_id)
    if metadata["role"] != "main" or metadata["chain_id"] != f"project:{repository.root.parent}":
        return None
    for entry in reversed(repository.get_branch(session_id, payload_entry_types=frozenset({"custom_message"}))):
        if entry.entry_type == "custom_message" and entry.payload.get("name") == "workbench_context":
            text = str(entry.payload.get("content") or "").partition("\n")[2]
            try:
                packet = json.loads(text)
            except ValueError:
                return None
            return packet.get("genesis_draft") if isinstance(packet, dict) else None
    return None


def admit(
    request: OperationRequest,
    *,
    chain_id: str,
    session_id: str,
    command_id: str | None,
    proposal_id: str | None,
    repository: JsonlSessionRepository,
    operation_registry: OperationRegistry,
    proposal_store: ProposalStore,
    events: AgentEventStream,
    invocation: ProposalInvocation | None = None,
    plan_only: bool = False,
    fit_scope: str | None = None,
) -> OperationReceipt:
    """Validate scope and the declaration before persisting the original records."""

    if is_uploaded_fit(request):
        if chain_id != f"project:{repository.root.parent}" or selected_genesis(repository, session_id) != request.preconditions["genesis_draft"]:
            raise ValueError("proposal must match this session's selected project draft")
    elif not session_owns_chain(repository, session_id=session_id, chain_id=chain_id):
        raise ValueError("proposal session must be a matching chain session")
    definition = operation_registry.require(request.operation_id, request.operation_version)
    validate(request, definition)
    preconditions = request.preconditions
    if request.operation_id == "operation.multi_step":
        from ..services.research_history import bind_data_inputs

        preconditions = bind_data_inputs(repository.root.parent, request.target, request.changes["steps"], preconditions)
    create = proposal_store.create if invocation is None else proposal_store.create_prepared
    proposal = create(
        session_id=session_id,
        chain_id=chain_id,
        operation_id=request.operation_id,
        operation_version=request.operation_version,
        target=request.target,
        preconditions=preconditions,
        changes=request.changes,
        evidence_refs=request.evidence_refs,
        expected_effect=request.expected_effect,
        risks=request.risks,
        command_id=command_id,
        proposal_id=proposal_id,
        **({"invocation": invocation} if invocation is not None else {}),
        **({"plan_only": True} if plan_only else {}),
        **({"fit_scope": fit_scope} if fit_scope is not None else {}),
    )
    if not plan_only and (fit_scope is None or proposal_store.latest_status(proposal.proposal_id) == "pending"):
        publish(proposal, repository=repository, events=events, invocation=invocation)
    return OperationReceipt(proposal=proposal)


def publish(proposal: ProposalRevision, *, repository: JsonlSessionRepository,
            events: AgentEventStream, invocation: ProposalInvocation | None = None, activation: bool = False) -> None:
    """Use the ordinary review projection for an admitted or activated proposal."""

    session_id, command_id = proposal.session_id, proposal.command_id
    proposal_content = bounded_audit_content(proposal.to_dict())
    publication_key = invocation.invocation_id if invocation else None
    if proposal.proposal_id.startswith(INDEXED_PREFIXES):
        publication_key = proposal.proposal_id
    if activation:
        publication_key = activation_key(proposal)
    append = repository.append_once if publication_key else repository.append
    append(
        session_id,
        "custom_message",
        {
            "message_type": "operation_proposal",
            "audience": "model",
            "content": proposal_content,
            "proposal": proposal.to_dict(),
        },
        **({"key": publication_key, "stage": "operation_proposal"} if publication_key else {}),
    )
    events.emit(
        session_id,
        "proposal_ready",
        proposal.to_dict(),
        command_id=command_id,
        **({"event_id": _invocation_event_id(publication_key, "proposal_ready")} if publication_key else {}),
    )
    events.emit(
        session_id,
        "needs_confirmation",
        {"proposal_id": proposal.proposal_id, "revision": proposal.revision},
        command_id=command_id,
        **({"event_id": _invocation_event_id(publication_key, "needs_confirmation")} if publication_key else {}),
    )


def _invocation_event_id(publication_key: str, stage: str) -> str:
    identity = json.dumps(["prepared-proposal", publication_key, stage])
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()

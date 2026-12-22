"""agent route proposals: extracted HTTP responsibility."""
from __future__ import annotations
from pathlib import Path
from typing import Any
from ..agent.context_tools import NodeOperationContextProvider
from ..agent.context_tools import InspectNodeContextRequest
from ..agent.proposals import ProposalStore
from ..api_errors import WorkbenchAPIError
from .agent_route_context import (_authoritative_active_head)
from .agent_route_projection import _proposal_view

def _proposal_for_session(
    store: ProposalStore,
    *,
    proposal_id: str,
    session_id: str,
    chain_id: str | None,
):
    try:
        proposal = store.latest_revision(proposal_id)
    except (KeyError, ValueError) as exc:
        raise WorkbenchAPIError(
            status_code=404,
            code="AGENT_PROPOSAL_NOT_FOUND",
            message="Agent proposal was not found in this project.",
            details={"proposal_id": proposal_id},
        ) from exc
    if proposal.session_id != session_id or (
        chain_id is not None and proposal.chain_id != chain_id
    ):
        raise WorkbenchAPIError(
            status_code=404,
            code="AGENT_PROPOSAL_NOT_FOUND",
            message="Agent proposal was not found in this session.",
            details={"proposal_id": proposal_id, "session_id": session_id},
        )
    return proposal


def _public_proposal(store: ProposalStore, proposal_id: str) -> dict[str, Any]:
    return _proposal_view(store, *store.latest_revision_status(proposal_id))


def _current_data_columns_cast_fingerprint(root: Path, proposal) -> str:
    """Re-derive a data cast's *preview* fingerprint before confirmation.

    For model.rerun/graph.fork the freshness identity is the node-operation
    context (`nocv1:…`). A data cast's identity is its preview over the real
    data, so re-previewing here is the same check, expressed in this
    operation's own vocabulary — and it is the same fingerprint the manual UI
    path confirms against.
    """

    from ..data_operations import preview_data_columns_cast
    from ..data_operations.specs import cast_spec

    try:
        spec = cast_spec("data.columns.cast", proposal.target)
        preview = preview_data_columns_cast(root, spec)
    except (KeyError, OSError, TypeError, ValueError) as exc:
        raise WorkbenchAPIError(
            status_code=409,
            code="AGENT_PROPOSAL_STALE",
            message="The proposal target or source data changed before confirmation.",
            details={"proposal_id": proposal.proposal_id, "reason": str(exc)},
        ) from exc
    if preview.status != "ready":
        raise WorkbenchAPIError(
            status_code=422,
            code="DATA_OPERATION_BLOCKED",
            message="The cast preview has blocking conversion failures.",
            details={
                "proposal_id": proposal.proposal_id,
                "blocked_columns": [
                    item.column for item in preview.items if item.status != "ready"
                ],
            },
        )
    return preview.fingerprint


def _current_proposal_context_fingerprint(
    root: Path,
    proposal,
    *,
    active_head_run_id: str,
    notebook_service=None,
) -> str:
    """Re-derive the current node context before creating a confirmation record."""

    active_head_run_id = _authoritative_active_head(
        root,
        chain_id=str(proposal.chain_id),
        requested_active_head_run_id=active_head_run_id,
    )
    from ..agent.session import JsonlSessionRepository
    from ..agent.notebook.agent_bridge import find_binding, current_binding_context, refused_stale_card
    from ..agent.notebook import NotebookService
    from ..agent.notebook.errors import NotebookOptionError, OptionRevisionStale
    from ..lineage.upload_store import UploadHashMismatch, UploadBlobMissing

    repository = JsonlSessionRepository(root / "workbench", create=False)
    binding = find_binding(repository, proposal)
    if binding is not None:
        service = notebook_service or NotebookService(root)
        try:
            current_binding_context(service, binding, proposal)
        except OptionRevisionStale as exc:
            raise WorkbenchAPIError(status_code=exc.status_code, code=exc.code,
                message=refused_stale_card(service, repository, proposal, binding, exc), details=exc.details) from exc
        except NotebookOptionError as exc:
            raise WorkbenchAPIError(status_code=exc.status_code, code=exc.code,
                message=str(exc), details=exc.details) from exc
        except (UploadHashMismatch, UploadBlobMissing) as exc:
            raise WorkbenchAPIError(status_code=409, code="AGENT_PROPOSAL_STALE",
                message="The uploaded Notebook source changed or is unavailable.",
                details={"proposal_id":proposal.proposal_id}) from exc
        return str(proposal.preconditions["context_fingerprint"])
    from ..agent.export_operations import EXPORT_OPERATIONS
    from ..services.operation_requests import export_source
    if proposal.operation_id in EXPORT_OPERATIONS:
        try:
            return export_source(root, proposal.operation_id, proposal.target["run_id"], proposal.target["node_ref"])[1]
        except (OSError, KeyError, ValueError) as exc:
            raise WorkbenchAPIError(status_code=409, code="AGENT_PROPOSAL_STALE",
                                    message="The registered export source is unavailable.") from exc
    if proposal.operation_id == "data.columns.cast":
        return _current_data_columns_cast_fingerprint(root, proposal)
    if proposal.operation_id not in {"model.rerun", "metadata.edit", "graph.fork", "operation.multi_step"}:
        raise WorkbenchAPIError(
            status_code=422,
            code="AGENT_PROPOSAL_OPERATION_UNSUPPORTED",
            message="This Agent endpoint does not confirm this operation.",
            details={"operation_id": proposal.operation_id},
        )
    target = proposal.target
    try:
        snapshot = NodeOperationContextProvider(root).inspect_node_context(
            InspectNodeContextRequest(
                request_id=f"confirm:{proposal.proposal_id}",
                owner_run_id=str(target["run_id"]),
                op_node_id=str(target["node_ref"]),
                active_head_run_id=active_head_run_id,
            )
        )
    except (KeyError, OSError, ValueError) as exc:
        raise WorkbenchAPIError(
            status_code=409,
            code="AGENT_PROPOSAL_STALE",
            message="The proposal target or active head changed before confirmation.",
            details={"proposal_id": proposal.proposal_id, "reason": str(exc)},
        ) from exc
    if target.get("node_hash") is not None and snapshot.get("node_hash") != target.get("node_hash"):
        raise WorkbenchAPIError(
            status_code=409,
            code="AGENT_PROPOSAL_STALE",
            message="The proposal target changed before confirmation.",
            details={"proposal_id": proposal.proposal_id, "reason": "node_hash"},
        )
    fingerprint = snapshot.get("context_fingerprint")
    if not isinstance(fingerprint, str) or not fingerprint:
        raise WorkbenchAPIError(
            status_code=409,
            code="AGENT_PROPOSAL_STALE",
            message="The current proposal context could not be verified.",
            details={"proposal_id": proposal.proposal_id},
        )
    return fingerprint


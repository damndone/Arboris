"""Rerun route: POST /runs/{id}/rerun + its request model and idempotency helpers.

Extracted from api.py in v1.6.10 (D1 decomposition, Phase 4)."""
from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, ValidationError

from ..analysis_ledger import record_ui_action
from ..lineage.manual_patch_validation import ManualRerunPatch
from ..lineage.node_write_validation import NodeWriteOperationRequestV1, accepted_context_from
from ..lineage.rerun_provenance import pending_produced_lineage, run_rerun_from_from_context
from ..model_options import ModelOptionsError
from ..services.rerun_service import RerunService, RerunServiceError, RerunSubmissionRequest
from .responses.datasets import RerunSubmitted
from .typed_routes import TypedAPIRoute

router = APIRouter(route_class=TypedAPIRoute)


class RerunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    from_node: str | None = None
    op_overrides: dict = {}
    rerun_reason: str = "manual_override"
    manual_patch: dict[str, Any] | None = None

    request_id: str | None = None
    operation: str | None = None
    context_version: str | None = None
    context_fingerprint: str | None = None
    owner_run_id: str | None = None
    op_node_id: str | None = None
    node_hash: str | None = None
    forest_node_key: str | None = None
    owner_resolution: str | None = None
    active_head_run_id: str | None = None


@router.post("/runs/{run_id}/rerun")
def rerun_endpoint(run_id: str, project_root: str, body: RerunRequest) -> RerunSubmitted:
    response = _submit_rerun(run_id, project_root, body)
    rerun_from = response.get("rerun_from") or {}
    record_ui_action(
        project_root, source="POST /runs/{run_id}/rerun", steps=["run.rerun"],
        run_id=str(rerun_from.get("owner_run_id") or run_id),
        node_id=rerun_from.get("op_node_id"),
        produced_run_id=response.get("run_id"),
        summary=json.dumps(body.op_overrides or body.manual_patch or {}, ensure_ascii=False, sort_keys=True, default=str)[:500],
    )
    return response


def _submit_rerun(run_id: str, project_root: str, body: RerunRequest) -> dict[str, Any]:
    target, patch = _target_and_patch(body)
    parent = target.owner_run_id if target else run_id
    node = target.op_node_id if target else body.from_node
    if node is None:
        raise HTTPException(status_code=422, detail="from_node is required.")
    context = accepted_context_from(target).model_dump() if target else None
    origin = run_rerun_from_from_context(
        request_id=target.request_id, owner_run_id=parent, op_node_id=node,
        node_hash=target.node_hash, context_fingerprint=target.context_fingerprint,
        patch_id=patch.patch_id if patch else None,
    ) if target else None

    def response_for(child, *, previous_origin=None, validated_at=None):
        source = previous_origin or origin
        return {
            "run_id": child, "new_run_id": child, "new_active_head_id": child, "focus": None,
            "produced_lineage": pending_produced_lineage(
                produced_owner_run_id=child, rerun_from=source,
            ) if origin else None,
            "rerun_from": {"owner_run_id": parent, "op_node_id": node,
                           "node_hash": body.node_hash, "forest_node_key": body.forest_node_key},
            "accepted_context": dict(context, validated_at=validated_at) if validated_at else context,
        }

    service = RerunService(project_root)
    request = RerunSubmissionRequest(
        parent, node, body.op_overrides, body.rerun_reason, rerun_from=origin, operation_target=target,
    )
    try:
        if patch:
            return service.submit_patch(request, patch, response_for)
        return response_for(service.submit(request).run_id)
    except RerunServiceError as exc:
        status = {
            "slot_busy": 429, "parent_not_terminal": 409, "patch_conflict": 409,
            "context_mismatch": 409, "context_stale": 409, "operation_not_allowed": 403,
            "unsupported_context_version": 400, "invalid_operation_target": 400,
        }.get(exc.code, 422)
        detail = exc.code if isinstance(exc.__cause__, ModelOptionsError) else str(exc)
        if exc.code == "unusable_parent_upload":
            detail = f"Parent upload unusable: {exc}"
        raise HTTPException(status_code=status, detail=detail) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _target_and_patch(body: RerunRequest):
    fields = body.model_dump(include=set(NodeWriteOperationRequestV1.model_fields), exclude_none=True)
    if body.context_version is None:
        if fields or body.manual_patch is not None:
            raise HTTPException(status_code=400, detail="context_version is required for context target fields.")
        return None, None
    try:
        target = NodeWriteOperationRequestV1(**fields)
    except ValidationError as exc:
        raise HTTPException(status_code=400, detail="invalid_operation_target") from exc
    if body.manual_patch is None:
        return target, None
    if body.op_overrides:
        raise HTTPException(status_code=400, detail="MANUAL_PATCH_WITH_OP_OVERRIDES")
    try:
        return target, ManualRerunPatch(**body.manual_patch)
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail="INVALID_MANUAL_PATCH") from exc

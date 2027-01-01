"""Manual typed data-operation endpoints for the V11 cast vertical slice."""

from __future__ import annotations

import json

from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field

from ..analysis_ledger import record_ui_action
from ..artifacts import read_json

from ..repository.chains import ChainHeadConflict, ensure_chain_root
from ..repository.session_events import AgentEventStream
from ..repository.operation_records import OperationRecordStore
from ..contracts.common.errors import OperationRecordTransitionError
from ..services.data_effects import DATA_EFFECTS, manual_data_handler, review_data_operation
from ..services.operation_service import OperationService
from ..data_operations.casts import cast_confirmation
from ..repository.proposals import ProposalConfirmationError, ProposalStaleError
from ..repository.risk import (
    RiskAuthorizationError,
    RiskAuthorizationExpired,
    RiskAuthorizationReplay,
    RiskAuthorizationRequired,
    RiskAuthorizationStale,
)
from ..repository.sessions import JsonlSessionRepository
from ..api_errors import WorkbenchAPIError
from ..repository.run_repository import require_project_root as _root
from ..data_operations import (
    DataCastItem,
    DataCastTarget,
    DataCastOutputFormat,
    DataColumnCastSpecV1,
    DataColumnCastValidationError,
    DataColumnsCastSpecV1,
    FeatureRecipeOperationSpecV1,
    DataTransformSpecV1,
    StaleDataPreview,
    BlockedDataPreview,
    confirm_data_transform,
    confirm_feature_recipe,
    preview_data_column_cast,
    preview_data_columns_cast,
    preview_feature_recipe,
    preview_data_transform,
    resolve_data_column_cast_context,
    _read_frame,
    recorded_table_options,
    _resolve_source,
)
from ..code_execution import (
    MAX_CODE_CHARS,
    CodeExecuteSpecV1,
    CodeExecuteValidationError,
    NondeterministicCodeError,
    preview_code_execute,
)
from ..figure_context import FigureContextError, resolve_figure_ai_context
from ..sandbox import SandboxUnavailableError
from .responses.data_operations import (
    CodeExecutePreviewed,
    ColumnCastContext,
    ColumnCastPreviewed,
    ColumnsCastPreviewed,
    DataTransformApplied,
    DataTransformPreviewed,
    FeatureRecipeApplied,
    FeatureRecipePreviewed,
    FigureAiContext,
    ModelRunStarted,
    OperationConfirmed,
    OperationLookup,
    RiskAuthorized,
)
from .typed_routes import TypedAPIRoute

router = APIRouter(route_class=TypedAPIRoute)


class DataColumnCastRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_run_id: str = Field(min_length=1, max_length=200)
    source_node_id: str = Field(min_length=1, max_length=300)
    source_artifact_id: str = Field(min_length=1, max_length=200)
    column: str = Field(min_length=1, max_length=200)
    target_dtype: DataCastTarget


class DataColumnCastConfirmRequest(DataColumnCastRequest):
    preview_fingerprint: str = Field(min_length=1, max_length=200)
    session_id: str = Field(default="agent_data_ui", min_length=1, max_length=200)


class DataColumnsCastItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    column: str = Field(min_length=1, max_length=200)
    target_dtype: DataCastTarget


class DataColumnsCastRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_run_id: str = Field(min_length=1, max_length=200)
    source_node_id: str = Field(min_length=1, max_length=300)
    source_artifact_id: str = Field(min_length=1, max_length=200)
    casts: list[DataColumnsCastItem] = Field(min_length=1, max_length=200)
    output_format: DataCastOutputFormat = "csv"


class DataColumnsCastConfirmRequest(DataColumnsCastRequest):
    preview_fingerprint: str = Field(min_length=1, max_length=200)
    session_id: str = Field(default="agent_data_ui", min_length=1, max_length=200)


class FeatureRecipeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_run_id: str = Field(min_length=1, max_length=200)
    source_node_id: str = Field(min_length=1, max_length=300)
    source_artifact_id: str = Field(min_length=1, max_length=200)
    recipe_id: str = Field(min_length=1, max_length=200)
    operation_id: Literal["derived_variable", "recode", "interaction", "log", "ratio"]
    inputs: list[str] = Field(min_length=1, max_length=2)
    output: str = Field(min_length=1, max_length=200)
    output_type: str = Field(default="numeric", min_length=1, max_length=40)
    parameters: dict[str, Any] = Field(default_factory=dict)
    fit_scope: Literal["stateless", "date_local", "period_fitted"] = "stateless"
    missing_policy: str = Field(default="fail_closed", min_length=1, max_length=40)
    outlier_policy: str = Field(default="preserve", min_length=1, max_length=40)


class FeatureRecipeConfirmRequest(FeatureRecipeRequest):
    preview_fingerprint: str = Field(min_length=1, max_length=200)


class DataTransformRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_run_id: str = Field(min_length=1, max_length=200)
    source_node_id: str = Field(min_length=1, max_length=300)
    source_artifact_id: str = Field(min_length=1, max_length=200)
    # Admission is by the data-operation registry (DataTransformSpecV1), so a
    # newly declared operation needs no change here.
    operation: str = Field(min_length=1, max_length=64)
    parameters: dict[str, Any] = Field(default_factory=dict)
    secondary_run_id: str | None = Field(default=None, max_length=200)
    secondary_node_id: str | None = Field(default=None, max_length=300)
    secondary_artifact_id: str | None = Field(default=None, max_length=200)


class DataTransformConfirmRequest(DataTransformRequest):
    preview_fingerprint: str = Field(min_length=1, max_length=200)


class DataModelRunRequest(BaseModel):
    """Start the existing OLS lifecycle from a materialized data-operation node."""

    model_config = ConfigDict(extra="forbid")

    source_run_id: str = Field(min_length=1, max_length=200)
    source_node_id: str = Field(min_length=1, max_length=300)
    source_artifact_id: str = Field(min_length=1, max_length=200)
    model_type: Literal["ols"] = "ols"
    y: str = Field(min_length=1, max_length=200)
    x: list[str] = Field(min_length=1, max_length=200)
    covariance: Literal["", "hc3", "unadjusted", "robust", "clustered"] = ""
    entity_col: str = Field(default="", max_length=200)


class CodeExecuteRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_run_id: str = Field(min_length=1, max_length=200)
    source_node_id: str = Field(min_length=1, max_length=300)
    source_artifact_id: str = Field(min_length=1, max_length=200)
    code: str = Field(min_length=1, max_length=MAX_CODE_CHARS)
    language: Literal["python"] = "python"
    output_format: DataCastOutputFormat = "csv"


class CodeExecuteConfirmRequest(CodeExecuteRequest):
    preview_fingerprint: str = Field(min_length=1, max_length=200)
    session_id: str = Field(default="agent_data_ui", min_length=1, max_length=200)
    risk_authorization_id: str | None = Field(default=None, min_length=1, max_length=200)
    risk_authorization_token: str | None = Field(default=None, min_length=1, max_length=500)


class CodeExecuteRiskAuthorizationRequest(CodeExecuteRequest):
    preview_fingerprint: str = Field(min_length=1, max_length=200)
    session_id: str = Field(default="agent_data_ui", min_length=1, max_length=200)
    acknowledge_risk: Literal[True]


def _spec(body: DataColumnCastRequest) -> DataColumnCastSpecV1:
    return DataColumnCastSpecV1(
        source_run_id=body.source_run_id,
        source_node_id=body.source_node_id,
        source_artifact_id=body.source_artifact_id,
        column=body.column,
        target_dtype=body.target_dtype,
    )


def _preview_or_error(root, spec, *, confirm: bool):
    preview = preview_data_columns_cast if isinstance(spec, DataColumnsCastSpecV1) else preview_data_column_cast
    try:
        return preview(root, spec)
    except (DataColumnCastValidationError, FileNotFoundError, KeyError, ValueError) as exc:
        raise WorkbenchAPIError(
            status_code=409 if confirm else 422,
            code="DATA_OPERATION_STALE" if confirm else "DATA_OPERATION_INVALID",
            # The reason is the validation text the user can act on.
            message=(
                f"The source data context changed before confirmation: {exc}"
                if confirm
                else f"The typed data operation cannot be previewed: {exc}"
            ),
            details={"operation_id": spec.operation_id, "reason": str(exc)},
        ) from exc


def _batch_spec(body: DataColumnsCastRequest) -> DataColumnsCastSpecV1:
    try:
        return DataColumnsCastSpecV1(
            source_run_id=body.source_run_id,
            source_node_id=body.source_node_id,
            source_artifact_id=body.source_artifact_id,
            casts=tuple(DataCastItem(item.column, item.target_dtype) for item in body.casts),
            output_format=body.output_format,
        )
    except ValueError as exc:
        raise WorkbenchAPIError(
            status_code=422,
            code="DATA_OPERATION_INVALID",
            message="The typed batch cast specification is invalid.",
            details={"operation_id": "data.columns.cast", "reason": str(exc)},
        ) from exc


def _feature_recipe_spec(body: FeatureRecipeRequest) -> FeatureRecipeOperationSpecV1:
    from ..predictive_research.contracts import FeatureRecipeV1

    try:
        recipe = FeatureRecipeV1(
            recipe_id=body.recipe_id,
            operation_id=body.operation_id,
            operation_version=1,
            inputs=tuple(body.inputs),
            outputs=(body.output,),
            output_types=(body.output_type,),
            parameters=body.parameters,
            fit_scope=body.fit_scope,
            source_artifact=body.source_artifact_id,
            lineage_parent=body.source_node_id,
            missing_policy=body.missing_policy,
            outlier_policy=body.outlier_policy,
        )
        return FeatureRecipeOperationSpecV1(
            source_run_id=body.source_run_id,
            source_node_id=body.source_node_id,
            source_artifact_id=body.source_artifact_id,
            recipe=recipe,
        )
    except (TypeError, ValueError) as exc:
        raise WorkbenchAPIError(
            status_code=422,
            code="DATA_OPERATION_INVALID",
            message="The typed FeatureRecipe specification is invalid.",
            details={"operation_id": "data.feature_recipe", "reason": str(exc)},
        ) from exc


def _data_preview_or_error(root, spec, preview, operation_id, name):
    try:
        return preview(root, spec)
    except (FileNotFoundError, KeyError, ValueError) as exc:
        raise WorkbenchAPIError(
            status_code=422,
            code="DATA_OPERATION_INVALID",
            message=f"The typed {name} cannot be previewed: {exc}",
            details={"operation_id": operation_id, "reason": str(exc)},
        ) from exc


def _confirm_data_or_error(root, spec, fingerprint, confirm, operation_id, name):
    try:
        return confirm(root, spec, fingerprint)
    except StaleDataPreview as exc:
        raise WorkbenchAPIError(
            status_code=409,
            code="DATA_OPERATION_STALE",
            message=f"The {name} preview fingerprint no longer matches the source data.",
            details={"expected": exc.fingerprint, "received": fingerprint},
        ) from exc
    except BlockedDataPreview as exc:
        raise WorkbenchAPIError(
            status_code=422,
            code="DATA_OPERATION_BLOCKED",
            message=f"The {name} preview has blocking validation failures.",
            details={"reason": exc.preview.reason, "next_step": exc.preview.next_step},
        ) from exc
    except (FileNotFoundError, KeyError, ValueError) as exc:
        raise WorkbenchAPIError(
            status_code=409,
            code="DATA_OPERATION_STALE",
            message=f"The {name} source changed before confirmation: {exc}",
            details={"operation_id": operation_id, "reason": str(exc)},
        ) from exc


def _data_transform_spec(body: DataTransformRequest) -> DataTransformSpecV1:
    try:
        return DataTransformSpecV1(
            source_run_id=body.source_run_id,
            source_node_id=body.source_node_id,
            source_artifact_id=body.source_artifact_id,
            operation=body.operation,
            parameters=body.parameters,
            secondary_run_id=body.secondary_run_id,
            secondary_node_id=body.secondary_node_id,
            secondary_artifact_id=body.secondary_artifact_id,
        )
    except (TypeError, ValueError) as exc:
        raise WorkbenchAPIError(
            status_code=422,
            code="DATA_OPERATION_INVALID",
            message=f"The typed data transform specification is invalid: {exc}",
            details={"operation_id": f"data.{body.operation}", "reason": str(exc)},
        ) from exc


def _model_source_or_error(root, body: DataModelRunRequest) -> tuple[Path, dict[str, Any], str | None]:
    """Resolve and fingerprint a materialized data node before dispatch."""

    if len(set(body.x)) != len(body.x):
        raise WorkbenchAPIError(
            status_code=422,
            code="DATA_MODEL_INVALID",
            message="The model predictors must be unique.",
            details={"source_node_id": body.source_node_id},
        )
    if body.y in body.x:
        raise WorkbenchAPIError(
            status_code=422,
            code="DATA_MODEL_INVALID",
            message="The outcome cannot also be a predictor.",
            details={"outcome": body.y},
        )
    probe = DataColumnCastSpecV1(
        source_run_id=body.source_run_id,
        source_node_id=body.source_node_id,
        source_artifact_id=body.source_artifact_id,
        column="__model_source__",
        target_dtype="string",
    )
    try:
        run_root, _graph, node, artifact, source_path = _resolve_source(root, probe)
        frame = _read_frame(source_path)
    except (DataColumnCastValidationError, FileNotFoundError, KeyError, ValueError) as exc:
        raise WorkbenchAPIError(
            status_code=422,
            code="DATA_MODEL_INVALID",
            message="The selected graph node is not a usable materialized dataset.",
            details={"source_node_id": body.source_node_id, "reason": str(exc)},
        ) from exc
    missing = [column for column in [body.y, *body.x] if column not in frame.columns]
    if missing:
        raise WorkbenchAPIError(
            status_code=422,
            code="DATA_MODEL_INVALID",
            message="The model columns are not present in the selected data node.",
            details={"missing_columns": missing},
        )
    non_numeric = [
        column
        for column in [body.y, *body.x]
        if not pd.api.types.is_numeric_dtype(frame[column])
    ]
    if non_numeric:
        raise WorkbenchAPIError(
            status_code=422,
            code="DATA_MODEL_INVALID",
            message="The v1.8.6 data-node model entry currently requires numeric OLS columns.",
            details={"non_numeric_columns": non_numeric},
        )
    node_hash: str | None = getattr(node, "node_hash", None)
    index_path = run_root / "node_index.json"
    if index_path.is_file():
        try:
            indexed = read_json(index_path).get(body.source_node_id) or {}
            if indexed.get("node_hash"):
                node_hash = str(indexed["node_hash"])
        except (OSError, ValueError, AttributeError):
            pass
    return source_path, {"artifact": artifact, "node_hash": node_hash}, body.source_node_id


def _code_spec(body: CodeExecuteRequest) -> CodeExecuteSpecV1:
    try:
        return CodeExecuteSpecV1(
            source_run_id=body.source_run_id,
            source_node_id=body.source_node_id,
            source_artifact_id=body.source_artifact_id,
            code=body.code,
            language=body.language,
            output_format=body.output_format,
        )
    except ValueError as exc:
        raise WorkbenchAPIError(
            status_code=422,
            code="DATA_OPERATION_INVALID",
            message="The code.execute specification is invalid.",
            details={"operation_id": "code.execute", "reason": str(exc)},
        ) from exc


def _code_preview_or_error(root, spec: CodeExecuteSpecV1, *, confirm: bool):
    """Preview really runs the code in the sandbox; a missing sandbox is a 503.

    Sandbox absence is not the user's mistake and not a stale context — the
    capability does not exist on this host, and we never run the code without it.
    """

    try:
        return preview_code_execute(root, spec)
    except SandboxUnavailableError as exc:
        raise WorkbenchAPIError(
            status_code=503,
            code="SANDBOX_UNAVAILABLE",
            message=(
                "Running code requires an OS sandbox, which is unavailable on this host. "
                "The code was not run."
            ),
            details={"operation_id": "code.execute", "reason": str(exc)},
        ) from exc
    except (CodeExecuteValidationError, FileNotFoundError, KeyError, ValueError) as exc:
        raise WorkbenchAPIError(
            status_code=409 if confirm else 422,
            code="DATA_OPERATION_STALE" if confirm else "DATA_OPERATION_INVALID",
            # The reason is the validation text the user can act on.
            message=(
                f"The source data context changed before confirmation: {exc}"
                if confirm
                else f"The typed data operation cannot be previewed: {exc}"
            ),
            details={"operation_id": "code.execute", "reason": str(exc)},
        ) from exc


def _require_ready_code_preview(
    body: CodeExecuteConfirmRequest | CodeExecuteRiskAuthorizationRequest,
    preview,
) -> None:
    if preview.status != "ready":
        raise WorkbenchAPIError(
            status_code=422,
            code="DATA_OPERATION_BLOCKED",
            message="The code failed when it was run in the sandbox.",
            details={"operation_id": "code.execute", "error": preview.error},
        )
    if preview.fingerprint != body.preview_fingerprint:
        raise WorkbenchAPIError(
            status_code=409,
            code="DATA_OPERATION_STALE",
            message=(
                "The preview fingerprint no longer matches. Either the source data "
                "changed, or the code does not produce the same result every run."
            ),
            details={"expected": preview.fingerprint, "received": body.preview_fingerprint},
        )


def _manual_data_review(root, body, spec, preview):
    repository = JsonlSessionRepository(root / "workbench")
    chain_id = f"data_chain:{spec.source_run_id}"
    _ensure_data_chain_scope(root, repository, session_id=body.session_id, chain_id=chain_id,
                             active_head_run_id=spec.source_run_id)
    service = OperationService(repository, AgentEventStream(repository.root), handler_factory=manual_data_handler)
    try:
        proposal = review_data_operation(service, body.session_id, chain_id, spec, preview)
    except ProposalConfirmationError as exc:
        raise WorkbenchAPIError(status_code=409, code="DATA_OPERATION_CONFLICT",
                                message="A different typed proposal already owns this preview fingerprint.",
                                details={"operation_id": spec.operation_id}) from exc
    return service, proposal


def _confirm_review(service, proposal, spec, preview):
    return service.confirm_proposal(proposal.proposal_id, revision=proposal.revision, fingerprint=proposal.fingerprint,
                                    actor_type="human_ui", current_context_fingerprint=preview.fingerprint,
                                    current_active_head_run_id=spec.source_run_id)


def _ensure_session(repository: JsonlSessionRepository, session_id: str, chain_id: str) -> None:
    try:
        metadata = repository.get_metadata(session_id)
    except (KeyError, ValueError):
        repository.create_session(session_id, chain_id=chain_id, role="chain")
        return
    if metadata.get("role") != "chain" or metadata.get("chain_id") != chain_id:
        raise WorkbenchAPIError(
            status_code=409,
            code="DATA_OPERATION_SCOPE_INVALID",
            message="The manual data operation session is outside this Chain scope.",
            details={"session_id": session_id, "chain_id": chain_id},
        )


def _ensure_data_chain_scope(
    root,
    repository: JsonlSessionRepository,
    *,
    session_id: str,
    chain_id: str,
    active_head_run_id: str,
) -> None:
    _ensure_session(repository, session_id, chain_id)
    try:
        ensure_chain_root(
            root / "workbench",
            runs_root=root / "runs",
            chain_id=chain_id,
            active_head_run_id=active_head_run_id,
            agent_session_id=session_id,
        )
    except ChainHeadConflict as exc:
        raise WorkbenchAPIError(
            status_code=409,
            code="DATA_OPERATION_STALE",
            message="The typed operation Chain active head changed before confirmation.",
            details={"chain_id": chain_id, "reason": str(exc)},
        ) from exc


@router.post("/data-operations/column-cast/preview")
def preview_column_cast(project_root: str, body: DataColumnCastRequest) -> ColumnCastPreviewed:
    root = _root(project_root)
    spec = _spec(body)
    preview = _preview_or_error(root, spec, confirm=False)
    return {"spec": spec.to_dict(), "preview": preview.to_dict()}


@router.post("/data-operations/column-cast/confirm")
async def confirm_column_cast(
    project_root: str,
    body: DataColumnCastConfirmRequest,
) -> OperationConfirmed:
    return await _confirm_cast(_root(project_root), body, _spec(body))


@cast_confirmation()
async def _confirm_cast(root, body, spec):
    preview = _preview_or_error(root, spec, confirm=True)
    if preview.fingerprint != body.preview_fingerprint:
        raise WorkbenchAPIError(
            status_code=409,
            code="DATA_OPERATION_STALE",
            message="The preview fingerprint no longer matches the source data.",
            details={"expected": preview.fingerprint, "received": body.preview_fingerprint},
        )
    if preview.status != "ready":
        details = ({"blocked_columns": [item.column for item in preview.items if item.status != "ready"]}
                   if isinstance(spec, DataColumnsCastSpecV1) else {"failure_count": preview.failure_count})
        raise WorkbenchAPIError(status_code=422, code="DATA_OPERATION_BLOCKED",
                                message="The cast preview has blocking conversion failures.", details=details)
    service, proposal = _manual_data_review(root, body, spec, preview)
    try:
        record = _confirm_review(service, proposal, spec, preview)
        record = await service.execute_confirmed_operation(
            record.record_id,
            project_root=root,
            current_context_fingerprint=preview.fingerprint,
            current_active_head_run_id=spec.source_run_id,
        )
    except PermissionError as exc:
        raise WorkbenchAPIError(status_code=403, code="OPERATION_PERMISSION_DENIED", message=str(exc)) from exc
    except ProposalStaleError as exc:
        raise WorkbenchAPIError(
            status_code=409,
            code="DATA_OPERATION_STALE",
            message="The typed data operation became stale before execution.",
            details={"proposal_id": proposal.proposal_id},
        ) from exc
    except ProposalConfirmationError as exc:
        raise WorkbenchAPIError(
            status_code=409,
            code="DATA_OPERATION_CONFLICT",
            message="The typed data proposal is no longer confirmable.",
            details={"proposal_id": proposal.proposal_id},
        ) from exc
    return {
        "proposal": service.proposal_store.latest_revision(proposal.proposal_id).to_dict(),
        "operation": record.to_dict(),
        "status": record.status,
    }


@router.post("/data-operations/columns-cast/preview")
def preview_columns_cast(project_root: str, body: DataColumnsCastRequest) -> ColumnsCastPreviewed:
    root = _root(project_root)
    spec = _batch_spec(body)
    preview = _preview_or_error(root, spec, confirm=False)
    return {"spec": spec.to_dict(), "preview": preview.to_dict()}


@router.post("/data-operations/columns-cast/confirm")
async def confirm_columns_cast(
    project_root: str,
    body: DataColumnsCastConfirmRequest,
) -> OperationConfirmed:
    return await _confirm_cast(_root(project_root), body, _batch_spec(body))


@router.post("/data-operations/feature-recipe/preview")
def preview_feature_recipe_route(project_root: str, body: FeatureRecipeRequest) -> FeatureRecipePreviewed:
    root = _root(project_root)
    spec = _feature_recipe_spec(body)
    preview = _data_preview_or_error(root, spec, preview_feature_recipe, "data.feature_recipe", "FeatureRecipe")
    return {"spec": spec.to_dict(), "preview": preview.to_dict()}


@router.post("/data-operations/feature-recipe/confirm")
def confirm_feature_recipe_route(
    project_root: str,
    body: FeatureRecipeConfirmRequest,
) -> FeatureRecipeApplied:
    root = _root(project_root)
    spec = _feature_recipe_spec(body)
    preview, effect = _confirm_data_or_error(
        root, spec, body.preview_fingerprint, confirm_feature_recipe, "data.feature_recipe", "FeatureRecipe")
    record_ui_action(
        root, source="POST /data-operations/feature-recipe/confirm", steps=["data.feature_recipe"],
        run_id=spec.source_run_id, node_id=spec.source_node_id,
    )
    return {"status": "completed", "effect": effect.to_dict(), "preview": preview.to_dict()}


@router.post("/data-operations/transform/preview")
def preview_data_transform_route(project_root: str, body: DataTransformRequest) -> DataTransformPreviewed:
    root = _root(project_root)
    spec = _data_transform_spec(body)
    preview = _data_preview_or_error(root, spec, preview_data_transform, f"data.{spec.operation}", "data transform")
    return {"spec": spec.to_dict(), "preview": preview.to_dict()}


@router.post("/data-operations/transform/confirm")
def confirm_data_transform_route(
    project_root: str,
    body: DataTransformConfirmRequest,
) -> DataTransformApplied:
    root = _root(project_root)
    spec = _data_transform_spec(body)
    preview, effect = _confirm_data_or_error(
        root, spec, body.preview_fingerprint, confirm_data_transform, f"data.{spec.operation}", "data transform")
    record_ui_action(
        root, source="POST /data-operations/transform/confirm", steps=[f"data.{spec.operation}"],
        run_id=spec.source_run_id, node_id=spec.source_node_id,
        summary=json.dumps(dict(spec.parameters), ensure_ascii=False, sort_keys=True, default=str)[:500],
    )
    return {"status": "completed", "effect": effect.to_dict(), "preview": preview.to_dict()}


@router.post("/data-operations/model-run")
def start_model_from_data_node_route(
    project_root: str,
    body: DataModelRunRequest,
) -> ModelRunStarted:
    """Dispatch a real OLS run from a confirmed, materialized data-operation node.

    This is intentionally a narrow bridge: it reuses the existing run lifecycle,
    keeps the source node in ``run_inputs`` lineage, and does not invent a second
    estimator path for data operations.
    """

    root = _root(project_root)
    source_path, source, source_node_id = _model_source_or_error(root, body)
    from ..events import get_event_manager
    from ..services.run_service import _submit_run

    table = recorded_table_options(source_path)
    events = get_event_manager()
    if not events.try_acquire_slot():
        raise WorkbenchAPIError(
            status_code=429,
            code="RUN_SLOT_BUSY",
            message="A run is already in progress.",
            details={"source_node_id": source_node_id},
        )
    try:
        started_at = datetime.now(timezone.utc).isoformat()
        result = _submit_run(
            root,
            form={
                "mode": "auto",
                "model_type": body.model_type,
                "covariance": body.covariance,
                "entity_col": body.entity_col,
                "y": body.y,
                "x": ",".join(body.x),
                **({"sheet_name": table["sheet_name"]} if table.get("sheet_name") else {}),
                **({"transpose": "true"} if table.get("transpose") else {}),
            },
            upload_file=source_path,
            upload_filename=Path(source["artifact"].get("path") or "data.csv").name,
            started_at=started_at,
            rerun_of=body.source_run_id,
            from_node=source_node_id,
            rerun_reason="data_operation_model",
            dataset_source={
                "source_run_id": body.source_run_id,
                "op_node_id": source_node_id,
                "source_artifact_id": body.source_artifact_id,
                "source_node_hash": source.get("node_hash"),
            },
        )
    except WorkbenchAPIError:
        events.release_slot(None)
        raise
    except Exception as exc:
        events.release_slot(None)
        raise WorkbenchAPIError(
            status_code=422,
            code="DATA_MODEL_DISPATCH_FAILED",
            message="The data node could not be submitted to the existing model lifecycle.",
            details={"reason": str(exc), "source_node_id": source_node_id},
        ) from exc
    record_ui_action(
        root, source="POST /data-operations/model-run", steps=["run.submit"],
        run_id=body.source_run_id, node_id=source_node_id, produced_run_id=str(result["run_id"]),
        summary=f"model_type={body.model_type}",
    )
    return {
        "status": result["status"],
        "run_id": result["run_id"],
        "model_type": body.model_type,
        "source_lineage": {
            "source_run_id": body.source_run_id,
            "source_node_id": source_node_id,
            "source_artifact_id": body.source_artifact_id,
            "source_node_hash": source.get("node_hash"),
        },
    }


@router.post("/data-operations/code-execute/preview")
def preview_code_execute_route(project_root: str, body: CodeExecuteRequest) -> CodeExecutePreviewed:
    root = _root(project_root)
    spec = _code_spec(body)
    preview = _code_preview_or_error(root, spec, confirm=False)
    return {"spec": spec.to_dict(), "preview": preview.to_dict()}


@router.post("/data-operations/code-execute/risk-authorize")
def authorize_code_execute_risk(
    project_root: str,
    body: CodeExecuteRiskAuthorizationRequest,
) -> RiskAuthorized:
    root = _root(project_root)
    spec = _code_spec(body)
    preview = _code_preview_or_error(root, spec, confirm=True)
    _require_ready_code_preview(body, preview)
    service, proposal = _manual_data_review(root, body, spec, preview)
    try:
        _confirm_review(service, proposal, spec, preview)
        grant = service.risk_authorization_store.issue(
            operation_id="code.execute",
            operation_version="v1",
            proposal_id=proposal.proposal_id,
            revision=proposal.revision,
            fingerprint=proposal.fingerprint,
            session_id=proposal.session_id,
            chain_id=proposal.chain_id,
            active_head_run_id=spec.source_run_id,
            actor_type="human_ui",
        )
    except PermissionError as exc:
        raise WorkbenchAPIError(status_code=403, code="OPERATION_PERMISSION_DENIED", message=str(exc)) from exc
    except ProposalStaleError as exc:
        raise WorkbenchAPIError(
            status_code=409,
            code="DATA_OPERATION_STALE",
            message="The typed data operation became stale before risk authorization.",
            details={"proposal_id": proposal.proposal_id},
        ) from exc
    except ProposalConfirmationError as exc:
        raise WorkbenchAPIError(
            status_code=409,
            code="DATA_OPERATION_CONFLICT",
            message="The typed data proposal is no longer confirmable.",
            details={"proposal_id": proposal.proposal_id},
        ) from exc
    return {
        "proposal": service.proposal_store.latest_revision(proposal.proposal_id).to_dict(),
        "risk_authorization": grant.to_dict(include_token=True),
        "status": "risk_authorized",
    }


@router.post("/data-operations/code-execute/confirm")
async def confirm_code_execute(
    project_root: str,
    body: CodeExecuteConfirmRequest,
) -> OperationConfirmed:
    root = _root(project_root)
    spec = _code_spec(body)
    preview = _code_preview_or_error(root, spec, confirm=True)
    _require_ready_code_preview(body, preview)
    service, proposal = _manual_data_review(root, body, spec, preview)
    try:
        record = _confirm_review(service, proposal, spec, preview)
        if not body.risk_authorization_id or not body.risk_authorization_token:
            raise RiskAuthorizationRequired(
                "code.execute requires explicit risk authorization before apply"
            )
        record = await service.execute_confirmed_operation(
            record.record_id,
            project_root=root,
            current_context_fingerprint=preview.fingerprint,
            current_active_head_run_id=spec.source_run_id,
            risk_authorization_id=body.risk_authorization_id,
            risk_authorization_token=body.risk_authorization_token,
        )
    except RiskAuthorizationExpired as exc:
        raise WorkbenchAPIError(
            status_code=409,
            code="RISK_AUTHORIZATION_EXPIRED",
            message="The high-risk authorization expired; review the preview again.",
            details={"proposal_id": proposal.proposal_id},
        ) from exc
    except RiskAuthorizationReplay as exc:
        raise WorkbenchAPIError(
            status_code=409,
            code="RISK_AUTHORIZATION_REPLAY",
            message="The high-risk authorization has already been consumed.",
            details={"proposal_id": proposal.proposal_id},
        ) from exc
    except RiskAuthorizationStale as exc:
        raise WorkbenchAPIError(
            status_code=409,
            code="RISK_AUTHORIZATION_STALE",
            message="The high-risk authorization no longer matches this preview or active head.",
            details={"proposal_id": proposal.proposal_id},
        ) from exc
    except RiskAuthorizationRequired as exc:
        raise WorkbenchAPIError(
            status_code=409,
            code="RISK_AUTHORIZATION_REQUIRED",
            message="A high-risk operation needs explicit risk authorization before it can run.",
            details={
                "proposal_id": proposal.proposal_id,
                "operation_id": "code.execute",
                "risk_authorization_endpoint": "/data-operations/code-execute/risk-authorize",
            },
        ) from exc
    except NondeterministicCodeError as exc:
        raise WorkbenchAPIError(
            status_code=409,
            code="CODE_NOT_DETERMINISTIC",
            message=(
                "The code produced a different result when it was run again, so it is "
                "not a deterministic transform. Nothing was written."
            ),
            details={"proposal_id": proposal.proposal_id, "reason": str(exc)},
        ) from exc
    except PermissionError as exc:
        raise WorkbenchAPIError(status_code=403, code="OPERATION_PERMISSION_DENIED", message=str(exc)) from exc
    except ProposalStaleError as exc:
        raise WorkbenchAPIError(
            status_code=409,
            code="DATA_OPERATION_STALE",
            message="The typed data operation became stale before execution.",
            details={"proposal_id": proposal.proposal_id},
        ) from exc
    except ProposalConfirmationError as exc:
        raise WorkbenchAPIError(
            status_code=409,
            code="DATA_OPERATION_CONFLICT",
            message="The typed data proposal is no longer confirmable.",
            details={"proposal_id": proposal.proposal_id},
        ) from exc
    except OperationRecordTransitionError as exc:
        raise WorkbenchAPIError(
            status_code=409,
            code="RISK_AUTHORIZATION_REPLAY",
            message=(
                "This operation already has an execution claim with another "
                "risk authorization."
            ),
            details={"proposal_id": proposal.proposal_id},
        ) from exc
    except RiskAuthorizationError as exc:
        raise WorkbenchAPIError(
            status_code=409,
            code="RISK_AUTHORIZATION_INVALID",
            message="The high-risk authorization could not be validated.",
            details={"proposal_id": proposal.proposal_id, "reason": str(exc)},
        ) from exc
    return {
        "proposal": service.proposal_store.latest_revision(proposal.proposal_id).to_dict(),
        "operation": record.to_dict(),
        "status": record.status,
    }


@router.get("/figures/ai-context")
def get_figure_ai_context(
    project_root: str,
    run_id: str,
    artifact_id: str,
) -> FigureAiContext:
    """Resolve a figure's chart type and backing numeric source for AI interpretation."""

    root = _root(project_root)
    try:
        return resolve_figure_ai_context(root, run_id=run_id, artifact_id=artifact_id)
    except (FigureContextError, FileNotFoundError, KeyError, ValueError) as exc:
        raise WorkbenchAPIError(
            status_code=404,
            code="FIGURE_CONTEXT_NOT_FOUND",
            message="The figure or its numeric source could not be resolved.",
            details={"run_id": run_id, "artifact_id": artifact_id, "reason": str(exc)},
        ) from exc


@router.get("/data-operations/column-cast/context")
def get_column_cast_context(
    project_root: str,
    source_run_id: str,
    source_node_id: str,
) -> ColumnCastContext:
    root = _root(project_root)
    try:
        return resolve_data_column_cast_context(
            root,
            source_run_id=source_run_id,
            source_node_id=source_node_id,
        )
    except (DataColumnCastValidationError, FileNotFoundError, KeyError, ValueError) as exc:
        raise WorkbenchAPIError(
            status_code=422,
            code="DATA_OPERATION_INVALID",
            message="The selected graph node is not a materialized dataset source.",
            details={"operation_id": "data.column.cast", "reason": str(exc)},
        ) from exc


@router.get("/data-operations/column-cast/by-child-node")
def get_column_cast_operation_by_child_node(
    project_root: str,
    child_node_id: str,
) -> OperationLookup:
    """Resolve the durable operation record from its typed child-node binding."""

    root = _root(project_root)
    store = OperationRecordStore(root / "workbench", create=False)
    matches = [
        record
        for record in store.list_records()
        if record.operation_id in DATA_EFFECTS
        and record.execution.get("bindings", {}).get("data_child_node_id") == child_node_id
    ]
    if not matches:
        raise WorkbenchAPIError(
            status_code=404,
            code="DATA_OPERATION_NOT_FOUND",
            message="No typed data operation record is bound to this child node.",
            details={"child_node_id": child_node_id},
        )
    matches.sort(key=lambda record: record.updated_at)
    return {"operation": matches[-1].to_dict()}


@router.get("/data-operations/column-cast/{record_id}")
def get_column_cast_operation(record_id: str, project_root: str) -> OperationLookup:
    root = _root(project_root)
    try:
        record = OperationRecordStore(root / "workbench", create=False).get(record_id)
    except (KeyError, ValueError) as exc:
        raise WorkbenchAPIError(
            status_code=404,
            code="DATA_OPERATION_NOT_FOUND",
            message="The typed data operation record was not found.",
            details={"record_id": record_id},
        ) from exc
    if record.operation_id not in DATA_EFFECTS:
        raise WorkbenchAPIError(
            status_code=404,
            code="DATA_OPERATION_NOT_FOUND",
            message="The typed data operation record was not found.",
            details={"record_id": record_id},
        )
    return {"operation": record.to_dict()}

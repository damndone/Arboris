"""Domain constructors for Notebook-owned Pipeline Draft materialization.

The HTTP draft routes and the Notebook materializer must create the same draft
shape.  These functions contain no request models and never execute a draft;
they only validate the source identity and persist a reviewable Draft.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Mapping

from ..lineage.node_write_validation import NodeWriteOperationRequestV1, validate_rerun_operation_target
from ..domain import RERUN_PARENT_STATUSES
from ..lineage.pipeline_drafts import (
    PipelineDraftStore,
    apply_model_params,
    bind_genesis_editor,
    StoredDraft,
    compute_executable_draft_hash,
    new_draft_id,
    schema_hash,
    utc_now,
    validate_draft_id,
)
from ..lineage.upload_store import verify_upload
from ..repository.run_repository import _resolve_project_runs_dir
from ..lineage.role_inputs_from_ctx import STRUCTURAL_FOCAL_FAMILIES
from ..lineage.role_layer import canonicalize_focal_x
from ..run_request import parse_column_selector
from .run_service import merge_form_overrides
from pydantic import ValidationError


def validate_genesis_options(changes: Mapping[str, Any], upload_sha256: object) -> dict[str, Any]:
    """Validate the proposal with the same owner, source and covariance used for its draft."""
    from ..contracts.workflow.contracts import proposed_model_params

    return bind_proposed_model_options(proposed_model_params(changes), upload_sha256)


def bind_proposed_model_options(params: Mapping[str, Any], upload_sha256: object) -> dict[str, Any]:
    """Bind a new proposal to its pinned source and executable model before opening a draft."""
    from ..contracts.workflow.recipes import recipe_contract_for_model_type
    from ..model_options import bind_new_model_options

    model_type = params.get("model_type")
    options = params.get("model_options")
    recipe = recipe_contract_for_model_type(model_type)
    if recipe is not None:
        reference = f"upload:{upload_sha256}" if isinstance(upload_sha256, str) and upload_sha256 else ""
        options = recipe.bind_server_owned_options(options, source_reference=reference)
    elif "model_options" not in params:
        return dict(params)
    bound = bind_new_model_options(model_type, options)
    return _project_covariance(params, bound.payload)


def _saved_columns(value):
    """Read both legacy CSV selectors and saved JSON arrays, including non-string legacy names."""
    if isinstance(value, str):
        try:
            decoded = json.loads(value) if value.lstrip().startswith("[") else None
        except json.JSONDecodeError:
            decoded = None
        value = decoded if isinstance(decoded, list) else value.split(",")
    if not isinstance(value, list):
        return [str(value).strip()]
    return [text for item in value if (text := str(item).strip())]


def saved_schema_values(editable_schema, form):
    """Preserve server-owned candidates for column roles. Regressors remain drop-only."""
    controls = []
    for item in editable_schema:
        control = dict(item)
        key = control.get("key")
        value = form.get(key)
        if value not in (None, ""):
            if control.get("kind") == "columns":
                value = _saved_columns(value)
                if key == "x" or not control.get("options"):
                    control["options"] = value
            control["value"] = value
        controls.append(control)
    return controls


def with_focal_control(
    editable_schema: list[dict[str, Any]],
    form: Mapping[str, Any],
    model_type: str,
) -> list[dict[str, Any]]:
    if model_type in STRUCTURAL_FOCAL_FAMILIES:
        return editable_schema
    if any(item.get("key") == "focal_x" for item in editable_schema):
        return editable_schema
    try:
        x_columns = parse_column_selector(form.get("x", ""), "x")
    except ValueError:
        return editable_schema
    if not x_columns:
        return editable_schema
    value = canonicalize_focal_x(form.get("focal_x", ""), x_columns)
    return [
        *editable_schema,
        {
            "key": "focal_x",
            "kind": "multiselect",
            "label": "Focal explanatory variable(s)",
            "options": list(x_columns),
            "value": value,
        },
    ]


def _source_params_from_schema(editable_schema: list[dict[str, Any]]) -> dict[str, Any]:
    return {item["key"]: item.get("value") for item in editable_schema if item.get("key")}


def normalize_ols_genesis_model_params(model_params: Mapping[str, Any]) -> dict[str, Any]:
    """Validate historical linear-model drafts without changing their saved payload or owner."""
    from ..contracts.workflow.options import covariance_validators

    family = model_params.get("model_type")
    validators = covariance_validators()
    if family not in validators or "model_options" not in model_params:
        return dict(model_params)
    options = model_params["model_options"]
    if not isinstance(options, Mapping):
        raise ValueError("MODEL_OPTIONS_UNSUPPORTED_FOR_OLS_GENESIS")
    if options:
        try:
            validators[family](options, family=family)
        except ValueError as exc:
            raise ValueError(getattr(exc, "error_code", str(exc))) from exc
    return _project_covariance(model_params, options)


def _project_covariance(params, options):
    from ..contracts.workflow.options import covariance_validators

    result = {**params, "model_options": dict(options)}
    if result.get("model_type") in covariance_validators() and "covariance" in options:
        if result.get("covariance") is not None and result["covariance"] != options["covariance"]:
            raise ValueError("MODEL_OPTIONS_COVARIANCE_CONFLICT")
        result["covariance"] = options["covariance"]
    return result


def _provenance_payload(provenance: Mapping[str, str] | None) -> dict[str, str] | None:
    if provenance is None:
        return None
    if not provenance or any(
        not isinstance(key, str) or not isinstance(value, str) or not value
        for key, value in provenance.items()
    ):
        raise ValueError("notebook_provenance must contain nonempty string values")
    return {str(key): str(value) for key, value in provenance.items()}


def _resolved_draft_id(draft_id: str | None) -> str:
    resolved = new_draft_id() if draft_id is None else draft_id
    validate_draft_id(resolved)
    return resolved


def draft_target(ref):
    if ref["source_model_node_id"] != ref["source_op_node_id"]:
        raise ValueError("SOURCE_MODEL_NODE_MISMATCH")
    return NodeWriteOperationRequestV1(
        request_id="notebook_option_materialization",
        operation="rerun",
        context_version="node-operation-context/v1",
        context_fingerprint=ref["source_context_fingerprint"],
        owner_run_id=ref["source_run_id"],
        op_node_id=ref["source_op_node_id"],
        node_hash=ref["source_node_hash"],
        forest_node_key=ref["source_forest_node_key"],
        owner_resolution="single_candidate",
        active_head_run_id=ref["source_run_id"],
    )


def draft_controls(contract, form):
    schema = saved_schema_values(contract.editable_schema, form)
    return with_focal_control(schema, form, contract.op_type)


def checked_draft_contract(draft, contract, inputs):
    from dataclasses import replace
    from ..research_contracts import same_request

    ref = draft["created_from"]
    nodes = {node["node_type"]: node for node in draft["graph"]["nodes"]}
    model, dataset = nodes["model"], nodes["input.dataset"]
    sha = inputs["upload"]["sha256"]
    schema = draft_controls(contract, inputs["form"])
    if (ref["source_input_fingerprint"] != sha or dataset.get("run_input_id") != ref["source_run_id"]
            or dataset.get("schema_fingerprint") != (inputs.get("dag_hash") or sha)
            or model.get("model_type") != contract.op_type or model.get("schema_id") != contract.schema_id
            or not same_request(model.get("editable_schema"), schema)
            or not same_request(model.get("source_params"), _source_params_from_schema(schema))):
        raise ValueError("SOURCE_CONTRACT_CHANGED")
    return replace(contract, editable_schema=schema)


def create_rerun_draft_from_node(
    project_root: Path,
    *,
    source_run_id: str,
    source_model_node_id: str,
    source_op_node_id: str,
    source_node_hash: str,
    source_forest_node_key: str | None,
    source_context_fingerprint: str,
    model_options: Mapping[str, Any] | None = None,
    notebook_provenance: Mapping[str, str] | None = None,
    persist: bool = True,
    draft_id: str | None = None,
) -> StoredDraft:
    """Create one source-pinned rerun-child Draft without executing it."""

    from .rerun_service import RerunSource, rerun_input_fingerprint

    root = Path(project_root)
    resolved_draft_id = _resolved_draft_id(draft_id)
    source = RerunSource(root, source_run_id)
    if source.manifest.get("status") not in RERUN_PARENT_STATUSES:
        raise ValueError("SOURCE_RUN_NOT_TERMINAL")
    ref = dict(source_run_id=source_run_id, source_model_node_id=source_model_node_id,
               source_op_node_id=source_op_node_id, source_node_hash=source_node_hash,
               source_context_fingerprint=source_context_fingerprint)
    created = {"source_type": "run", **ref, "source_forest_node_key": source_forest_node_key or source_node_hash}
    request = draft_target(created)
    try:
        node = validate_rerun_operation_target(source.root.parent, request)
    except (ValidationError, ValueError) as exc:
        reason = {"invalid_operation_target: op_node_id": "SOURCE_MODEL_NODE_NOT_FOUND",
                  "context_stale: node_index": "SOURCE_NODE_HASH_UNAVAILABLE",
                  "context_mismatch: node_hash": "SOURCE_NODE_HASH_MISMATCH"}.get(str(exc))
        raise ValueError(reason or f"SOURCE_CONTEXT_MISMATCH: {exc}") from exc

    contract = source.contract(node)
    if contract is None:
        raise ValueError("MODEL_NODE_NOT_ELIGIBLE")
    try:
        inputs = source.inputs
    except (FileNotFoundError, OSError, ValueError) as exc:
        raise ValueError("SOURCE_RUN_INPUTS_UNAVAILABLE") from exc
    source_input_fingerprint = (inputs.get("upload") or {}).get("sha256")
    if not source_input_fingerprint:
        raise ValueError("SOURCE_INPUT_FINGERPRINT_UNAVAILABLE")
    form = inputs["form"]
    editable_schema = draft_controls(contract, form)
    source_params = _source_params_from_schema(editable_schema)
    now = utc_now()
    draft: dict[str, Any] = {
        "draft_id": resolved_draft_id,
        "schema_version": "pipeline_draft.v1",
        "created_at": now,
        "updated_at": now,
        "status": "draft",
        "created_from": {**created, "source_input_fingerprint": source_input_fingerprint,
                         "rerun_input_fingerprint": rerun_input_fingerprint(inputs)},
        "graph": {
            "nodes": [
                {
                    "node_id": "input_1",
                    "node_type": "input.dataset",
                    "source_type": "run_input",
                    "run_input_id": source_run_id,
                    "schema_fingerprint": inputs.get("dag_hash") or source_input_fingerprint,
                    "input_fingerprint": source_input_fingerprint,
                    "columns_summary": [{"name": key} for key in sorted(form)],
                    "status": "bound",
                },
                {
                    "node_id": "model_1",
                    "node_type": "model",
                    "model_family": "regression",
                    "model_type": contract.op_type,
                    "schema_id": contract.schema_id,
                    "editable_schema": editable_schema,
                    "editable_schema_hash": schema_hash(editable_schema),
                    "source_ref": ref,
                    "source_params": source_params,
                    "params": dict(source_params),
                },
            ],
            "edges": [{"from": "input_1", "to": "model_1"}],
        },
        "default_execution_mode": "rerun_child",
    }
    if model_options:
        change = {"model_options": dict(model_options)}
        apply_model_params(draft["graph"]["nodes"][1], {**source_params, **change})
        merge_form_overrides(form, change)
    return _finish_draft(root, draft, notebook_provenance, persist)


def create_genesis_draft(
    project_root: Path,
    *,
    upload_sha256: str,
    filename: str,
    sheet_names: tuple[str, ...],
    columns: tuple[str, ...],
    model_family: str = "regression",
    model_params: Mapping[str, Any] | None = None,
    exploration_context: Mapping[str, Any] | None = None,
    notebook_provenance: Mapping[str, str] | None = None,
    draft_id: str | None = None,
    persist: bool = True,
    transpose: bool = False,
) -> StoredDraft:
    """Create one parentless, upload-bound genesis Draft without executing it.

    One declared worksheet is the one to read. A workbook that offers several leaves the choice open.
    """

    root = Path(project_root)
    resolved_draft_id = _resolved_draft_id(draft_id)
    _resolve_project_runs_dir(str(root))
    if not re.fullmatch(r"[0-9a-f]{64}", upload_sha256):
        raise ValueError("UPLOAD_NOT_FOUND")
    try:
        verify_upload(root, upload_sha256)
    except (OSError, ValueError) as exc:
        raise ValueError("UPLOAD_NOT_FOUND") from exc
    if not filename or Path(filename).name != filename:
        raise ValueError("FILENAME_INVALID")
    safe_columns = tuple(str(column) for column in columns if str(column))
    requested_model_type = (model_params or {}).get("model_type") if model_params else None
    model_node: dict[str, Any] = {
        "node_id": "model_1",
        "node_type": "model",
        "model_family": model_family,
        "model_type": requested_model_type if isinstance(requested_model_type, str) else "auto",
        "params": dict(model_params or {}),
        "status": "pending",
    }
    schema_model_type = requested_model_type if isinstance(requested_model_type, str) else None
    bind_genesis_editor(
        model_node, schema_model_type, safe_columns,
        gateway=schema_model_type == "custom" and model_family == "custom",
    )
    draft: dict[str, Any] = {
        "draft_id": resolved_draft_id,
        "schema_version": "pipeline_draft.v1",
        "created_at": utc_now(),
        "updated_at": utc_now(),
        "status": "draft",
        "created_from": {
            "source_type": "genesis",
            "source_input_fingerprint": upload_sha256,
        },
        "graph": {
            "nodes": [
                {
                    "node_id": "source_1",
                    "node_type": "input.upload",
                    "upload": {"sha256": upload_sha256, "filename": filename},
                    "sheet_names": list(sheet_names),
                    "status": "bound",
                },
                {
                    "node_id": "table_1",
                    "node_type": "table",
                    "params": {"sheet_name": sheet_names[0] if len(sheet_names) == 1 else None, "transpose": transpose},
                    "columns": list(safe_columns),
                    "status": "pending",
                },
                model_node,
            ],
            "edges": [
                {"from": "source_1", "to": "table_1"},
                {"from": "table_1", "to": "model_1"},
            ],
        },
        "default_execution_mode": "genesis",
    }
    if exploration_context is not None:
        draft["exploration_context"] = dict(exploration_context)
    return _finish_draft(root, draft, notebook_provenance, persist)


def _finish_draft(root, draft, notebook_provenance, persist):
    provenance = _provenance_payload(notebook_provenance)
    if provenance is not None:
        draft["notebook_provenance"] = provenance
    if not persist:
        return StoredDraft(draft=draft, draft_hash=compute_executable_draft_hash(draft))
    try:
        return PipelineDraftStore(root).create(draft)
    except Exception as exc:
        raise ValueError(str(exc)) from exc


__all__ = ["create_genesis_draft", "create_rerun_draft_from_node"]

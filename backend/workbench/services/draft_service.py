"""Validate, snapshot and dispatch one revision of a pipeline draft."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import HTTPException

from ..artifacts import durable_file
from ..events import get_event_manager
from ..api_errors import WorkbenchAPIError
from ..lineage.pipeline_drafts import (
    PipelineDraftStore, StoredDraft, EXECUTED_DRAFT_FILENAME, check, same_draft_origin, utc_now, validate_draft_for_execution,
)
from ..lineage.rerun_provenance import run_rerun_from_from_context
from ..lineage.run_inputs import read_run_inputs
from ..lineage.upload_store import verify_upload
from ..model_options import ModelOptionsError, canonicalize_model_options, parse_model_options
from ..research_contracts import same_request
from .run_service import RunSubmission, _submit_run, encode_form_override
from .rerun_service import RerunService, RerunServiceError, RerunSubmissionRequest
from .draft_materialization import draft_target, normalize_ols_genesis_model_params


def validate_exploration_context(root: Path, draft: dict[str, Any]) -> dict[str, Any] | None:
    """Revalidate a pre-model exploration binding before OLS execution."""
    context = draft.get("exploration_context")
    if not isinstance(context, dict):
        return
    from ..statistical_exploration import (
        ExplorationSpec,
        StatisticalExplorationValidationError,
        exploration_fingerprint,
        resolve_statistical_source,
    )

    spec_payload = context.get("spec")
    if not isinstance(spec_payload, dict):
        raise HTTPException(status_code=409, detail="STATISTICAL_EXPLORATION_STALE")
    try:
        spec = ExplorationSpec.from_dict(spec_payload)
        resolved, _ = resolve_statistical_source(
            root,
            source_run_id=str(context["source_run_id"]),
            source_node_id=str(context["source_node_id"]),
            source_artifact_id=str(context["source_artifact_id"]),
        )
        if resolved.get("source_sha256") != context.get("source_sha256"):
            raise ValueError("source artifact fingerprint changed")
        expected = exploration_fingerprint(str(context["source_sha256"]), spec)
        if expected != context.get("exploration_fingerprint"):
            raise ValueError("exploration fingerprint changed")
    except (KeyError, TypeError, ValueError, StatisticalExplorationValidationError) as exc:
        raise HTTPException(status_code=409, detail="STATISTICAL_EXPLORATION_STALE") from exc
    return {
        "source_run_id": resolved["source_run_id"],
        "op_node_id": resolved["source_node_id"],
        "source_artifact_id": resolved["source_artifact_id"],
        "source_sha256": resolved["source_sha256"],
    }


def _draft_run_family_id(draft: dict[str, Any]) -> str | None:
    """Read an explicit Notebook line pin from the Draft handoff."""

    provenance = draft.get("notebook_provenance")
    if not isinstance(provenance, dict):
        return None
    value = provenance.get("run_family_id")
    return value if isinstance(value, str) and value else None


def _project_native_family_params_for_execution(
    model: dict[str, Any],
    params: dict[str, Any],
) -> dict[str, Any]:
    """Project canonical family controls through the declared wire builder."""

    from ..contracts.workflow.proposal import single_model_spec
    from ..contracts.model.family import model_family_contract
    from ..contracts.common.errors import OperationValidationError

    model_type = params.get("model_type") or model.get("model_type")
    try:
        family = model_family_contract(model_type)
    except OperationValidationError:
        return params
    if not family.builds_native_params:
        return params

    projected = dict(params)
    for control in model.get("editable_schema") or ():
        if not isinstance(control, dict):
            continue
        canonical = control.get("key")
        aliases = control.get("satisfied_by")
        if (
            isinstance(canonical, str)
            and canonical not in projected
            and isinstance(aliases, list)
        ):
            for alias in aliases:
                if alias in projected:
                    projected[canonical] = projected[alias]
                    break

    try:
        family_spec = single_model_spec(
            family, projected, branch_id="genesis", fields=(*family.context_spec_fields, "estimation_engine")
        )
        branch = family_spec["branches"][0]
        built = family.build_model_params(
            family_spec, branch, list(branch["predictors"]),
            str(family_spec.get("covariance") or family.new_analysis_covariance or family.default_covariance),
        )
        execution_params = dict(params)
        for field_name in family.context_spec_fields:
            execution_params.pop(field_name, None)
        execution_params.update(built)
        return execution_params
    except OperationValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def execute_genesis_draft(
    draft_id: str,
    root: Path,
    store: PipelineDraftStore,
    first: StoredDraft,
    *,
    validated_draft_hash: str,
    execution_mode: str,
    idempotency_key: str | None,
    dataset_source: dict[str, Any] | None = None,
) -> dict[str, Any]:
    if execution_mode != "genesis":
        raise HTTPException(status_code=409, detail="GENESIS_MODE_REQUIRED")
    return _execute_draft(root, store, draft_id, first, validated_draft_hash, execution_mode, idempotency_key,
                          lambda draft: _genesis_submission(root, draft, dataset_source))


def execute_rerun_child_draft(
    draft_id: str,
    root: Path,
    store: PipelineDraftStore,
    first: StoredDraft,
    *,
    validated_draft_hash: str,
    execution_mode: str,
    idempotency_key: str | None,
) -> dict[str, Any]:
    if execution_mode != "rerun_child":
        raise HTTPException(status_code=409, detail="RERUN_CHILD_MODE_REQUIRED")
    return _execute_draft(root, store, draft_id, first, validated_draft_hash, execution_mode, idempotency_key,
                          lambda draft: _rerun_submission(root, draft, reviewing=False))


def _genesis_submission(root, draft, dataset_source):
    validated_source = validate_exploration_context(root, draft)
    # Only a trusted service adapter may request dataset lineage. An HTTP
    # exploration_context alone never grants this provenance; re-resolve
    # and compare the entire binding before it reaches durable run inputs.
    if dataset_source is not None and dataset_source != validated_source:
        raise HTTPException(status_code=409, detail="GENESIS_DATASET_SOURCE_MISMATCH")
    # --- genesis: synthesize the full form (no parent run to merge) ---
    nodes = {n["node_id"]: n for n in draft["graph"]["nodes"]}
    sha = nodes["source_1"]["upload"]["sha256"]
    filename = nodes["source_1"]["upload"].get("filename") or "upload.csv"
    try:
        upload_path = verify_upload(root, sha)
    except (OSError, ValueError) as exc:
        raise HTTPException(
            status_code=422, detail=f"GENESIS_UPLOAD_UNUSABLE: {exc}"
        ) from exc

    tp = nodes["table_1"].get("params") or {}
    model = nodes["model_1"]
    mp = dict(model.get("params") or {})
    try:
        # Compatibility adapter for already-materialized Notebook drafts;
        # it preserves the server-owned nested OLS options while projecting
        # covariance into the legacy top-level execution field.
        mp = normalize_ols_genesis_model_params(mp)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if "model_options_binding" in mp:
        raise HTTPException(
            status_code=422,
            detail="MODEL_OPTIONS_BINDING_CLIENT_MANAGED",
        )
    model_type = str(mp.get("model_type", "") or "auto")
    mp = _project_native_family_params_for_execution(model, mp)
    from ..contracts.workflow.recipes import RecipeValidationError, recipe_contract_for_model_type

    recipe_contract = recipe_contract_for_model_type(model_type)
    if recipe_contract is not None:
        try:
            # Keep the public Draft recipe-shaped (no exposed y/x), while
            # giving the shared workflow its internal outcome column for
            # early column checks.  The Recipe contract owns this mapping.
            y_val = recipe_contract.runtime_outcome_column(mp)
        except RecipeValidationError as exc:
            raise HTTPException(
                status_code=422, detail=f"GENESIS_RECIPE_RUNTIME_INPUT_INVALID: {exc}"
            ) from exc
        x_val: object = ""
    else:
        x_val = mp.pop("x", "")
        y_val = mp.pop("y", "")
    focal = mp.pop("focal_x", "")
    merged_form = {
        "mode": "auto",
        "model_type": str(mp.pop("model_type", "") or "auto"),
        "y": str(y_val),
        "x": encode_form_override("x", x_val),
        "sheet_name": str(tp.get("sheet_name") or ""),
        "transpose": "true" if tp.get("transpose") else "false",
        "focal_x": encode_form_override("focal_x", focal),
        # remaining model params share POST /runs' form field names. Encode
        # them with the rerun path's rule so structured fields (`labels`)
        # stay objects instead of becoming JSON text the run cannot read.
        **{k: encode_form_override(k, v) for k, v in mp.items()},
    }
    try:
        raw_model_options = merged_form.get("model_options", "{}")
        merged_form["model_options"] = (
            parse_model_options(raw_model_options)
            if isinstance(raw_model_options, str)
            else canonicalize_model_options(raw_model_options)
        )
    except ModelOptionsError as exc:
        raise HTTPException(status_code=422, detail=exc.code) from exc

    return dict(form=merged_form, registered_upload=upload_path, upload_filename=filename,
                                   rerun_reason="workflow_dataset_model" if dataset_source else "initial",
                                   dataset_source=validated_source if dataset_source else None)


def validate_current_draft(root, draft, execution_mode):
    result = validate_draft_for_execution(draft, execution_mode=execution_mode)
    if result.get("validated_execution_mode") == "rerun_child":
        try:
            _rerun_submission(root, draft, reviewing=True)
        except HTTPException as exc:
            result.update(ok=False, executable=False, status="invalid")
            result.pop("validated_draft_hash", None)
            result.pop("validated_execution_mode", None)
            message = ("Review the current source and create a new draft." if exc.status_code == 409
                       else "Revise the draft parameters and validate again.")
            result["checks"].append(check(str(exc.detail), message))
    return result


def _rerun_submission(root, draft, *, reviewing):
    ref = draft["created_from"]
    if not ref.get("rerun_input_fingerprint") or not ref.get("source_forest_node_key"):
        raise HTTPException(status_code=409, detail="SOURCE_REVIEW_REQUIRED")
    model = next(node for node in draft["graph"]["nodes"] if node.get("node_type") == "model")
    source_params = model.get("source_params") or {}
    overrides = {k: v for k, v in model["params"].items()
                 if k not in source_params or not same_request(source_params[k], v)}
    try:
        target = draft_target(ref)
        origin = run_rerun_from_from_context(
            request_id=f"draft:{draft['draft_id']}", owner_run_id=target.owner_run_id, op_node_id=target.op_node_id,
            node_hash=target.node_hash, context_fingerprint=target.context_fingerprint,
        )
        request = RerunSubmissionRequest(
            target.owner_run_id, target.op_node_id, overrides, rerun_reason="pipeline_draft", rerun_from=origin,
            operation_target=target, rerun_input_fingerprint=ref["rerun_input_fingerprint"],
        )
        return RerunService(root).prepare_draft(request, draft, reviewing=reviewing)
    except RerunServiceError as exc:
        invalid = exc.code == "invalid_overrides" or exc.code.isupper()
        raise HTTPException(status_code=422 if invalid else 409, detail=exc.code) from exc
    except (KeyError, ValueError, TypeError, OSError, WorkbenchAPIError) as exc:
        raise HTTPException(status_code=409, detail="SOURCE_REVIEW_REQUIRED") from exc


class ExecutionValidationError(HTTPException):
    def __init__(self, checks):
        super().__init__(status_code=409, detail="VALIDATION_REQUIRED")
        self.checks = checks


def _execute_draft(root, store, draft_id, first, expected, mode, request_key, prepare):
    if first.draft_hash != expected:
        raise HTTPException(status_code=409, detail="VALIDATED_DRAFT_HASH_MISMATCH")
    key = request_key or f"{draft_id}:{expected}:{mode}"
    with store.execution_lock(draft_id):
        current = store.get(draft_id)
        if current.draft_hash != expected or not same_draft_origin(first.draft, current.draft):
            raise HTTPException(status_code=409, detail="VALIDATED_DRAFT_HASH_MISMATCH")
        draft = current.draft
        validation = validate_draft_for_execution(draft, execution_mode=mode)
        if (not validation.get("executable") or validation.get("validated_execution_mode") != mode
                or validation.get("validated_draft_hash") != expected):
            raise ExecutionValidationError(validation.get("checks"))
        from .server_run_artifacts import verify_draft_execution
        from .pinned_run_directory import PinnedRunError

        try:
            existing = verify_draft_execution(store, draft_id, key, expected, mode, previous=draft)
        except (AttributeError, KeyError, OSError, TypeError, ValueError, PinnedRunError) as exc:
            raise HTTPException(status_code=409, detail="DRAFT_IDEMPOTENCY_CONFLICT") from exc
        if existing is not None:
            run_id = existing
        else:
            run_id = _dispatch_draft(root, store, draft_id, key, current, mode, prepare(draft))
        lineage = validation["resolved_execution"]
        if existing is None:
            lineage = {k: v for k, v in lineage.items() if k not in ("execution_mode", "compare_source_available")}

    return {"ok": True, "run_id": run_id, "draft_id": draft_id, "executed_draft_hash": expected,
            "execution_mode": mode, **({"deduped": True} if existing else {}), "produced_lineage": lineage,
            "focus": {"status": "pending_index", "run_id": run_id, "poll": lineage}}


def _dispatch_draft(root, store, draft_id, key, current, mode, submission):
    digest = current.draft_hash

    def record_before_dispatch(run_id):
        run_dir = root / "runs" / run_id
        form = submission["form"]
        saved = form.form if isinstance(form, RunSubmission) else read_run_inputs(run_dir)["form"]
        binding = saved.get("model_options_binding")
        snapshot = {
            "run_id": run_id, "receipt": store.dedupe_path(draft_id, key).name,
            "executed_at": utc_now(), "source_draft_id": draft_id, "executed_draft_hash": digest,
            "execution_request": {"execution_mode": mode, "validated_draft_hash": digest}, "draft": current.draft,
        }
        if isinstance(binding, dict):
            snapshot["model_options_binding"] = binding
        with durable_file(run_dir / EXECUTED_DRAFT_FILENAME, require_identical=True) as output:
            output.write(json.dumps(snapshot, sort_keys=True, indent=2, ensure_ascii=False) + "\n")
        store.record_dedupe(draft_id, key, run_id=run_id, executed_draft_hash=digest)
        store.record_execution_locked(draft_id, run_id=run_id, executed_draft_hash=digest)

    events = get_event_manager()
    if not events.try_acquire_slot():
        raise HTTPException(status_code=429, detail="A run is already in progress.")
    try:
        result = _submit_run(root, **submission, started_at=datetime.now(timezone.utc).isoformat(),
                             run_family_id=_draft_run_family_id(current.draft), before_dispatch=record_before_dispatch)
    except ModelOptionsError as exc:
        events.release_slot(None)
        raise HTTPException(status_code=422, detail=exc.public_detail) from exc
    except Exception:
        events.release_slot(None)
        raise
    return result["run_id"]

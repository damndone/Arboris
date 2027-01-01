"""Run submission, listing, detail, artifacts, report, and SSE event stream.

``POST /runs`` · ``POST /runs/batch`` · ``GET /runs`` · ``GET /runs/{id}`` ·
``GET /runs/{id}/artifacts`` · ``GET /runs/{id}/artifacts/{artifact_id}`` ·
``GET /runs/{id}/report`` · ``GET /runs/{id}/events``.

Thin: parse the request, delegate to services (dispatch / results) and repository
(fs reads), shape the response. Extracted from ``api.py`` in v1.6.10 (Phase 4).
"""
from __future__ import annotations

import asyncio
import inspect
import json
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import quote

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, Response, StreamingResponse
from ..egress import EgressPolicyError, authorize_export
from pydantic import BaseModel, ConfigDict, Field

from .. import analysis_disclosure
from ..analysis_ledger import record_ui_action, upload_sha
from ..api_errors import (
    ERROR_ARTIFACT_NOT_FOUND,
    ERROR_REPORT_NOT_FOUND,
    WorkbenchAPIError,
)
from ..services.family_evidence import bounded_model_family_evidence
from ..services.research_history import post_estimation_page
from ..services.operation_presentation import operation_title
from ..services.calculation_outcome import public_calculation, result_calculation
from ..native_research import native_result_operation, read_native_result_bytes
from ..config import load_config
from ..diagnostic_preview import build_diagnostic_summary_preview, read_diagnostic_summary
from ..domain import UNPUBLISHED_RUN_STATUSES
from ..events import event_name, get_event_manager, run_key
from ..exports import export_xlsx
from ..ingestion import _read_frame
from ..model_options import ModelOptionsError
from ..run_request import RUN_REQUEST_FIELDS, RunRequestError, form_from_request
from ..orchestrator import run_batch_y_workflow
from ..repository.run_repository import (
    _artifact_counts,
    _detect_failed_stage,
    _group_artifacts,
    _list_existing_artifacts,
    _read_artifact_records,
    _read_errors,
    _resolve_artifact_path,
    _resolve_project_runs_dir,
    _resolve_run_root,
    _summarize_manifest,
)
from ..report_export import ReportExportError, export_report
from ..report_contract import ReportContractError, validate_report_packet
from ..report_quality import validate_report_response_quality
from ..report_view_model import build_regression_table, coefficient_export_rows, regression_table_export_rows
from ..figure_plans import ensure_figures
from ..narrative.coefficients import presented_result
from ..report_store import AiReportRecordRequest, list_ai_reports, save_ai_report
from ..services.lmm_result_adapter import VersionedResultReadError
from ..services.results_service import _model_results, _normalize_issue_stream, read_model_coefficient_view
from ..predictive_research.consumer_projection import (
    read_prediction_evidence_from_run_root,
)
from ..predictive_research.schema import PayloadContractError
from ..services.server_run_artifacts import read_saved_run_inputs
from ..services.run_deletion import RunDeletionConfirmationError, RunDeletionService
from ..services.run_lifecycle import follow_run, observed_manifest, read_run_manifest
from ..services.run_service import (
    parse_json_str_array,
    _read_upload_bytes,
    _submit_run,
    _write_upload,
    parse_column_selector,
)
from ._deps import BYTES_PER_GB
from .responses.runs import (
    AiReportList,
    AiReportSaved,
    ArtifactGroups,
    FiguresDrawn,
    BatchRunSubmitted,
    DatasetExportPreview,
    DatasetExportResult,
    RunDeletionPreviewResponse,
    RunDeletionResponse,
    RunDetail,
    RunList,
    RunSubmitted,
    TransformPreflight,
)
from .typed_routes import MediaType, TypedAPIRoute

router = APIRouter(route_class=TypedAPIRoute)


class ReportExportFigure(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    artifact_id: str = Field(min_length=1, max_length=200)
    chart_type: str | None = Field(default=None, max_length=300)


class ReportExportRequest(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    markdown: str = Field(min_length=1, max_length=2_000_000)
    figures: list[ReportExportFigure] = Field(default_factory=list)
    report_id: str | None = Field(default=None, pattern=r"^rpt_[A-Za-z0-9_-]{3,100}$")


_RESULT_TABLE_SECTIONS = frozenset(
    {
        "coefficients",
        "regression_table",
        "table_1",
        "statistical_evidence",
        "model_family_evidence",
    }
)


class ResultTableExportRequest(BaseModel):
    """Presentation-section selection; numeric values are always server-read."""

    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    sections: list[str] = Field(default_factory=list, max_length=20)


class RunDeletionConfirmationRequest(BaseModel):
    """Second, explicit confirmation for permanent leaf-run deletion."""

    model_config = ConfigDict(hide_input_in_errors=True)

    fingerprint: str = Field(pattern=r"^[0-9a-f]{64}$")
    confirmation_run_id: str = Field(min_length=1, max_length=200)


@router.post("/runs/arma-garch/transform-preflight")
async def arma_garch_transform_preflight(
    project_root: str = Form(...),
    time_column: str = Form(...),
    value_column: str = Form(...),
    time_index_semantics: str = Form("business_or_trading_observations"),
    missing_value_policy: str = Form("block"),
    file: UploadFile = File(...),
    sheet_name: str = Form(""),
    transpose: str = Form("false"),
    labels: str = Form(""),
) -> TransformPreflight:
    """Profile all supported transforms on the same full analysis view as a run."""

    # ARMA/GARCH imports transitively load the optional ``arch`` plotting stack.
    # Keep that pack behind its route so importing the general runs router does
    # not block legacy graph startup on Matplotlib font-cache initialization.
    from ..contracts.model.arma_garch import ArmaGarchAnalysisContract
    from ..engine.packs.arma_garch.errors import ArmaGarchInputError
    from ..engine.packs.arma_garch.input import audit_time_value_input
    from ..services.run_service import preview_upload_labels
    from ..user_missing import apply_user_missing
    from ..engine.packs.arma_garch.transforms import build_transform_profiles

    _resolve_project_runs_dir(project_root)
    config = load_config(Path(project_root) / "config.yml")
    max_upload_bytes = int(config.max_single_file_gb * BYTES_PER_GB)
    filename = Path(file.filename or "upload.csv").name
    try:
        data = await _read_upload_bytes(file, max_upload_bytes)
        with tempfile.TemporaryDirectory(prefix="workbench-ts-preflight-") as tmp:
            source_path = Path(tmp) / filename
            source_path.write_bytes(data)
            frame = _read_frame(
                source_path,
                config,
                sheet_name or None,
                transpose == "true",
                literal_column=value_column,
            )
            declared = preview_upload_labels(source_path, filename, labels)
            frame, applied = apply_user_missing(frame, declared.get("user_missing_values", {}))
        contract = ArmaGarchAnalysisContract.from_dict(
            {
                "dataset_ref": f"preflight:upload:{filename}",
                "time_column": time_column,
                "value_column": value_column,
                "time_index_semantics": time_index_semantics,
                "transform": "level",
                "transform_confirmed": True,
                "missing_value_policy": missing_value_policy,
                "validation": {},
            }
        )
        count = applied["columns"].get(value_column, {}).get("converted", 0)
        audited = audit_time_value_input(frame, contract, declared_count=count)
        blocking = next(
            (item for item in audited.diagnostics if item.severity == "blocking"),
            None,
        )
        if blocking is not None:
            raise ArmaGarchInputError(blocking)
        profiles = build_transform_profiles(audited.analysis_view)
        eligible = [profile for profile in profiles.values() if profile.eligible]
        recommended = max(eligible, key=lambda item: item.recommendation_score)
        return {
            "schema_version": 1,
            "source_row_count": len(frame),
            "analysis_row_count": len(audited.analysis_view),
            "diagnostics": [item.to_dict() for item in audited.diagnostics],
            "transform_profiles": {
                transform_id: profile.to_dict()
                for transform_id, profile in profiles.items()
            },
            "recommendation": {
                "transform_id": recommended.transform_id,
                "score": recommended.recommendation_score,
                "reason": recommended.recommendation_reason,
            },
            "transform_confirmation_required": True,
        }
    except (ArmaGarchInputError, KeyError, TypeError, ValueError) as exc:
        detail = exc.to_dict() if isinstance(exc, ArmaGarchInputError) else str(exc)
        raise HTTPException(status_code=422, detail=detail) from exc
    finally:
        await file.close()


async def _check_run_fields(request, endpoint):
    from ..run_request import validate_submission

    submitted = await request.form()
    allowed = set(inspect.signature(endpoint).parameters) - {"request"}
    unused = set(submitted) - allowed
    if unused:
        raise HTTPException(status_code=422, detail=f"Remove unknown run fields: {', '.join(sorted(unused))}.")
    repeated = sorted(name for name in submitted if len(submitted.getlist(name)) > 1)
    if repeated:
        raise HTTPException(status_code=422, detail=f"Supply each field once: {', '.join(repeated)}.")
    try:
        validate_submission(submitted)
    except RunRequestError as exc:
        raise HTTPException(status_code=422, detail=exc.detail) from exc


async def run_endpoint(**values: Any) -> RunSubmitted:
    """Submit a run. The form fields are ``run_request.RUN_REQUEST_FIELDS``
    (the signature below is built from them; `workbench run` uses the same
    table and the same submission path)."""

    project_root: str = values.pop("project_root")
    file: UploadFile = values.pop("file")
    await _check_run_fields(values.pop("request"), run_endpoint)
    _resolve_project_runs_dir(project_root)  # 404 PROJECT_NOT_FOUND for bogus roots
    root = Path(project_root)
    config = load_config(root / "config.yml")
    max_upload_bytes = int(config.max_single_file_gb * BYTES_PER_GB)
    try:
        form = form_from_request(values)
    except RunRequestError as exc:
        raise HTTPException(status_code=422, detail=exc.detail) from exc

    events = get_event_manager()
    if not events.try_acquire_slot():
        raise HTTPException(
            status_code=429,
            detail="A run is already in progress.",
        )

    run_id_for_cleanup: str | None = None
    try:
        data = await _read_upload_bytes(file, max_upload_bytes)
        started_at = datetime.now(timezone.utc).isoformat()
        try:
            result = _submit_run(
                root, form=form, upload_bytes=data,
                upload_filename=Path(file.filename or "upload.csv").name,
                started_at=started_at, rerun_reason="initial",
            )
        except ModelOptionsError as exc:
            raise HTTPException(status_code=422, detail=exc.public_detail) from exc
        except ValueError as exc:  # bad imputation / iv request — no run created yet
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        run_id_for_cleanup = result["run_id"]
        record_ui_action(
            root, source="POST /runs", steps=["run.submit"], produced_run_id=str(result["run_id"]),
            summary=json.dumps(
                {key: form.get(key) for key in ("model_type", "y", "x") if form.get(key)},
                ensure_ascii=False, sort_keys=True, default=str,
            )[:500],
        )
        return result
    except BaseException:
        if run_id_for_cleanup is None:
            events.release_slot(None)
        raise
    finally:
        await file.close()


def _run_endpoint_signature() -> inspect.Signature:
    keyword = inspect.Parameter.KEYWORD_ONLY
    parameters = [inspect.Parameter("project_root", keyword, default=Form(...), annotation=str)]
    for field in RUN_REQUEST_FIELDS:
        default = Form(..., description=field.help) if field.required else Form(field.default, description=field.help)
        parameters.append(inspect.Parameter(field.name, keyword, default=default, annotation=field.annotation))
    parameters.append(inspect.Parameter("file", keyword, default=File(...), annotation=UploadFile))
    parameters.append(inspect.Parameter("request", keyword, annotation=Request))
    return inspect.Signature(parameters, return_annotation=RunSubmitted)


run_endpoint.__signature__ = _run_endpoint_signature()  # type: ignore[attr-defined]
router.post("/runs")(run_endpoint)


@router.post("/runs/batch")
async def batch_run_endpoint(
    request: Request,
    project_root: str = Form(...),
    mode: str = Form("auto"),
    y_list: str = Form(...),
    x: str = Form(...),
    file: UploadFile = File(...),
    sheet_name: str = Form(""),
    transpose: str = Form("false"),
    # v1.8.7 block 1.  Batch used to forward only mode/y/x, so anything else a
    # caller declared was dropped by FastAPI without a word -- a batch with a
    # declared strata/PSU design came back computed as a simple random sample
    # with no indication.  The design travels with the batch now, and
    # sampling_weight comes with it because a design without its weight is only
    # half a declaration.
    sampling_weight: str = Form(""),
    survey_strata_col: str = Form(""),
    survey_psu_col: str = Form(""),
    survey_fpc_col: str = Form(""),
    survey_replicate_weights: str = Form(""),
    survey_replicate_type: str = Form(""),
    survey_lonely_psu: str = Form(""),
    survey_weight_frame: str = Form(""),
    survey_subpop: str = Form(""),
    survey_df: str = Form(""),           # design (default) | design_minus_p
) -> BatchRunSubmitted:
    _resolve_project_runs_dir(project_root)  # 404 PROJECT_NOT_FOUND for bogus roots
    await _check_run_fields(request, batch_run_endpoint)
    if mode == "import":
        raise HTTPException(status_code=422, detail="Batch mode requires auto or explicit. Import the data separately.")
    if sheet_name or transpose.strip().lower() in {"true", "1", "yes", "on"}:
        raise HTTPException(
            status_code=400,
            detail="Batch runs use raw CSV/Excel orientation. Clear sheet_name and transpose.",
        )
    root = Path(project_root)
    config = load_config(root / "config.yml")
    max_upload_bytes = int(config.max_single_file_gb * BYTES_PER_GB)
    y_columns = [part.strip() for part in y_list.split(",") if part.strip()]
    try:
        x_columns = parse_column_selector(x, "x")
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if not y_columns:
        raise HTTPException(
            status_code=422,
            detail="y_list must include at least one column.",
        )
    if not x_columns:
        raise HTTPException(
            status_code=422,
            detail="x must include at least one column.",
        )

    events = get_event_manager()
    if not events.try_acquire_slot():
        raise HTTPException(
            status_code=429,
            detail="A run is already in progress.",
        )

    try:
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
        uploads_dir = root / "data" / "raw" / "_batch_uploads"
        uploads_dir.mkdir(parents=True, exist_ok=True)
        upload_name = Path(file.filename or "upload.csv").name
        saved_path = uploads_dir / f"{timestamp}_{upload_name}"
        await _write_upload(file, saved_path, max_upload_bytes)
        batch = run_batch_y_workflow(
            root,
            [saved_path],
            mode=mode,
            y_list=y_columns,
            x=x_columns,
            sampling_weight=sampling_weight,
            survey_strata_col=survey_strata_col,
            survey_psu_col=survey_psu_col,
            survey_fpc_col=survey_fpc_col,
            survey_replicate_weights=parse_json_str_array(
                survey_replicate_weights, "survey_replicate_weights"
            ),
            survey_replicate_type=survey_replicate_type,
            survey_lonely_psu=survey_lonely_psu,
            survey_weight_frame=survey_weight_frame,
            survey_subpop=survey_subpop,
            survey_df=survey_df,
        )
        record_ui_action(
            root, source="POST /runs/batch", steps=["run.submit"],
            summary=json.dumps({"y": y_columns, "x": x_columns}, ensure_ascii=False, default=str)[:500],
        )
        return batch
    finally:
        events.release_slot(None)
        await file.close()


@router.get("/runs")
def list_runs_endpoint(project_root: str) -> RunList:
    runs_dir = _resolve_project_runs_dir(project_root)
    summaries: list[dict] = []
    for entry in sorted(runs_dir.iterdir(), reverse=True):
        if entry.is_symlink() or not entry.is_dir() or not (entry / "run_manifest.json").is_file():
            continue
        try:
            manifest = observed_manifest(entry)
        except WorkbenchAPIError:
            continue
        summaries.append(_summarize_manifest(manifest, run_id=entry.name, inputs=read_saved_run_inputs(entry)))
    return {"runs": summaries}


def _result_models(run_root, *, export_id=None):
    try:
        return _model_results(run_root)
    except VersionedResultReadError as exc:
        if export_id is not None:
            message, details = "The versioned model result cannot be read for export.", {"run_id": export_id}
        else:
            message = "The versioned model result cannot be read."
            details = {"artifact_path": exc.artifact_path} if exc.artifact_path is not None else {}
        if exc.code == "PINNED_RUN_JSON_INVALID":
            message = ("Invalid saved JSON. Check for non-finite statistics or duplicate fields. "
                       "Keep the original and start a new analysis after verifying the predictors.")
        raise WorkbenchAPIError(422, exc.code, message, details=details) from exc


def _browser_hypothesis(result: dict[str, Any]) -> dict[str, Any]:
    def exact(value):
        if type(value) is int and abs(value) >= 2**53:
            return str(value)
        if isinstance(value, dict):
            return {key: exact(item) for key, item in value.items()}
        if isinstance(value, list):
            return [exact(item) for item in value]
        return value

    return {key: exact(value) if key in {"constraints", "terms", "constant"} else value
            for key, value in result.items()}


@router.get("/runs/{run_id}")
def get_run_endpoint(run_id: str, project_root: str) -> RunDetail:
    run_root = _resolve_run_root(project_root, run_id)
    manifest = observed_manifest(run_root)
    inputs = read_saved_run_inputs(run_root)
    summary = _summarize_manifest(manifest, run_id=run_id, inputs=inputs)
    errors = {"issues": _read_errors(run_root) or []}
    pending = manifest.get("status") in UNPUBLISHED_RUN_STATUSES
    model_results = [] if pending else _result_models(run_root)
    errors = _normalize_issue_stream(errors, model_results)
    source = None if pending else read_diagnostic_summary(run_root)
    preview = build_diagnostic_summary_preview(run_root, manifest, model_results, source)
    diagnostic_summary = (source and source[0]) or {}
    model_family_evidence = diagnostic_summary.get("model_family_evidence")
    primary_family_result = next(
        (
            result
            for result in model_results
            if result.get("model_type") in {
                "ordinal_logit",
                "multinomial_logit",
                "survival_cox",
                "quantile_regression",
            }
        ),
        None,
    )
    if isinstance(primary_family_result, dict):
        # Keep the packet's original diagnostic shape while adding the full
        # model result fields (OR/RRR/probabilities/effects or quantile fits)
        # to the same user-facing RunDetail projection.  No numeric value is
        # recomputed or reduced at this boundary.
        merged_family_evidence = dict(primary_family_result)
        if isinstance(model_family_evidence, dict):
            merged_family_evidence.update(model_family_evidence)
            merged_family_evidence["diagnostics"] = model_family_evidence
        model_family_evidence = merged_family_evidence
    coefficient_view = None if pending else read_model_coefficient_view(run_root, model_results)
    if coefficient_view is not None:
        model_family_evidence = coefficient_view
    prediction_evidence = None
    if not pending and (run_root / "prediction_results").is_dir():
        try:
            prediction_evidence = read_prediction_evidence_from_run_root(
                run_root, consumer="table"
            )
        except (PayloadContractError, OSError, ValueError):
            prediction_evidence = {"status": "unavailable"}
    post, total = ([], 0) if pending else post_estimation_page(run_root.parent.parent, run_id)
    return {
        **summary,
        "lineage": manifest.get("lineage", []),
        "artifact_counts": _artifact_counts(run_root),
        "errors": errors,
        "model_results": [presented_result(model, inputs) for model in model_results],
        "diagnostic_summary_preview": preview,
        "table_1": diagnostic_summary.get("table_1", []),
        "statistical_evidence": diagnostic_summary.get("statistical_evidence"),
        "labels": diagnostic_summary.get("labels", {"variable_labels": {}, "value_labels": {}}),
        "term_labels": _term_labels(
            [*model_results, model_family_evidence],
            diagnostic_summary.get("labels", {"variable_labels": {}, "value_labels": {}}),
        ),
        "model_family_evidence": model_family_evidence,
        # v1.8.10: the declared, bounded projection the Agent reads, so the
        # report writer's citable facts and the Agent quote the same numbers.
        "family_evidence": None if pending else bounded_model_family_evidence(run_root, model_results),
        "prediction_evidence": prediction_evidence,
        # Serve-time projection of already-durable evidence: a declared
        # post-estimation step answers a question, and this is what lets the
        # run surface show that answer instead of leaving it in an artifact.
        "post_estimation_results": [
            {**item, "result": _browser_hypothesis(item["result"]), "title": operation_title(item["operation_id"]),
             "calculation": public_calculation(result_calculation(item["result"]))}
            for item in post
        ],
        "post_estimation_results_total": total,
    }


@router.get("/runs/{run_id}/deletion-preview")
def get_run_deletion_preview(run_id: str, project_root: str) -> RunDeletionPreviewResponse:
    """Return an immutable summary of exactly what a confirmed deletion removes."""

    service = RunDeletionService(project_root)
    return {"preview": service.preview(run_id).to_dict()}


@router.post("/runs/{run_id}/deletion-confirmation")
def confirm_run_deletion(
    run_id: str,
    project_root: str,
    request: RunDeletionConfirmationRequest,
) -> RunDeletionResponse:
    """Permanently remove a previously previewed terminal leaf run."""

    service = RunDeletionService(project_root)
    # Resolved before the run's files are gone, so the deletion stays
    # attributable to its data in the report's disclosure.
    deleted_run_upload = upload_sha(project_root, run_id)
    try:
        receipt = service.delete(
            run_id,
            expected_fingerprint=request.fingerprint,
            confirmation_run_id=request.confirmation_run_id,
        )
    except RunDeletionConfirmationError as exc:
        raise WorkbenchAPIError(
            status_code=409,
            code="RUN_DELETION_CONFIRMATION_REQUIRED",
            message=str(exc),
            details={"run_id": run_id},
        ) from exc
    record_ui_action(
        project_root, source="POST /runs/{run_id}/deletion-confirmation", steps=["run.delete"], run_id=run_id,
        source_upload_sha256=deleted_run_upload,
    )
    return {"deletion": receipt.to_dict()}


@router.post("/runs/{run_id}/cancel")
def cancel_run_endpoint(run_id: str, project_root: str) -> RunSubmitted:
    run_root = _resolve_run_root(project_root, run_id)
    manifest = read_run_manifest(run_root)
    if manifest.get("status") == "running":
        if get_event_manager().request_cancel(run_key(run_id, run_root)):
            return {"run_id": run_id, "status": "cancelling"}
        manifest = observed_manifest(run_root)
        if manifest.get("status") == "running":
            raise WorkbenchAPIError(409, "RUN_OWNED_ELSEWHERE", "Cancel the run in its original process.")
    return {"run_id": run_id, "status": manifest.get("status")}


@router.post("/runs/{run_id}/report/export")
def export_report_endpoint(
    run_id: str,
    project_root: str,
    format: str,
    request: ReportExportRequest,
) -> Response:
    run_root = _resolve_run_root(project_root, run_id)
    markdown = request.markdown
    figures = [figure.model_dump() for figure in request.figures]
    if request.report_id is not None:
        stored = next(
            (record for record in list_ai_reports(run_root) if record.get("id") == request.report_id),
            None,
        )
        if stored is None:
            raise WorkbenchAPIError(
                status_code=404,
                code="AI_REPORT_NOT_FOUND",
                message="The selected report revision is not stored for this run.",
                details={"report_id": request.report_id, "run_id": run_id},
            )
        stored_facts = stored.get("facts") or []
        stored_figures = stored.get("figures") or []
        included_facts, included_figures = _included_report_snapshot(
            facts=stored_facts,
            figures=stored_figures,
            excluded_fact_ids=stored.get("excluded_fact_ids") or [],
            excluded_figure_ids=stored.get("excluded_figure_ids") or [],
        )
        requested_figure_identity = [
            {"artifact_id": figure.get("artifact_id"), "chart_type": figure.get("chart_type")}
            for figure in figures
        ]
        stored_figure_identity = [
            {"artifact_id": figure.get("artifact_id"), "chart_type": figure.get("chart_type")}
            for figure in stored_figures
            if isinstance(figure, dict)
        ]
        # The request carries only the stable export identity. Paths and
        # figure-source previews are server-owned provenance fields and may be
        # omitted by the lightweight export request model; the actual bytes
        # below are always read from the persisted report snapshot.
        if request.markdown != stored.get("text") or requested_figure_identity != stored_figure_identity:
            raise WorkbenchAPIError(
                status_code=409,
                code="AI_REPORT_SOURCE_MISMATCH",
                message="Export must use the persisted report revision and evidence snapshot.",
                details={"report_id": request.report_id},
            )
        try:
            contract = validate_report_packet(
                {
                    "fact_table": included_facts,
                    "figures": included_figures,
                    "report_standard": stored.get("report_standard"),
                    "required_capabilities": stored.get("required_capabilities") or [],
                    "capability_manifest": stored.get("capability_manifest") or [],
                    "excluded_fact_ids": stored.get("excluded_fact_ids") or [],
                }
            )
            quality = validate_report_response_quality(str(stored.get("text", "")), contract)
        except ReportContractError as exc:
            raise WorkbenchAPIError(
                status_code=422,
                code="REPORT_EXPORT_NOT_ALLOWED",
                message="The stored report revision has an invalid evidence contract.",
                details={"report_id": request.report_id, "violations": list(exc.violations)},
            ) from exc
        if not quality.is_exportable:
            details = quality.to_dict()
            details.pop("normalized_text", None)
            raise WorkbenchAPIError(
                status_code=422,
                code="REPORT_EXPORT_NOT_ALLOWED",
                message="The report revision is not exportable until its quality issues are fixed.",
                details={"report_id": request.report_id, "quality": details},
            )
        markdown = str(stored["text"])
        figures = list(included_figures)
    settings = analysis_disclosure.read_settings(project_root)
    if settings["include_in_exports"]:
        # Deterministic, written by Workbench from the ledger -- not by the
        # language model and not subject to the writer's evidence contract.
        disclosed = analysis_disclosure.disclosure(project_root, run_id)
        markdown = markdown.rstrip() + "\n\n" + analysis_disclosure.markdown(disclosed, detail=settings["detail"])
    try:
        payload, media_type, filename = export_report(
            run_root,
            markdown=markdown,
            figures=figures,
            format=format,
        )
    except ReportExportError as exc:
        raise WorkbenchAPIError(
            status_code=422,
            code="REPORT_EXPORT_INVALID",
            message=str(exc),
            details={"format": format},
        ) from exc
    return Response(
        content=payload,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/runs/{run_id}/report/result-table-export")
def export_result_table_endpoint(
    run_id: str,
    project_root: str,
    request: ResultTableExportRequest,
) -> Annotated[FileResponse, MediaType("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")]:
    """Export selected result tables from the immutable Run evidence.

    The request contains only presentation sections.  It deliberately has no
    rows or numeric fields: every value is re-read from the persisted
    diagnostic summary and typed model-result packets on the server.
    """

    run_root = _resolve_run_root(project_root, run_id)
    authorize_export(project_root, "result_table.export")
    sections = request.sections or ["regression_table", "table_1", "statistical_evidence", "model_family_evidence"]
    unknown = sorted(set(sections) - _RESULT_TABLE_SECTIONS)
    if unknown:
        raise WorkbenchAPIError(
            status_code=422,
            code="RESULT_TABLE_EXPORT_INVALID",
            message="Unknown result-table export section.",
            details={"sections": unknown},
        )
    if len(set(sections)) != len(sections):
        raise WorkbenchAPIError(
            status_code=422,
            code="RESULT_TABLE_EXPORT_INVALID",
            message="Result-table export sections must be unique.",
            details={"sections": sections},
        )

    if read_run_manifest(run_root).get("status") in UNPUBLISHED_RUN_STATUSES:
        raise WorkbenchAPIError(409, "RESULT_TABLE_EXPORT_UNAVAILABLE", "Wait for the run to finish.",
                                details={"run_id": run_id})
    summary, _ = read_diagnostic_summary(run_root)
    if summary is None:
        raise WorkbenchAPIError(422, "RESULT_TABLE_EXPORT_UNAVAILABLE",
                                "The run has no readable diagnostic summary for export.", details={"run_id": run_id})
    model_results = _result_models(run_root, export_id=run_id)
    labels = summary.get("labels", {})
    variable_labels = labels.get("variable_labels", {}) if isinstance(labels, dict) else {}
    model_pairs = [
        (str(result.get("model_id")), result)
        for result in model_results
        if isinstance(result, dict) and isinstance(result.get("model_id"), str)
    ]
    tables: dict[str, list[dict[str, Any]]] = {}
    fitted = bool({"regression_table", "coefficients"}.intersection(sections))
    if fitted:
        value_labels = labels.get("value_labels", {}) if isinstance(labels, dict) else {}
        try:
            regression_table = build_regression_table(
                model_pairs,
                variable_labels=variable_labels if isinstance(variable_labels, dict) else {},
                value_labels=value_labels if isinstance(value_labels, dict) else {},
            )
        except ValueError as exc:
            raise WorkbenchAPIError(422, "RESULT_TABLE_EXPORT_INVALID", str(exc)) from exc
        if "regression_table" in sections:
            tables["regression_table"] = _scalarize_result_rows(regression_table_export_rows(regression_table))
        if "coefficients" in sections:
            tables["coefficients"] = _scalarize_result_rows(coefficient_export_rows(regression_table))
    if "table_1" in sections:
        tables["table_1"] = _scalarize_result_rows(_list_value(summary.get("table_1")))
    if "statistical_evidence" in sections:
        evidence = summary.get("statistical_evidence")
        evidence_rows = evidence.get("results") if isinstance(evidence, dict) else []
        tables["statistical_evidence"] = _scalarize_result_rows(_list_value(evidence_rows))
    if "model_family_evidence" in sections:
        family_evidence = summary.get("model_family_evidence")
        tables["model_family_evidence"] = _scalarize_result_rows(
            [{"evidence": family_evidence}] if isinstance(family_evidence, dict) else []
        )

    if not any(tables.values()):
        raise WorkbenchAPIError(
            status_code=422,
            code="RESULT_TABLE_EXPORT_UNAVAILABLE",
            message="The selected result-table sections contain no persisted evidence.",
            details={"sections": sections},
        )

    slug = "-".join(sections)
    from ..canonical import sha256_canonical

    try:
        revision = sha256_canonical(tables)[:24] if fitted else "v2"
    except ValueError as exc:
        raise WorkbenchAPIError(422, "RESULT_TABLE_EXPORT_INVALID", "The result table contains invalid values.") from exc
    filename = f"result-table-{slug}-{revision}.xlsx"
    artifact_id = f"report_result_table_{'_'.join(sections)}_xlsx_{revision}"
    output_path = run_root / "exports" / filename
    if (output_path.parent.is_symlink() or output_path.is_symlink()
            or output_path.exists() and not _verified_export(run_root, output_path, artifact_id)):
        raise WorkbenchAPIError(422, "RESULT_TABLE_EXPORT_INVALID", "The stored workbook differs from its receipt.")
    if not output_path.is_file():
        try:
            export_xlsx(
                tables,
                run_root,
                filename=filename,
                artifact_id=artifact_id,
                inputs=["diagnostic_summary", *[f"model_results:{model_id}" for model_id, _ in model_pairs]],
            )
        except (OSError, ValueError) as exc:
            raise WorkbenchAPIError(
                status_code=422,
                code="RESULT_TABLE_EXPORT_FAILED",
                message="The result table could not be exported.",
                details={"run_id": run_id},
            ) from exc
    return FileResponse(
        output_path,
        filename=filename,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


def _list_value(value: Any) -> list[dict[str, Any]]:
    return [row for row in value if isinstance(row, dict)] if isinstance(value, list) else []


def _term_labels(model_results: list[Any], labels: object) -> dict[str, str]:
    """Display text for every coefficient term, from the run's declared labels.

    Served beside the raw results so every surface shows the same text for a
    term; the term itself stays the identifier.
    """

    from ..term_labels import TermLabeler

    labels = labels if isinstance(labels, dict) else {}
    labeler = TermLabeler(
        variable_labels=labels.get("variable_labels") if isinstance(labels.get("variable_labels"), dict) else {},
        value_labels=labels.get("value_labels") if isinstance(labels.get("value_labels"), dict) else {},
    )
    out: dict[str, str] = {}
    for result in model_results:
        coefficients = result.get("coefficients") if isinstance(result, dict) else None
        terms = (
            coefficients.keys()
            if isinstance(coefficients, dict)
            else [item.get("term") for item in coefficients or [] if isinstance(item, dict)]
        )
        for term in terms:
            if isinstance(term, str) and term not in out:
                label = labeler.label(term)
                if label != term:
                    out[term] = label
    return out


def _scalarize_result_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            key: json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            if isinstance(value, (dict, list, tuple))
            else value
            for key, value in row.items()
        }
        for row in rows
    ]


def _verified_export(run_root: Path, output_path: Path, artifact_id: str) -> bool:
    from ..artifacts import registered_artifacts_at, sha256_file

    try:
        entries = registered_artifacts_at(run_root, output_path.relative_to(run_root).as_posix())
        return (len(entries) == 1 and entries[0].get("artifact_id") == artifact_id
                and entries[0].get("artifact_type") == "table_export"
                and output_path.is_file() and entries[0].get("sha256") == sha256_file(output_path))
    except (OSError, ValueError, TypeError):
        return False


def _figure_ids_for_report_fact(fact: dict[str, Any]) -> set[str]:
    owners: set[str] = set()
    artifact_ids = fact.get("artifact_ids")
    if isinstance(artifact_ids, list):
        owners.update(item for item in artifact_ids if isinstance(item, str))
    for key in ("field", "node_key"):
        value = fact.get(key)
        if not isinstance(value, str) or not value.startswith("figure:"):
            continue
        source = value.removeprefix("figure:")
        if source:
            owners.add(source.split(":", 1)[0])
    return owners


def _included_report_snapshot(
    *,
    facts: list[dict[str, Any]],
    figures: list[dict[str, Any]],
    excluded_fact_ids: list[str] | tuple[str, ...],
    excluded_figure_ids: list[str] | tuple[str, ...],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Apply the writer's curation boundary to a full persisted snapshot."""

    excluded_figures = set(excluded_figure_ids)
    excluded_facts = set(excluded_fact_ids)
    figures = [
        figure
        for figure in figures
        if figure.get("artifact_id") not in excluded_figures
    ]
    facts = [
        fact
        for fact in facts
        if fact.get("id") not in excluded_facts
        and not (_figure_ids_for_report_fact(fact) & excluded_figures)
    ]
    return facts, figures


class DatasetExportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    node_id: str = Field(min_length=1, max_length=300)
    format: Literal["sav", "zsav", "dta", "csv", "xlsx"]
    columns: list[str] | None = Field(default=None, max_length=5000)
    filters: list[dict[str, Any]] = Field(default_factory=list, max_length=20)
    dta_version: Literal[13, 14, 15] = 14
    value_labels: Literal["labels", "strings", "none"] = "labels"
    missing_codes: Literal["as_missing", "keep_codes"] = "as_missing"
    filename: str | None = Field(default=None, max_length=120)

    def options(self) -> dict[str, Any]:
        return self.model_dump(exclude={"node_id"})


@router.post("/runs/{run_id}/datasets/export/preview")
def preview_dataset_export_endpoint(
    run_id: str, project_root: str, request: DatasetExportRequest
) -> DatasetExportPreview:
    """What the export will contain -- counts, renames, losses, a few rows."""

    from ..data_operations import DataColumnCastValidationError
    from ..services.data_export import preview_export
    from ..tabular_io import StatisticalFileError

    try:
        return preview_export(project_root, run_id, request.node_id, request.options())
    except (DataColumnCastValidationError, StatisticalFileError, ValueError) as exc:
        raise WorkbenchAPIError(
            status_code=422,
            code="DATASET_EXPORT_UNAVAILABLE",
            message=str(exc),
            details={"run_id": run_id, "node_id": request.node_id},
        ) from exc


@router.post("/runs/{run_id}/datasets/export")
def export_dataset_endpoint(
    run_id: str, project_root: str, request: DatasetExportRequest
) -> DatasetExportResult:
    """Write one dataset node as SPSS/Stata with its declared labels.

    Returns the artifact to download and a report of every rename and every
    label the format could not hold, so nothing is lost without a word.
    """

    from ..data_operations import DataColumnCastValidationError
    from ..services.data_export import export_dataset
    from ..tabular_io import StatisticalFileError

    try:
        exported = export_dataset(project_root, run_id, request.node_id, request.options())
    except EgressPolicyError:
        raise
    except (DataColumnCastValidationError, StatisticalFileError, ValueError) as exc:
        raise WorkbenchAPIError(
            status_code=422,
            code="DATASET_EXPORT_UNAVAILABLE",
            message=str(exc),
            details={"run_id": run_id, "node_id": request.node_id},
        ) from exc
    record_ui_action(
        project_root, source="POST /runs/{run_id}/datasets/export", steps=["export.dataset"],
        run_id=run_id, node_id=request.node_id,
        summary=json.dumps(request.options(), ensure_ascii=False, sort_keys=True, default=str)[:500],
    )
    return exported


@router.post("/runs/{run_id}/ai-reports")
def save_ai_report_endpoint(
    run_id: str,
    project_root: str,
    request: AiReportRecordRequest,
) -> AiReportSaved:
    run_root = _resolve_run_root(project_root, run_id)
    if request.scope.get("run_id") != run_id:
        raise WorkbenchAPIError(
            status_code=422,
            code="AI_REPORT_SCOPE_MISMATCH",
            message="AI report scope must match the target run.",
            details={"scope_run_id": request.scope.get("run_id"), "run_id": run_id},
        )
    try:
        validation_facts, validation_figures = _included_report_snapshot(
            facts=request.facts,
            figures=request.figures,
            excluded_fact_ids=request.excluded_fact_ids,
            excluded_figure_ids=request.excluded_figure_ids,
        )
        contract = validate_report_packet(
            {
                "fact_table": validation_facts,
                "figures": validation_figures,
                "report_standard": request.report_standard,
                "required_capabilities": request.required_capabilities,
                "capability_manifest": request.capability_manifest,
                "excluded_fact_ids": [],
            }
        )
        quality = validate_report_response_quality(request.text, contract)
        if not quality.is_exportable:
            quality_details = quality.to_dict()
            quality_details.pop("normalized_text", None)
            raise WorkbenchAPIError(
                status_code=422,
                code="AI_REPORT_QUALITY_INVALID",
                message="The report revision does not satisfy its evidence and quality contract.",
                details={"quality": quality_details},
            )
        return save_ai_report(
            run_root,
            request.model_dump(),
            validation_status=quality.status,
        )
    except ReportContractError as exc:
        raise WorkbenchAPIError(
            status_code=422,
            code="AI_REPORT_INVALID",
            message=str(exc),
            details={"run_id": run_id, "violations": list(exc.violations)},
        ) from exc
    except ValueError as exc:
        raise WorkbenchAPIError(
            status_code=422,
            code="AI_REPORT_INVALID",
            message=str(exc),
            details={"run_id": run_id},
        ) from exc


@router.get("/runs/{run_id}/ai-reports")
def list_ai_reports_endpoint(run_id: str, project_root: str) -> AiReportList:
    return {"reports": list_ai_reports(_resolve_run_root(project_root, run_id))}


@router.post("/runs/{run_id}/figures")
def draw_figures_endpoint(run_id: str, project_root: str) -> FiguresDrawn:
    """Draw the run's figures if it deferred them; a no-op once drawn. GET routes stay read-only."""
    run_root = _resolve_run_root(project_root, run_id)
    ensure_figures(run_root)
    return {"figures": sum(1 for record in _read_artifact_records(run_root) if record.get("artifact_type") == "figure")}


@router.get("/runs/{run_id}/artifacts")
def list_artifacts_endpoint(run_id: str, project_root: str) -> ArtifactGroups:
    run_root = _resolve_run_root(project_root, run_id)
    records = _read_artifact_records(run_root)
    return {"groups": _group_artifacts(records)}


@router.get("/runs/{run_id}/artifacts/{artifact_id}")
def download_artifact_endpoint(
    run_id: str, artifact_id: str, project_root: str, view: Literal["download", "local"] = "download",
) -> Response:
    run_root = _resolve_run_root(project_root, run_id)
    records = _read_artifact_records(run_root)
    matches = [record for record in records if record.get("artifact_id") == artifact_id]
    if not matches:
        raise WorkbenchAPIError(
            status_code=404,
            code=ERROR_ARTIFACT_NOT_FOUND,
            message=f"Artifact not found: {artifact_id}",
            details={"artifact_id": artifact_id, "run_id": run_id},
        )
    matched = matches[0]
    path = _resolve_artifact_path(run_root, matched)
    native_operation = native_result_operation(artifact_id)
    if native_operation is None or view == "download":
        authorize_export(project_root, "artifact.export")
    if native_operation is not None:
        from ..services.server_run_artifacts import indexed_records

        unique = indexed_records(records).get(artifact_id)
        payload = read_native_result_bytes(run_root, unique, path, native_operation) if unique else None
        if payload is None:
            raise WorkbenchAPIError(
                status_code=409, code="ARTIFACT_SHA256_MISMATCH",
                message="The saved native result no longer matches its registered fingerprint.",
            )
        headers = {"Content-Disposition": f"attachment; filename*=UTF-8''{quote(path.name, safe='')}"} if view == "download" else {}
        return Response(payload, media_type="application/json", headers=headers)
    if view == "local" and matched.get("artifact_type") == "report" and path.suffix.lower() == ".html":
        from ..services.server_run_artifacts import read_report_preview

        content = read_report_preview(run_root, matched) if len(matches) == 1 else None
        if content is None:
            raise WorkbenchAPIError(
                status_code=409, code="REPORT_PREVIEW_UNAVAILABLE",
                message="The report could not be verified for preview. Check the saved report and its registration.",
            )
        return Response(content, media_type="text/html", headers={
            "Content-Security-Policy": "sandbox; default-src 'none'; img-src data:; style-src 'unsafe-inline'; "
                                       "font-src data:; form-action 'none'; base-uri 'none'",
            "Content-Disposition": "attachment",
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        })
    return FileResponse(
        path,
        filename=path.name,
        media_type=None,
    )


@router.get("/runs/{run_id}/report")
def get_report_endpoint(run_id: str, project_root: str) -> Annotated[FileResponse, MediaType("text/html")]:
    run_root = _resolve_run_root(project_root, run_id)
    report_path = run_root / "reports" / "report.html"
    if not report_path.is_file():
        existing_artifacts = _list_existing_artifacts(run_root)
        errors = _read_errors(run_root)
        failed_stage = _detect_failed_stage(run_root, existing_artifacts)
        raise WorkbenchAPIError(
            status_code=404,
            code=ERROR_REPORT_NOT_FOUND,
            message="report.html not found for this run",
            details={
                "run_id": run_id,
                "failed_stage": failed_stage,
                "existing_artifacts": existing_artifacts,
                "errors": errors,
            },
        )
    authorize_export(project_root, "report.export")
    return FileResponse(report_path, media_type="text/html")


def _sse_frame(event: dict) -> str:
    return f"event: {event_name(event)}\ndata: {json.dumps(event, ensure_ascii=False)}\n\n"


@router.get("/runs/{run_id}/events")
async def run_events_endpoint(run_id: str, project_root: str) -> Annotated[StreamingResponse, MediaType("text/event-stream")]:
    run_root = _resolve_run_root(project_root, run_id)
    read_run_manifest(run_root)
    events = get_event_manager()
    key = events.register_run(run_id, run_root / "workflow_log.jsonl")

    async def _generator():
        subscriber, history = events.subscribe(key)
        try:
            loop = asyncio.get_running_loop()
            last = loop.time()
            for event in follow_run(events, key, subscriber, history):
                if event is not None:
                    yield _sse_frame(event)
                    last = loop.time()
                elif loop.time() - last >= 30:
                    yield ":\n\n"
                    last = loop.time()
                await asyncio.sleep(0 if event is not None else .1)
        finally:
            events.unsubscribe(key, subscriber)

    return StreamingResponse(
        _generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )

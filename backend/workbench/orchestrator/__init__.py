"""Workflow orchestration package.

V1.5.4.5: orchestrator.py（1354 行）拆成包，行为冻结。本 __init__ 是薄驱动核心
（run_workflow / _run_workflow / run_batch_y_workflow / parse_imputation_request /
PIPELINE 装配 + run_* 再导出）+ 对外命名空间再导出枢纽。

维护者须知：
- helper 按消费者分簇在子模块：_manifest（清单/血缘）、_model_types（模型类型映射）、
  _errors（WorkflowValidationError）、_column_checks（列检查）、
  _reliability_checks（可靠性/相关性）、_report_build（报告构建）。
  新 helper 按用途放对应子模块；找不到归属再考虑新建子模块。
- 子模块**不得**反向 import 本包（`from . import ...`）—— 初始化期循环。
  子模块要用同级 helper，写 `from ._sibling import name`。
- 凡 stage / api / 测试以 `workbench.orchestrator.X` 形式引用的名字，必须在本文件 re-export；
  tests/test_orchestrator_namespace.py 钉死这份集合，漏导出即变红。
- run_* 再导出是测试 monkeypatch 的命名空间面，永远留在本文件。
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import pandas as pd

from ..artifacts import read_json, register_artifact, write_json
from ..cleaning import clean_frame, normalize_column_name
from ..config import load_config
from ..diagnostic_summary import build_diagnostic_summary
from ..domain import GuardrailIssue, Severity
from ..engine.context import DataHandle, ModelingContext, RunEnv
from ..engine.stages.cleaning import CleaningStage
from ..engine.stages.profile import ProfileStage
from ..engine.stages.routing import RoutingStage
from ..engine.stages.source import SourceStage
from ..engine.stages.validation import ValidationStage
from ..engine.stages.ytype import YTypeStage
from ..engine.stages.pre_estimation_checks import PreEstimationChecksStage
from ..engine.stages.roles import RoleInferenceStage
from ..engine.stages.exposure import ExposureDetectionStage
from ..engine.stages.statistical_tests import StatisticalTestsStage
from ..engine.stages.imputation import ImputationStage
from ..engine.stages.estimation import EstimationStage
from ..engine.stages.recording import RecordingStage
from ..engine.stages.diagnostics import DiagnosticsStage
from ..engine.stages.reliability import ReliabilityStage
from ..engine.stages.report import ReportStage
from ..graph_recorder import GraphRecorder
from ..graph_model import Stage
from ..graph_store import GraphStore
from .. import graph_decision_factory as dpf
from ..econometrics.optional_deps import OptionalDependencyNotInstalled
from ..econometrics.diagnostics import compute_diagnostics
from ..econometrics.runner import (
    run_cs_did,
    run_dcdh,
    run_did,
    run_event_study,
    run_glm,
    run_iv_2sls,
    run_logit,
    run_negative_binomial,
    run_ols,
    run_panel_ols,
    run_poisson,
    run_probit,
    run_sa_did,
    run_time_series_diagnostics,
)
from ..exports import export_pdf, export_xlsx
from ..ingestion import ingest_files
from ..imputation import run_mice_imputation
from ..metadata import infer_schema
from ..narrative import build_claims
from ..profiling import profile_frame
from ..prediction import run_prediction_model
from ..projects import create_run
from ..reporting import render_html_report
from ..router import classify_dataset, detect_y_kind
from ..statistical_tests import (
    run_statistical_tests,
    summarize_statistical_tests,
    write_statistical_test_artifacts,
)
from ..validation import has_blockers, validate_profile
from ..variable_roles import infer_variable_roles
from ._column_checks import (
    _CATEGORICAL_NAME_PATTERNS,
    _SUSPICIOUS_NAME_PATTERNS,
    _check_categorical_candidates,
    _check_dropped_variables,
    _check_suspicious_dtypes,
    _coerce_x_columns_to_numeric,
    _detect_categorical_x_vars,
    _detect_suspicious_vars,
    _model_column_issue,
    _normalized_existing,
)
from ._errors import WorkflowValidationError
from ._manifest import (
    _build_model_routing_summary,
    _lineage,
    _primary_model_summary,
    _safe_flush_recorder,
    _write_manifest,
)
from ._model_types import (
    _MODEL_METADATA,
    _MODEL_TYPE_MAP,
    _PREDICTION_MODEL_TYPES,
    _ROOT_CAUSE_MAX_LENGTH,
    _SUPPORTED_GLM_FAMILIES,
    _engine_for_type,
    _map_model_type,
    _model_failure_details,
    _model_id_for_type,
    _validate_requested_model_type,
)
from ._reliability_checks import (
    _BINARY_CORRELATION_INFO,
    _BINARY_CORRELATION_WARN,
    _EXPOSURE_NAME_PATTERNS,
    _TREATMENT_PROXY_CORRELATION_WARN,
    _check_binary_correlations,
    _check_model_validity,
    _check_overdispersion_issue,
    _check_rare_event,
    _check_treatment_proxy_correlations,
    _detect_binary_vars,
    _detect_exposure_candidates,
    _diagnostic_family,
    _select_valid_exposure_col,
)


def create_figures(*args: Any, **kwargs: Any) -> dict[str, str]:
    """Load plotting only when a run reaches diagnostics.

    Read-only routes such as the project graph must not initialize Matplotlib
    during application import. Keeping this wrapper in the orchestrator
    namespace preserves the existing diagnostics-stage and test seam.
    """
    from ..visualization import create_figures as _create_figures

    return _create_figures(*args, **kwargs)


# ============================================================
# AUTO-DETECTION (computed from data, dataset-agnostic):
#   - Binary variable correlation: checks all binary X pairs
#   - Exposure candidates: matches column name patterns
#   - Suspicious dtype: datetime columns in X
#   - Binary/suspicious variable detection: based on data values
#
# HARDCODED THRESHOLDS (configurable defaults):
#   _BINARY_CORRELATION_WARN = 0.7
#   _BINARY_CORRELATION_INFO = 0.5
#   _EXPOSURE_NAME_PATTERNS = (...)
#   _SUSPICIOUS_NAME_PATTERNS = (...)
# ============================================================


# Map auto-detected y_type back to the model type actually attempted,
# so that failure evidence names the correct model (e.g. "logit",
# not "binary").
_Y_TYPE_TO_ATTEMPTED_MODEL: dict[str, str] = {
    "binary": "logit",
    "count": "poisson",
    "continuous": "ols",
}


def _family_takes_covariance(model_type: str) -> bool:
    """Whether the requested covariance option applies to this family.

    Unknown here (auto routing picks the family later) counts as applying, so
    the request is recorded; the executed estimator is in the kernel.
    """
    from ..contracts.model.execution_profile import family_takes_covariance

    return family_takes_covariance(model_type)


def run_workflow(
    project_root: Path,
    input_files: list[Path],
    *,
    mode: str,
    y: str,
    x: list[str],
    model_type: str = "auto",
    imputation: dict | None = None,
    by_group: dict | None = None,
    statistical_tests: dict | None = None,
    entity_col: str = "",
    time_col: str = "",
    covariance: str = "",
    prediction_model_type: str = "",
    prediction_cv_folds: int = 0,
    prediction_sampling_method: str = "",
    prediction_data_structure: str | None = None,
    prediction_entity_column: str = "",
    prediction_group_column: str = "",
    prediction_time_column: str = "",
    prediction_final_holdout_fraction: float | None = None,
    prediction_shuffle: bool | None = None,
    iv_endog: list[str] | None = None,
    iv_instruments: list[str] | None = None,
    did_mode: str = "",
    did_cohort_col: str = "",
    did_treat_col: str = "",
    did_post_col: str = "",
    did_status_col: str = "",
    did_treatment_path: str = "",
    cs_control_group: str = "",
    cs_est_method: str = "",
    cs_base_period: str = "",
    cs_anticipation: int = 0,
    cs_cluster_var: str = "",
    honest_did: bool = False,
    model_options: dict[str, object] | None = None,
    frequency_weight: str = "",
    analysis_weight: str = "",
    sampling_weight: str = "",
    survey_strata_col: str = "",
    survey_psu_col: str = "",
    survey_fpc_col: str = "",
    survey_replicate_weights: list[str] | None = None,
    survey_replicate_type: str = "",
    survey_lonely_psu: str = "",
    survey_weight_frame: str = "",
    survey_subpop: str = "",
    survey_df: str = "",
    estimation_engine: str = "",
    labels: dict[str, object] | None = None,
    on_step: Callable[[str, str, str], None] | None = None,
    stop_reason: Callable[[], str | None] | None = None,
) -> dict[str, str]:
    from ..lineage.hashing import dag_hash
    from ..lineage.run_inputs import write_run_inputs
    from ..lineage.upload_store import store_upload_bytes, store_upload_file
    from ..model_options import ModelOptionsError, bind_new_model_options
    from ..services.run_service import _normalize_labels

    from ..estimation_engine import stored_choice

    project_root = Path(project_root)
    estimation_engine = stored_choice(estimation_engine)
    if model_type == "linear_mixed_effects":
        from ..services.execution_profile import (
            ExecutionProfileError,
            current_execution_profile,
        )

        try:
            current_execution_profile().require_lmm_admission()
        except ExecutionProfileError as error:
            raise ModelOptionsError(
                error.code,
                "Linear mixed-effects execution is unavailable until explicit "
                "local containment is admitted.",
            ) from None
    bound_model_options = bind_new_model_options(
        model_type, {} if model_options is None else model_options
    )
    normalized_model_options = bound_model_options.payload
    normalized_labels = _normalize_labels(labels)
    from ..contracts.model.execution_profile import require_cluster_binding, resolve_request_covariance

    require_cluster_binding(model_type, covariance)
    effective_covariance = resolve_request_covariance(
        model_type, covariance, normalized_model_options
    )
    model_options_binding = (
        bound_model_options.binding.to_dict()
        if bound_model_options.binding is not None
        else None
    )
    config = load_config(project_root / "config.yml")
    run = create_run(project_root, mode=mode)
    # Gate 1: bind family at birth in migrated projects. This path always
    # creates a root run (rerun_of is None below), so it adopts a new family.
    # Imported locally: `test_orchestrator_namespace` pins this module's public
    # names, and a module-level import would add one.
    from ..lineage.run_family import ensure_run_family_binding

    ensure_run_family_binding(project_root, run.root, rerun_of=None, created_by="orchestrator")
    started_at = datetime.now(timezone.utc).isoformat()
    direct_form = {
        "mode": mode,
        "model_type": model_type,
        "covariance": effective_covariance,
        "entity_col": entity_col,
        "time_col": time_col,
        "iv_endog": json.dumps(list(iv_endog or [])),
        "iv_instruments": json.dumps(list(iv_instruments or [])),
        "y": y,
        "x": ",".join(x),
        "imputation": json.dumps(imputation) if imputation is not None else "",
        **({"by_group": json.dumps(by_group)} if by_group is not None else {}),
        "prediction_model_type": prediction_model_type,
        "prediction_cv_folds": str(prediction_cv_folds),
        "prediction_sampling_method": prediction_sampling_method,
        "prediction_data_structure": prediction_data_structure,
        "prediction_entity_column": prediction_entity_column,
        "prediction_group_column": prediction_group_column,
        "prediction_time_column": prediction_time_column,
        "prediction_final_holdout_fraction": prediction_final_holdout_fraction,
        "prediction_shuffle": prediction_shuffle,
        "frequency_weight": frequency_weight,
        "analysis_weight": analysis_weight,
        "sampling_weight": sampling_weight,
        "survey_strata_col": survey_strata_col,
        "survey_psu_col": survey_psu_col,
        "survey_fpc_col": survey_fpc_col,
        "survey_replicate_weights": json.dumps(list(survey_replicate_weights or [])),
        "survey_replicate_type": survey_replicate_type,
        "survey_lonely_psu": survey_lonely_psu,
        "survey_weight_frame": survey_weight_frame,
        "survey_subpop": survey_subpop,
        # Only when set: an absent key keeps every earlier run's inputs.
        **({"survey_df": survey_df} if survey_df else {}),
        **({"estimation_engine": estimation_engine} if estimation_engine else {}),
        "did_mode": did_mode,
        "did_cohort_col": did_cohort_col,
        "did_treat_col": did_treat_col,
        "did_post_col": did_post_col,
        "did_status_col": did_status_col,
        "did_treatment_path": did_treatment_path,
        "cs_control_group": cs_control_group,
        "cs_est_method": cs_est_method,
        "cs_base_period": cs_base_period,
        "cs_anticipation": str(cs_anticipation),
        "cs_cluster_var": cs_cluster_var,
        "honest_did": str(honest_did).lower(),
        "model_options": normalized_model_options,
    }
    if model_options_binding is not None:
        direct_form["model_options_binding"] = model_options_binding
    if normalized_labels:
        direct_form["labels"] = normalized_labels
    upload_path = input_files[0] if input_files else None
    upload_filename = upload_path.name if upload_path is not None else None
    upload_sha = (
        store_upload_file(project_root, upload_path) if upload_path is not None
        else store_upload_bytes(project_root, b"", filename="upload.csv")
    )
    from ..contracts.model.execution_profile import request_contract_summary

    requested_covariance = (effective_covariance or "").strip().lower()
    wire_covariance = requested_covariance or "robust"
    executable_payload = {
        "model_type": model_type,
        "covariance": wire_covariance,
        "entity_col": entity_col,
        "y": y,
        "x": list(x),
        "model_options": normalized_model_options,
        "form": direct_form,
        "rerun_of": None,
        "from_node": None,
    }
    if model_options_binding is not None:
        executable_payload["model_options_binding"] = model_options_binding
    if normalized_labels:
        executable_payload["labels"] = normalized_labels
    write_run_inputs(
        run.root,
        form=direct_form,
        upload={"sha256": upload_sha, "filename": upload_filename},
        rerun_of=None,
        from_node=None,
        rerun_reason="initial",
        override_hash=None,
        dag_hash=dag_hash(upload_sha, direct_form),
        contract_summary=request_contract_summary(
            model_type, requested_covariance, entity_col=entity_col, y=y, x=x
        ),
        executable_payload=executable_payload,
        rerun_inputs={"rerun_of": None, "from_node": None, "rerun_reason": "initial"},
    )
    _write_manifest(
        run.root,
        run.run_id,
        mode,
        "running",
        _lineage(input_files),
        started_at=started_at,
        y=y,
        x=x,
        requested_model_type=model_type,
    )

    try:
        return _run_workflow(
            run.root,
            run.run_id,
            input_files,
            mode,
            y,
            x,
            config,
            started_at,
            model_type=model_type,
            imputation=imputation,
            by_group=by_group,
            statistical_tests=statistical_tests,
            entity_col=entity_col,
            time_col=time_col,
            covariance=covariance,
            prediction_model_type=prediction_model_type,
            prediction_cv_folds=prediction_cv_folds,
            prediction_sampling_method=prediction_sampling_method,
            prediction_data_structure=prediction_data_structure,
            prediction_entity_column=prediction_entity_column,
            prediction_group_column=prediction_group_column,
            prediction_time_column=prediction_time_column,
            prediction_final_holdout_fraction=prediction_final_holdout_fraction,
            prediction_shuffle=prediction_shuffle,
            iv_endog=iv_endog,
            iv_instruments=iv_instruments,
            did_mode=did_mode,
            did_cohort_col=did_cohort_col,
            did_treat_col=did_treat_col,
            did_post_col=did_post_col,
            did_status_col=did_status_col,
            did_treatment_path=did_treatment_path,
            cs_control_group=cs_control_group,
            cs_est_method=cs_est_method,
            cs_base_period=cs_base_period,
            cs_anticipation=cs_anticipation,
            cs_cluster_var=cs_cluster_var,
            honest_did=honest_did,
            model_options=normalized_model_options,
            model_options_binding=model_options_binding,
            frequency_weight=frequency_weight,
            analysis_weight=analysis_weight,
            sampling_weight=sampling_weight,
            survey_strata_col=survey_strata_col,
            survey_psu_col=survey_psu_col,
            survey_fpc_col=survey_fpc_col,
            survey_replicate_weights=survey_replicate_weights,
            survey_replicate_type=survey_replicate_type,
            survey_lonely_psu=survey_lonely_psu,
            survey_weight_frame=survey_weight_frame,
            survey_subpop=survey_subpop,
            survey_df=survey_df,
            estimation_engine=estimation_engine,
            labels=normalized_labels,
            expected_upload_sha=upload_sha if input_files else None,
            on_step=on_step,
            stop_reason=stop_reason,
        )
    except OptionalDependencyNotInstalled as exc:
        details = exc.to_issue_details()
        issue = GuardrailIssue(
            Severity.BLOCKER,
            details["error_code"],
            details["message"],
            {
                "step": details["step"],
                "engine": details["engine"],
                "model_type": details["model_type"],
                **details["details"],
            },
        )
        write_json(run.root / "errors.json", {"issues": [issue.to_dict()]})
        _write_manifest(
            run.root,
            run.run_id,
            mode,
            "failed",
            _lineage(input_files),
            started_at=started_at,
            y=y,
            x=x,
            requested_model_type=model_type,
        )
        raise
    except WorkflowValidationError as exc:
        evidence = dict(exc.evidence)
        # Only fill model_id/engine when the model_type is known and not
        # "auto" (which would produce meaningless "auto_1" / "unknown").
        if model_type != "auto":
            evidence.setdefault("model_type", model_type)
            evidence.setdefault("model_id", _model_id_for_type(model_type))
            evidence.setdefault("engine", _engine_for_type(model_type))
        issue = GuardrailIssue(
            Severity.BLOCKER,
            exc.error_code,
            str(exc),
            evidence,
        )
        # Merge with existing validation issues instead of overwriting.
        # Validation may have already written INFO/WARNING issues before
        # this blocker was raised.
        errors_path = run.root / "errors.json"
        existing_issues: list[dict[str, Any]] = []
        if errors_path.exists():
            existing = read_json(errors_path)
            if isinstance(existing, dict):
                existing_issues = existing.get("issues", [])
        write_json(errors_path, {"issues": [*existing_issues, issue.to_dict()]})
        _write_manifest(
            run.root,
            run.run_id,
            mode,
            "failed",
            _lineage(input_files),
            started_at=started_at,
            y=y,
            x=x,
            requested_model_type=model_type,
        )
        raise
    except Exception as exc:
        issue = GuardrailIssue(
            Severity.BLOCKER,
            "WORKFLOW_FAILED",
            "Workflow failed before completion.",
            {"error": str(exc)},
        )
        write_json(run.root / "errors.json", {"issues": [issue.to_dict()]})
        _write_manifest(
            run.root,
            run.run_id,
            mode,
            "failed",
            _lineage(input_files),
            started_at=started_at,
            y=y,
            x=x,
            requested_model_type=model_type,
        )
        raise


def parse_imputation_request(raw: str | dict | None) -> dict | None:
    if raw is None:
        return None
    if isinstance(raw, dict):
        return raw
    if raw.strip() == "":
        return None
    parsed = json.loads(raw)
    if not isinstance(parsed, dict):
        raise ValueError("imputation must be a JSON object")
    return parsed


def parse_by_group_request(raw: str | dict | None) -> dict | None:
    """``{"column": <grouping column>}``; empty means no by-group execution."""
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None
    parsed = json.loads(raw) if isinstance(raw, str) else raw
    if not isinstance(parsed, dict) or set(parsed) - {"column"} or not isinstance(parsed.get("column"), str) \
            or not parsed["column"].strip():
        raise ValueError('by_group must be a JSON object {"column": <grouping column>}')
    return {"column": parsed["column"].strip()}


def run_batch_y_workflow(
    project_root: Path,
    input_files: list[Path],
    *,
    mode: str,
    y_list: list[str],
    x: list[str],
    sampling_weight: str = "",
    survey_strata_col: str = "",
    survey_psu_col: str = "",
    survey_fpc_col: str = "",
    survey_replicate_weights: list[str] | None = None,
    survey_replicate_type: str = "",
    survey_lonely_psu: str = "",
    survey_weight_frame: str = "",
    survey_subpop: str = "",
    survey_df: str = "",
) -> dict[str, Any]:
    """Run one workflow per outcome column.

    v1.8.7 block 1: this loop used to forward only ``mode``/``y``/``x``, so every
    other declaration posted to ``/runs/batch`` was dropped without a word.  The
    survey design travels with the batch now; ``sampling_weight`` comes with it
    because a design without its weight is only half a declaration.
    """

    runs: list[dict[str, str | None]] = []
    for y in y_list:
        result = run_workflow(
            project_root, input_files, mode=mode, y=y, x=x,
            sampling_weight=sampling_weight,
            survey_strata_col=survey_strata_col,
            survey_psu_col=survey_psu_col,
            survey_fpc_col=survey_fpc_col,
            survey_replicate_weights=survey_replicate_weights,
            survey_replicate_type=survey_replicate_type,
            survey_lonely_psu=survey_lonely_psu,
            survey_weight_frame=survey_weight_frame,
            survey_subpop=survey_subpop,
            survey_df=survey_df,
        )
        run_id = result["run_id"]
        run_root = Path(project_root) / "runs" / run_id
        model_summary = _primary_model_summary(run_root)
        runs.append(
            {
                "y": y,
                "run_id": run_id,
                "status": result["status"],
                "model_id": model_summary.get("model_id"),
                "model_type": model_summary.get("model_type"),
            }
        )
    status = "completed" if all(item["status"] == "completed" for item in runs) else "partial"
    return {"status": status, "runs": runs}


def _run_workflow(
    run_root: Path,
    run_id: str,
    input_files: list[Path],
    mode: str,
    y: str,
    x: list[str],
    config: Any,
    started_at: str,
    on_step: Callable[[str, str, str], None] | None = None,
    model_type: str = "auto",
    sheet_name: str | None = None,
    transpose: bool = False,
    imputation: dict | None = None,
    by_group: dict | None = None,
    statistical_tests: dict | None = None,
    entity_col: str = "",
    time_col: str = "",
    covariance: str = "",
    prediction_model_type: str = "",
    prediction_cv_folds: int = 0,
    prediction_sampling_method: str = "",
    prediction_data_structure: str | None = None,
    prediction_entity_column: str = "",
    prediction_group_column: str = "",
    prediction_time_column: str = "",
    prediction_final_holdout_fraction: float | None = None,
    prediction_shuffle: bool | None = None,
    iv_endog: list[str] | None = None,
    iv_instruments: list[str] | None = None,
    did_mode: str = "",
    did_cohort_col: str = "",
    did_treat_col: str = "",
    did_post_col: str = "",
    did_status_col: str = "",
    did_treatment_path: str = "",
    cs_control_group: str = "",
    cs_est_method: str = "",
    cs_base_period: str = "",
    cs_anticipation: int = 0,
    cs_cluster_var: str = "",
    honest_did: bool = False,
    model_options: dict[str, object] | None = None,
    model_options_binding: dict[str, str] | None = None,
    frequency_weight: str = "",
    analysis_weight: str = "",
    sampling_weight: str = "",
    survey_strata_col: str = "",
    survey_psu_col: str = "",
    survey_fpc_col: str = "",
    survey_replicate_weights: list[str] | None = None,
    survey_replicate_type: str = "",
    survey_lonely_psu: str = "",
    survey_weight_frame: str = "",
    survey_subpop: str = "",
    survey_df: str = "",
    estimation_engine: str = "",
    labels: dict[str, object] | None = None,
    lmm_execution_admission: object | None = None,
    stop_reason: Callable[[], str | None] | None = None,
    expected_upload_sha: str | None = None,
) -> dict[str, str]:
    """Thin pipeline driver: build env+ctx, iterate PIPELINE, short-circuit on
    terminal_status. All per-stage work lives in ``backend/workbench/engine/stages/``
    — this function only assembles inputs, drives the loop, and returns the
    final status.
    """
    from ..engine.stages import PIPELINE
    from ..model_options import canonicalize_model_options
    from ..services.run_service import _normalize_labels

    if mode == 'import' and (y or x or model_type != 'auto' or model_options or imputation or statistical_tests or by_group):
        raise ValueError('Import-only runs cannot include estimation, imputation or testing requests; import first, then propose the analysis.')

    normalized_model_options = canonicalize_model_options(
        {} if model_options is None else model_options
    )
    normalized_labels = _normalize_labels(labels)
    from ..contracts.model.execution_profile import resolve_request_covariance

    effective_covariance = resolve_request_covariance(
        model_type, covariance, normalized_model_options
    )

    _graph_store = GraphStore(runs_root=run_root.parent)
    _recorder = GraphRecorder(run_id=run_id, store=_graph_store)

    env = RunEnv(
        run_root=run_root,
        run_id=run_id,
        recorder=_recorder,
        on_step=on_step,
        stop_reason=stop_reason,
        lmm_execution_admission=lmm_execution_admission,
    )
    ctx = ModelingContext(
        data=DataHandle(
            frame=pd.DataFrame(),
            artifact_id="raw",
            provenance=tuple(f"raw_{p.name}" for p in input_files),
        ),
        y_col=y,
        x_cols=list(x),
        requested_model_type=model_type,
    )
    ctx.artifacts["_input_files"] = input_files
    ctx.artifacts["_config"] = config
    ctx.artifacts["_sheet_name"] = sheet_name
    ctx.artifacts["_transpose"] = transpose
    ctx.artifacts["_mode"] = mode
    ctx.artifacts["_y"] = y
    ctx.artifacts["_x"] = x
    ctx.artifacts["_model_type"] = model_type
    ctx.artifacts["_started_at"] = started_at
    ctx.artifacts["_imputation_request"] = imputation
    ctx.artifacts["_by_group_request"] = parse_by_group_request(by_group)
    ctx.artifacts["_statistical_tests_request"] = statistical_tests
    ctx.artifacts["_entity_col"] = entity_col
    ctx.artifacts["_time_col"] = time_col
    ctx.artifacts["_covariance"] = effective_covariance
    ctx.artifacts["_prediction_model_type"] = prediction_model_type
    ctx.artifacts["_prediction_cv_folds"] = prediction_cv_folds
    ctx.artifacts["_prediction_sampling_method"] = prediction_sampling_method
    ctx.artifacts["_prediction_data_structure"] = prediction_data_structure
    ctx.artifacts["_prediction_entity_column"] = prediction_entity_column
    ctx.artifacts["_prediction_group_column"] = prediction_group_column
    ctx.artifacts["_prediction_time_column"] = prediction_time_column
    ctx.artifacts["_prediction_final_holdout_fraction"] = prediction_final_holdout_fraction
    ctx.artifacts["_prediction_shuffle"] = prediction_shuffle
    ctx.artifacts["_frequency_weight"] = frequency_weight
    ctx.artifacts["_analysis_weight"] = analysis_weight
    ctx.artifacts["_sampling_weight"] = sampling_weight
    # v1.8.7 block 1: complex survey design declarations travel to ctx and stop
    # here.  No stage reads them yet -- the variance engine consumes them later.
    ctx.artifacts["_survey_strata_col"] = survey_strata_col
    ctx.artifacts["_survey_psu_col"] = survey_psu_col
    ctx.artifacts["_survey_fpc_col"] = survey_fpc_col
    ctx.artifacts["_survey_replicate_weights"] = list(survey_replicate_weights or [])
    ctx.artifacts["_survey_replicate_type"] = survey_replicate_type
    ctx.artifacts["_survey_lonely_psu"] = survey_lonely_psu
    ctx.artifacts["_survey_weight_frame"] = survey_weight_frame
    ctx.artifacts["_survey_subpop"] = survey_subpop
    ctx.artifacts["_survey_df"] = survey_df
    from ..estimation_engine import stored_choice as _stored_engine_choice

    ctx.artifacts["_estimation_engine"] = _stored_engine_choice(estimation_engine)
    ctx.artifacts["_labels"] = normalized_labels
    ctx.artifacts["_iv_endog"] = [normalize_column_name(c) for c in (iv_endog or [])]
    ctx.artifacts["_iv_instruments"] = [normalize_column_name(c) for c in (iv_instruments or [])]
    ctx.artifacts["_did_mode"] = did_mode
    ctx.artifacts["_did_cohort_col"] = normalize_column_name(did_cohort_col) if did_cohort_col else ""
    ctx.artifacts["_did_treat_col"] = normalize_column_name(did_treat_col) if did_treat_col else ""
    ctx.artifacts["_did_post_col"] = normalize_column_name(did_post_col) if did_post_col else ""
    ctx.artifacts["_did_status_col"] = normalize_column_name(did_status_col) if did_status_col else ""
    ctx.artifacts["_dcdh_treatment_col"] = normalize_column_name(did_treatment_path) if did_treatment_path else ""
    ctx.artifacts["_cs_control_group"] = cs_control_group
    ctx.artifacts["_cs_est_method"] = cs_est_method
    ctx.artifacts["_cs_base_period"] = cs_base_period
    ctx.artifacts["_cs_anticipation"] = cs_anticipation
    ctx.artifacts["_cs_cluster_var"] = normalize_column_name(cs_cluster_var) if cs_cluster_var else ""
    ctx.artifacts["_honest_did"] = bool(honest_did)
    ctx.artifacts["_model_options"] = normalized_model_options
    ctx.artifacts["_model_options_binding"] = model_options_binding

    from .. import flags
    from ..lineage.incremental import run_pipeline_traced
    from ..artifacts import sha256_file
    # Always run the traced pipeline so the lineage index (node_index.json) + the
    # cross-run forest exist for EVERY run — the lineage graph IS the forest, so it
    # must be available without any flag. The incremental-cache flag now only controls
    # compute-skip (MICE restore); with it off we force_full (skip nothing), so results
    # stay byte-identical to the old plain pipeline (golden 0-drift). node_index / CAS /
    # trace are additive serve-layer artifacts and never touch engine outputs.
    upload_hash = (expected_upload_sha or sha256_file(input_files[0])) if input_files else ""
    form = {
        "model_type": model_type,
        "covariance": effective_covariance,
        "entity_col": entity_col,
        "time_col": time_col,
        "iv_endog": list(iv_endog or []),
        "iv_instruments": list(iv_instruments or []),
        "y": y,
        "x": list(x),
        "imputation": imputation,
        # Only when set: an absent key keeps every other run's node hash.
        **({"by_group": by_group} if by_group is not None else {}),
        "prediction_model_type": prediction_model_type,
        "prediction_cv_folds": prediction_cv_folds,
        "prediction_sampling_method": prediction_sampling_method,
        "prediction_data_structure": prediction_data_structure,
        "prediction_entity_column": prediction_entity_column,
        "prediction_group_column": prediction_group_column,
        "prediction_time_column": prediction_time_column,
        "prediction_final_holdout_fraction": prediction_final_holdout_fraction,
        "prediction_shuffle": prediction_shuffle,
        "frequency_weight": frequency_weight,
        "analysis_weight": analysis_weight,
        "sampling_weight": sampling_weight,
        "model_options": normalized_model_options,
    }
    if normalized_labels:
        form["labels"] = normalized_labels
    if model_options_binding is not None:
        form["model_options_binding"] = model_options_binding
    if estimation_engine:
        # Results from another engine are other bytes, so they get other node identities.
        form["estimation_engine"] = estimation_engine
    cfg = {
        "random_seed": getattr(config, "random_seed", 20260429),
        "imputation_method": getattr(config, "imputation_method", ""),
        "imputation_m": getattr(config, "imputation_m", 5),
        "imputation_max_iter": getattr(config, "imputation_max_iter", 10),
        "max_missing_rate": getattr(config, "max_missing_rate", 0.4),
        "run_timeout_s": getattr(config, "run_timeout_s", 1800.0),
    }
    # Import is the same ingestion/cleaning/profile path, with no prerequisite
    # regression or model-sample validation. It creates data evidence, not a fit.
    pipeline = [stage for stage in PIPELINE if stage.name in {'source', 'cleaning', 'profiling'}] if mode == 'import' else PIPELINE
    ctx = run_pipeline_traced(
        pipeline, ctx, env, form=form, config=cfg,
        force_full=flags.force_full_recompute() or not flags.incremental_cache(),
        upload_hash=upload_hash,
    )
    if mode == 'import':
        from ..graph_model import Stage

        _recorder.record_stage(node_id='stage:cleaned', display_label='Imported dataset',
                               payload_ref='processed/cleaned_dataset.parquet', stage=Stage.CLEAN,
                               summary=f'{len(ctx.data.frame)} rows × {len(ctx.data.frame.columns)} cols')
        _recorder.record_edge(edge_id='raw:cleaned', source_id='stage:raw', target_id='stage:cleaned', op='clean')
        _recorder.flush()
        # Without an identity the nodes exist but no node tool can address them.
        if ctx.artifacts.get('_node_hashes'):
            from ..lineage.node_index import write_node_index
            write_node_index(run_root, ctx.artifacts['_node_hashes'], normalized_y='', normalized_x=[],
                             model_results=[], upload_hash=ctx.artifacts.get('_upload_hash', ''))
        _write_manifest(run_root, run_id, mode, 'completed', _lineage(input_files),
                        started_at=started_at, y='', x=[], requested_model_type='auto')
        ctx.terminal_status = 'completed'
    return {"run_id": run_id, "status": ctx.terminal_status}


from ..report_view_model import _mice_imputation_fact
from ._report_build import (
    _build_descriptive_stats,
    _build_variable_importance,
    _coefficient_rows,
    _coefficient_rows_for_models,
    _importance_sort_key,
    _model_summary,
    _variable_summary,
    _write_inference_kernel,
    _write_model_result,
)

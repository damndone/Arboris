"""Execute validated Workbench operations and check their result envelopes."""
from __future__ import annotations
from collections.abc import Mapping
import json
import math
from typing import Any
import numpy as np
import pandas as pd
from ..native_research import NATIVE_RESEARCH_OPERATIONS, compute_native_research
from ..research_contracts import (
    NoEstimableResult,
    WorkflowCapabilityAdapter,
    WorkflowCapabilityAdapterError,
    WorkflowCapabilityExecution,
    check_frame_columns,
    check_series_inputs,
    check_statistical_inputs,
)
from .workflow_requests import (
    _validate_imputation_request,
    _validate_model_request,
    _validate_native_research,
    _validate_network_request,
    _validate_prediction_request,
    _validate_resample_request,
    _validate_statistical_request,
    _validate_time_series_request,
    has_adapter_schema,
    preflight_statistical,
    workflow_capability_request_schema,
)


def _json_safe(value: Any, *, path: str = "result") -> Any:
    """Convert numerical scalars while rejecting non-finite or opaque values."""

    if isinstance(value, Mapping):
        return {
            str(key): _json_safe(item, path=f"{path}.{key}")
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_json_safe(item, path=f"{path}[{index}]") for index, item in enumerate(value)]
    if isinstance(value, np.generic):
        return _json_safe(value.item(), path=path)
    if isinstance(value, (pd.Timestamp, pd.Timedelta)):
        return value.isoformat()
    if isinstance(value, (str, bool)) or value is None:
        return value
    if isinstance(value, (int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            raise WorkflowCapabilityAdapterError(f"{path} contains a non-finite number")
        return value
    raise WorkflowCapabilityAdapterError(
        f"{path} contains an unsupported value type: {type(value).__name__}"
    )


def _frame_for_columns(frame: pd.DataFrame, columns: list[str], *, operation_id: str, numeric: bool = False) -> pd.DataFrame:
    check_frame_columns(frame, columns, operation_id=operation_id, numeric=numeric)
    return frame.loc[:, columns].copy()


def _execute_statistical(frame: pd.DataFrame, request: Mapping[str, Any]) -> WorkflowCapabilityExecution:
    from ..contracts.model.result_versions import FIT_POLICY_KEY, applying_fit_policy, fit_policy

    with applying_fit_policy(request["options"]):
        execution = _statistical_execution(frame, request)
        if fit_policy() >= 7:
            execution.payload["result"][FIT_POLICY_KEY] = fit_policy()
        return execution


def _statistical_execution(frame, request):
    from ..combinators.by_group import ByGroupRefusal, run_test_by_group

    check_statistical_inputs(frame, request)
    operation_id = request["operation_id"]
    columns = list(request["column_bindings"]["columns"])
    by_group = request["options"].get("by_group")
    if by_group:
        check_frame_columns(frame, [by_group], operation_id=operation_id)
        try:
            payload = run_test_by_group(frame, by_group, operation_id, lambda rows: _statistical_family_payload(rows, request))
        except ByGroupRefusal as refusal:
            raise WorkflowCapabilityAdapterError(f"{operation_id}: {refusal.message}") from refusal
    else:
        payload = _statistical_family_payload(frame, request)
    assumptions = sorted(
        {
            str(item)
            for row in payload["results"]
            if isinstance(row, Mapping)
            for item in row.get("assumptions", [])
            if isinstance(item, str) and item
        }
    )
    if not assumptions:
        assumptions = ["The declared source columns and the selected test-family input rules were used."]
    family = operation_id.removeprefix("test.")
    result = {
        "operation_id": operation_id,
        "family": family,
        "source_columns": columns,
        "result": _json_safe(payload),
        "assumptions": assumptions,
        "correction_scope": payload.get("correction_scope", family),
    }
    if by_group:
        result["ledger_count"] = payload["by_group"]["estimated_groups"]
    return WorkflowCapabilityExecution(payload=_json_safe(result))


def _statistical_family_payload(frame: pd.DataFrame, request: Mapping[str, Any]) -> dict[str, Any]:
    """The family's result on these rows; refuses when it has no estimable comparison."""
    from ..statistical_tests import TEST_FAMILIES, run_named_statistical_test, run_statistical_tests

    operation_id, options = request["operation_id"], request["options"]
    columns = list(request["column_bindings"]["columns"])
    selected_frame = frame if list(frame.columns) == columns else frame.loc[:, columns]

    family = operation_id.removeprefix("test.")
    contract = TEST_FAMILIES[family]
    if contract.runner_for(options) is not None:
        try:
            results = {family: run_named_statistical_test(
                selected_frame, family=family, analysis_columns=columns, source_frame=frame,
                **contract.request.kernel_arguments(options, named=True))}
        except ValueError as exc:
            raise WorkflowCapabilityAdapterError(f"{operation_id}: {exc}") from exc
    else:
        results = run_statistical_tests(
            selected_frame,
            analysis_columns=columns,
            **contract.request.kernel_arguments(options, named=False),
        )
    payload = results.get(family)
    if not isinstance(payload, Mapping) or not isinstance(payload.get("results"), list):
        raise WorkflowCapabilityAdapterError(
            f"{operation_id} did not return its declared result shape"
        )
    if not payload["results"]:
        elsewhere = sorted(
            f"test.{name}" for name, other in results.items()
            if name != family and isinstance(other, Mapping) and other.get("results")
        )
        reason = "no estimable comparison for the declared columns (" + ", ".join(
            f"{column}: {selected_frame[column].dtype}, {selected_frame[column].nunique()} values" for column in columns) + ")."
        raise NoEstimableResult(
            f"{operation_id} has {reason} "
            + (f"These columns do give results under: {', '.join(elsewhere)}." if elsewhere else "No test family has a result for them.")
            + (f" Two paired measurements go to test.evidence with options.paired_columns [[\"{columns[0]}\", \"{columns[1]}\"]]."
               if family in {"t_tests", "nonparametric"} and len(columns) == 2 else ""),
            reason=reason[0].upper() + reason[1:], alternatives=elsewhere)
    return payload


def _execute_prediction(frame: pd.DataFrame, request: Mapping[str, Any]) -> WorkflowCapabilityExecution:
    operation_id = str(request["operation_id"])
    outcome = str(request["column_bindings"]["outcome"])
    features = list(request["column_bindings"]["features"])
    selected = _frame_for_columns(frame, [outcome, *features], operation_id=operation_id, numeric=True)
    options = request["options"]
    model_type = operation_id.removeprefix("prediction.")
    seed = options.get("random_seed", 20260429)
    if type(seed) is not int or seed < 0:
        raise WorkflowCapabilityAdapterError(f"{operation_id} random_seed must be a non-negative integer")
    folds = options.get("cv_folds", 5)
    if type(folds) is not int or not 2 <= folds <= 10:
        raise WorkflowCapabilityAdapterError(f"{operation_id} cv_folds must be an integer between 2 and 10")
    holdout = options.get("final_holdout_fraction", 0.25)
    if type(holdout) not in (int, float) or not 0.05 <= float(holdout) <= 0.5:
        raise WorkflowCapabilityAdapterError(f"{operation_id} final_holdout_fraction must be between 0.05 and 0.5")
    shuffle = options.get("shuffle", True)
    if type(shuffle) is not bool:
        raise WorkflowCapabilityAdapterError(f"{operation_id} shuffle must be a boolean")
    structure_kind = options.get("data_structure", "iid")
    if structure_kind not in {"iid", "grouped"}:
        raise WorkflowCapabilityAdapterError(
            f"{operation_id} data_structure must be iid or grouped; temporal/panel profiles are not executable here"
        )
    group_column = options.get("group_column")
    if structure_kind == "grouped" and (type(group_column) is not str or not group_column):
        raise WorkflowCapabilityAdapterError(f"{operation_id} grouped data requires group_column")
    if structure_kind == "grouped":
        check_frame_columns(frame, [group_column], operation_id=operation_id)
        if frame[group_column].isna().any():
            raise WorkflowCapabilityAdapterError(
                f"{operation_id} group column contains missing values; grouped prediction "
                "requires an explicit group identity for every row"
            )
    protocol_frame = selected.copy()
    if protocol_frame.index.has_duplicates:
        raise WorkflowCapabilityAdapterError(f"{operation_id} requires unique input row identity")
    protocol_frame.index = [str(value) for value in protocol_frame.index]
    groups = frame.loc[:, group_column].astype(str).tolist() if structure_kind == "grouped" else None
    from ..prediction import make_v186_estimator_factory
    from ..predictive_research.contracts import (
        AvailabilitySpecV1,
        SampleSpecV1,
        SamplingSpecV1,
        SplitPlanV1,
        StructureSpecV1,
    )
    from ..predictive_research.prediction_protocol import dataset_snapshot_hash, run_oos_prediction
    from ..predictive_research.split_kernel import build_split_plan

    strategy = "grouped" if structure_kind == "grouped" else "iid"
    split = build_split_plan(
        row_refs=tuple(protocol_frame.index),
        strategy=strategy,
        groups=groups,
        final_holdout_fraction=float(holdout),
        cv_folds=folds,
        shuffle=shuffle,
        random_seed=seed,
    )
    structure = StructureSpecV1(
        kind=structure_kind,
        group_column=group_column if structure_kind == "grouped" else None,
        provenance="user_confirmed",
    )
    sample_spec = SampleSpecV1(
        dataset_sha256=dataset_snapshot_hash(protocol_frame),
        sampling=SamplingSpecV1(),
        split_plan=SplitPlanV1(
            strategy=strategy,
            profile_id=("grouped_holdout_groupkfold" if strategy == "grouped" else "iid_holdout_kfold"),
            profile_version=1,
            effective_parameters={**split.effective_parameters, "model_id": operation_id},
        ),
        structure=structure,
        availability=AvailabilitySpecV1(
            kind="declared",
            feature_available_at="workflow_input",
            label_available_at="workflow_input",
            validation_status="declared",
        ),
        split_plan_ref=split.content_hash,
    )
    model_result = run_oos_prediction(
        frame=protocol_frame,
        target=outcome,
        features=tuple(features),
        sample_spec=sample_spec,
        split_receipt=split,
        estimator_factory=make_v186_estimator_factory(model_type, seed),
        model_id=operation_id,
        control_seed=seed,
        imputation_method=options.get("imputation_method"),
        imputation_max_iter=options.get("imputation_max_iter", 10),
        imputation_max_missing_rate=options.get("imputation_max_missing_rate", 0.4),
    )
    evaluation = model_result.evaluation_packet
    payload = {
        "protocol": "predictive_research_v1",
        "operation_id": operation_id,
        "model_type": model_type,
        "prediction_is_causal": False,
        "evaluation": {
            "oos_n": int(evaluation["oos"]["n"]),
            "metrics": evaluation["oos"]["metrics"],
            "cv": evaluation["cv"],
        },
        "prediction_packet": model_result.prediction_packet,
        "control_packet": model_result.control_packet,
        "split_plan": split.to_dict(),
        "sample_spec": sample_spec.to_dict(),
        "assumptions": [
            "Prediction is an out-of-sample association protocol, not a causal effect.",
            "The final holdout is excluded from development fitting and cross-validation.",
        ],
    }
    return WorkflowCapabilityExecution(payload=_json_safe(payload))


def _execute_resample(frame: pd.DataFrame, request: Mapping[str, Any]) -> WorkflowCapabilityExecution:
    operation_id = str(request["operation_id"])
    outcome = str(request["column_bindings"]["outcome"])
    features = list(request["column_bindings"]["features"])
    selected = _frame_for_columns(frame, [outcome, *features], operation_id=operation_id, numeric=True)
    from ..prediction import validate_sampling_target, build_sampler

    method = operation_id.removeprefix("resample.")
    validate_sampling_target(selected[outcome], method)
    seed = request["options"].get("random_seed", 20260429)
    if type(seed) is not int or seed < 0:
        raise WorkflowCapabilityAdapterError(f"{operation_id} random_seed must be a non-negative integer")
    sampler = build_sampler(method, model_type="prediction_ridge", random_seed=seed)
    if sampler is None:
        raise WorkflowCapabilityAdapterError(f"{operation_id} did not resolve a sampler")
    features_out, target_out = sampler.fit_resample(selected[features], selected[outcome])
    output = pd.DataFrame(features_out, columns=features).reset_index(drop=True)
    output.insert(0, outcome, pd.Series(target_out).reset_index(drop=True))
    payload = {
        "operation_id": operation_id,
        "status": "completed",
        "method": method,
        "input_rows": int(len(selected)),
        "output_rows": int(len(output)),
        "columns": [outcome, *features],
        "dataset_kind": "prediction_training_data",
        "assumptions": [
            "Resampling is limited to a prediction-training dataset and is not an inference adjustment.",
            "The declared target is discrete; no continuous target was coerced or silently dropped.",
        ],
    }
    return WorkflowCapabilityExecution(
        payload=payload,
        output_frame=output,
        dataset_kind="prediction_training_data",
        artifact_type="workflow_prediction_training_data",
    )


def _execute_imputation(frame: pd.DataFrame, request: Mapping[str, Any]) -> WorkflowCapabilityExecution:
    operation_id = str(request["operation_id"])
    columns = list(request["column_bindings"]["columns"])
    selected = _frame_for_columns(frame, columns, operation_id=operation_id, numeric=True)
    missing_columns = [column for column in columns if selected[column].isna().any()]
    if not missing_columns:
        output = frame.copy(deep=True)
        status = "completed_no_missing_values"
    else:
        if len(columns) < 2:
            raise WorkflowCapabilityAdapterError(
                f"{operation_id} MICE requires at least two selected numeric columns"
            )
        max_rate = request["options"].get("max_missing_rate", 0.4)
        if type(max_rate) not in (int, float) or not 0 < float(max_rate) <= 1:
            raise WorkflowCapabilityAdapterError(f"{operation_id} max_missing_rate must be between 0 and 1")
        excessive = [
            column for column in missing_columns
            if float(selected[column].isna().mean()) > float(max_rate)
        ]
        if excessive:
            raise WorkflowCapabilityAdapterError(
                f"{operation_id} missing rate exceeds the declared limit for: {', '.join(excessive)}"
            )
        from ..imputation import draw_mice

        seed = request["options"].get("random_seed", 20260429)
        if type(seed) is not int or seed < 0:
            raise WorkflowCapabilityAdapterError(f"{operation_id} random_seed must be a non-negative integer")
        max_iter = request["options"].get("max_iter", 10)
        if type(max_iter) is not int or not 1 <= max_iter <= 100:
            raise WorkflowCapabilityAdapterError(f"{operation_id} max_iter must be between 1 and 100")
        drawn = draw_mice(selected, seed, max_iter)
        output = frame.copy(deep=True)
        output.loc[:, columns] = drawn.loc[:, columns]
        if output.loc[:, missing_columns].isna().any().any():
            raise WorkflowCapabilityAdapterError(
                f"{operation_id} did not resolve every selected missing value; no dataset was published"
            )
        status = "completed"
    payload = {
        "operation_id": operation_id,
        "status": status,
        "method": "mice",
        "selected_columns": columns,
        "imputed_columns": missing_columns,
        "row_count": int(len(output)),
        "dataset_kind": "prepared_data",
        "pooled_estimates": False,
        "assumptions": [
            "Only selected numeric columns were imputed.",
            "The source frame was preserved and no rows were silently discarded.",
        ],
    }
    return WorkflowCapabilityExecution(
        payload=payload,
        output_frame=output,
        dataset_kind="prepared_data",
        artifact_type="workflow_prepared_data",
    )


def _execute_auto_model(frame: pd.DataFrame, request: Mapping[str, Any]) -> WorkflowCapabilityExecution:
    operation_id = str(request["operation_id"])
    outcome = str(request["column_bindings"]["outcome"])
    features = list(request["column_bindings"]["features"])
    selected = _frame_for_columns(
        frame, [outcome, *features], operation_id=operation_id, numeric=True
    )
    missing_columns = [column for column in selected.columns if selected[column].isna().any()]
    if missing_columns:
        raise WorkflowCapabilityAdapterError(
            f"{operation_id} refuses implicit complete-case row removal; missing values in: "
            + ", ".join(missing_columns)
        )
    if len(selected) < 4:
        raise WorkflowCapabilityAdapterError(f"{operation_id} requires at least four complete rows")
    target = selected[outcome]
    unique = int(target.nunique())
    import statsmodels.api as sm

    from workbench.checks.fit_checks import (
        NoFiniteEstimates, refuse_separated_counts, refuse_separated_model, require_identifiable,
    )

    design = sm.add_constant(selected[features].astype(float), has_constant="add")
    response = target.astype(float)
    if unique == 2:
        model_type = "logit"
        model = sm.Logit(response, design)
        try:
            refuse_separated_model(f"{operation_id} Logit", model)
        except NoFiniteEstimates as error:
            raise WorkflowCapabilityAdapterError(str(error)) from error
        fitted = model.fit(disp=False, maxiter=200)
        if not fitted.mle_retvals["converged"]:
            raise WorkflowCapabilityAdapterError(f"{operation_id} Logit did not converge")
    elif pd.api.types.is_integer_dtype(target) and (target >= 0).all():
        model_type = "poisson"
        model = sm.GLM(response, design, family=sm.families.Poisson())
        try:
            refuse_separated_model(f"{operation_id} Poisson", model, refuse_separated_counts)
        except NoFiniteEstimates as error:
            raise WorkflowCapabilityAdapterError(str(error)) from error
        fitted = model.fit()
        if not fitted.converged:
            raise WorkflowCapabilityAdapterError(f"{operation_id} Poisson did not converge")
    else:
        model_type = "ols"
        model = sm.OLS(response, design)
        try:
            require_identifiable(f"{operation_id} linear model", model)
        except NoFiniteEstimates as error:
            raise WorkflowCapabilityAdapterError(str(error)) from error
        fitted = model.fit()
    params = {str(name): float(value) for name, value in fitted.params.items()}
    bse = {str(name): float(value) for name, value in fitted.bse.items()}
    pvalues = {str(name): float(value) for name, value in fitted.pvalues.items()}
    payload = {
        "operation_id": operation_id,
        "status": "completed",
        "selected_model_type": model_type,
        "selection": {
            "policy": "server_y_type_policy_v1",
            "target_unique_count": unique,
            "target_dtype": str(target.dtype),
            "agent_override_allowed": False,
        },
        "result": {
            "model_type": model_type,
            "nobs": int(fitted.nobs),
            "params": params,
            "bse": bse,
            "pvalues": pvalues,
        },
        "assumptions": [
            "Model family was selected by the server-owned target-type policy.",
            "Auto selection does not authorize a causal interpretation.",
        ],
    }
    return WorkflowCapabilityExecution(payload=_json_safe(payload))


def _execute_ets(frame: pd.DataFrame, request: Mapping[str, Any]) -> WorkflowCapabilityExecution:
    operation_id = str(request["operation_id"])
    time_column = str(request["column_bindings"]["time"])
    value_column = str(request["column_bindings"]["value"])
    check_series_inputs(frame, request)
    options = {
        "time_column": time_column,
        "value_column": value_column,
        "error": "add",
        "trend": "add",
        "seasonal": None,
        "damped_trend": False,
        **dict(request["options"]),
    }
    from ..engine.packs.ets.runner import fit_ets

    outcome = fit_ets(frame, options)
    payload = {
        "operation_id": operation_id,
        "status": "completed",
        "model_type": "time_series.ets",
        "result": outcome.to_dict(),
        "assumptions": [
            "ETS estimates the conditional mean; it is not a volatility model.",
            "Time-index semantics were explicitly declared by the request.",
        ],
    }
    return WorkflowCapabilityExecution(payload=_json_safe(payload))


def _execute_arma_garch(frame: pd.DataFrame, request: Mapping[str, Any]) -> WorkflowCapabilityExecution:
    operation_id = str(request["operation_id"])
    time_column = str(request["column_bindings"]["time"])
    value_column = str(request["column_bindings"]["value"])
    check_series_inputs(frame, request)
    options = {
        "pack_id": operation_id.removeprefix("model."),
        "dataset_ref": "workflow_input",
        "time_column": time_column,
        "value_column": value_column,
        "time_index_semantics": request["options"]["time_index_semantics"],
        "transform": "level",
        "transform_confirmed": True,
        **dict(request["options"]),
    }
    from ..contracts.model.arma_garch import ArmaGarchAnalysisContract
    from ..artifacts import initialize_artifact_index
    from ..engine.context import DataHandle, ModelingContext, RunEnv
    from ..engine.packs.arma_garch.runner import fit_from_context
    from ..graph_recorder import GraphRecorder
    from ..graph_store import GraphStore
    from ..graph_model import Stage
    from tempfile import TemporaryDirectory
    from pathlib import Path

    contract = ArmaGarchAnalysisContract.from_dict(options)
    with TemporaryDirectory(prefix="workbench-workflow-arma-") as temporary:
        run_root = Path(temporary) / "run"
        run_root.mkdir(parents=True, exist_ok=True)
        initialize_artifact_index(run_root)
        ctx = ModelingContext(
            data=DataHandle.of(frame.copy(), artifact_id="workflow_input", provenance=("workflow_input",)),
            y_col=value_column,
            x_cols=[],
            requested_model_type=operation_id,
            artifacts={
                "_model_options": contract.to_dict(),
                "_frames": {"workflow_input": frame.copy()},
                "_raw_inputs": ["workflow_input"],
                "_upload_hash": "workflow_input",
            },
        )
        env = RunEnv(
            run_root=run_root,
            run_id="workflow",
            recorder=GraphRecorder(run_id="workflow", store=GraphStore(run_root.parent)),
        )
        env.recorder.record_stage(
            node_id="stage:raw",
            display_label="Workflow input",
            summary=f"Workflow input: {len(frame)} rows x {len(frame.columns)} columns",
            stage=Stage.SOURCE,
        )
        _, result, _ = fit_from_context(ctx, env)
    payload = {
        "operation_id": operation_id,
        "status": "completed",
        "model_type": operation_id,
        "result": result,
        "assumptions": [
            "ARMA-GARCH ran its pack-owned audit, frozen split, candidate selection, validation, and artifact manifest.",
            "Time-index semantics and transform were explicit server-validated options.",
        ],
    }
    return WorkflowCapabilityExecution(payload=_json_safe(payload))


def _validate_result(operation_id: str, result: Mapping[str, Any]) -> None:
    if not isinstance(result, Mapping):
        raise WorkflowCapabilityAdapterError(f"{operation_id} result must be an object")
    if result.get("operation_id") != operation_id:
        raise WorkflowCapabilityAdapterError(f"{operation_id} result operation_id is not bound to the request")
    if not isinstance(result.get("assumptions"), list) or not result["assumptions"]:
        raise WorkflowCapabilityAdapterError(f"{operation_id} result must declare assumptions")
    try:
        json.dumps(_json_safe(result), allow_nan=False, sort_keys=True)
    except (TypeError, ValueError) as exc:
        raise WorkflowCapabilityAdapterError(f"{operation_id} result is not JSON-safe: {exc}") from exc


def _execute_network(frame: pd.DataFrame, request: Mapping[str, Any]) -> WorkflowCapabilityExecution:
    from .network_capability import execute_network_request

    return WorkflowCapabilityExecution(payload=execute_network_request(frame, request, WorkflowCapabilityAdapterError))


def _execute_native_research(frame: pd.DataFrame, request: Mapping[str, Any]) -> WorkflowCapabilityExecution:
    if request["operation_id"] == "prediction.native_forest_apply":
        raise WorkflowCapabilityAdapterError("FOREST_APPLY_PROJECT_REQUIRED: use the shared project workflow executor")
    if request["operation_id"] == "quant.replay":
        from ..checks.ar_cancellation import check_cancellation
        from ..native_quant_replay import replay_with_ledger

        check_cancellation()
        raw, ledger = replay_with_ledger(frame, **request["column_bindings"], **request["options"])
        local = {"series": raw.pop("series")}
        policy = raw.pop("assumptions")
        result = {**raw, "policy": policy, "operation_id": "quant.replay", "n_rows": len(frame),
                  "assumptions": list(NATIVE_RESEARCH_OPERATIONS["quant.replay"].assumptions)}
        return WorkflowCapabilityExecution(payload=_json_safe(result), local_detail=_json_safe(local), output_frame=ledger)
    result, local = compute_native_research(frame, request)
    return WorkflowCapabilityExecution(payload=_json_safe(result), local_detail=_json_safe(local))


_ADAPTERS: dict[str, WorkflowCapabilityAdapter] = {
    "statistical_test": WorkflowCapabilityAdapter(
        "statistical_test", _validate_statistical_request, _execute_statistical, _validate_result, check_statistical_inputs
    ),
    "prediction_model": WorkflowCapabilityAdapter(
        "prediction_model", _validate_prediction_request, _execute_prediction, _validate_result,
        numeric_bindings=True,
    ),
    "resampling": WorkflowCapabilityAdapter(
        "resampling", _validate_resample_request, _execute_resample, _validate_result,
        required_module="imblearn", numeric_bindings=True,
    ),
    "imputation": WorkflowCapabilityAdapter(
        "imputation", _validate_imputation_request, _execute_imputation, _validate_result,
        numeric_bindings=True,
    ),
    "auto_model": WorkflowCapabilityAdapter(
        "auto_model", _validate_model_request, _execute_auto_model, _validate_result,
        numeric_bindings=True,
    ),
    "ets": WorkflowCapabilityAdapter(
        "ets", _validate_time_series_request, _execute_ets, _validate_result, check_series_inputs
    ),
    "arma_garch": WorkflowCapabilityAdapter(
        "arma_garch", _validate_time_series_request, _execute_arma_garch, _validate_result, check_series_inputs
    ),
    "network": WorkflowCapabilityAdapter(
        "network", _validate_network_request, _execute_network, _validate_result
    ),
    "native_research": WorkflowCapabilityAdapter(
        "native_research", _validate_native_research, _execute_native_research, _validate_result
    ),
}


def get_workflow_capability_adapter(adapter_key: str) -> WorkflowCapabilityAdapter:
    try:
        return _ADAPTERS[adapter_key]
    except KeyError as exc:
        raise KeyError(f"unknown workflow capability adapter: {adapter_key}") from exc


__all__ = [
    "WorkflowCapabilityAdapter",
    "WorkflowCapabilityAdapterError",
    "WorkflowCapabilityExecution",
    "get_workflow_capability_adapter",
    "workflow_capability_request_schema",
]

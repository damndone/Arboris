"""Operations service for workflow execution."""

from __future__ import annotations
from pathlib import Path
from typing import Any, Mapping
import pandas as pd
from ...artifacts import sha256_file
from ...data_operations import (
    DataTransformSpecV1,
    FeatureRecipeOperationSpecV1,
    WorkflowInput,
    confirm_data_transform,
    confirm_feature_recipe,
)
from ...predictive_research.contracts import FeatureRecipeV1
from ...statistical_exploration import ExplorationSpec, execute_exploration
from ..workflow import WorkflowDraft, WorkflowExecutionError, WorkflowStepResult
from .datasets import _persist_workflow_exploration
from .projection import exploration_digest, _detail_result, _record_artifact_ids, _result_row_counts
from .inputs import dataset_result


def _exploration_step(
    *,
    root: Path,
    draft: WorkflowDraft,
    lineage: Mapping[str, str],
    source_frame: pd.DataFrame,
    spec: ExplorationSpec,
    frame: pd.DataFrame | None = None,
) -> WorkflowStepResult:
    evaluated_frame = source_frame if frame is None else frame
    result = execute_exploration(evaluated_frame, spec)
    return _persist_exploration_result(
        root=root, draft=draft, lineage=lineage, frame=evaluated_frame, spec=spec, result=result
    )


def _persist_exploration_result(
    *,
    root: Path,
    draft: WorkflowDraft,
    lineage: Mapping[str, str],
    frame: pd.DataFrame,
    spec: ExplorationSpec,
    result: dict[str, Any],
) -> WorkflowStepResult:
    record, digest = _persist_workflow_exploration(
        root, draft, lineage, spec=spec, result=result, frame=frame
    )
    return WorkflowStepResult(
        artifact_ids=_record_artifact_ids(record),
        row_counts=_result_row_counts(result),
        empty_group_values=list(result.get("empty_group_values", [])),
        result_fingerprint=record["fingerprint"], product_sha256=digest,
        payload={"result": result, "record": record},
    )


def _percentile_step(root, draft, lineage, frame, step, previous, step_input, dependency_graph):
    from math import isfinite
    from ...data_v2 import decimal_literal, threshold_flags
    from ...statistical_exploration import FilterSpec, STATA_QUANTILE_METHOD

    detail, source, fingerprint = _detail_result(previous, step.depends_on, dependency_graph)
    prior = previous[source]
    if prior.restored_from_state and not prior.product_sha256:
        from ...research_contracts import same_request
        from .datasets import _exploration_spec

        producer = next(candidate for candidate in draft.steps if candidate.step_id == source)
        _, original = step_input(producer, previous)
        actual = execute_exploration(original, _exploration_spec(producer.spec))
        if not same_request(detail.get("variables"), actual.get("variables")):
            raise WorkflowExecutionError("The saved percentile evidence changed.")
    if not fingerprint:
        raise WorkflowExecutionError(f"{source} detail result fingerprint is unavailable")
    version = detail.get("numerical_version", 1)
    grouped = "groups" in step.spec
    artifacts, counts, digests = [], {}, {}
    for recipe in step.spec["groups" if grouped else "recipes"]:
        column, name = recipe["source_column"], recipe["output_name"]
        key = f"p{recipe['percentile']}"
        threshold = detail.get("variables", {}).get(column, {}).get("percentiles", {}).get(key)
        if not ((type(threshold) in (int, float) and isfinite(threshold)) or (
                version >= 2 and isinstance(threshold, str) and decimal_literal(threshold) is not None)):
            raise WorkflowExecutionError(f"{source} has no {key} for {column}")
        if name in frame.columns:
            raise WorkflowExecutionError(f"{step.step_id} output column already exists: {name}")
        target = frame
        if grouped:
            target = frame.copy(deep=False)
            target[name], _ = threshold_flags(frame[column], threshold, at_least=recipe["comparison"] == "gte")
            spec = ExplorationSpec(
                operation="summarize", selected_columns=tuple(step.spec["summarize_columns"]),
                numerical_version=version,
                filters=(FilterSpec(column=name, operator="eq", value=True),),
                derived_definitions=({**recipe, "threshold": threshold, "detail_fingerprint": fingerprint},))
            result = execute_exploration(target, spec)
            counts[name] = int(result["filtered_row_count"])
            if not counts[name]:
                raise WorkflowExecutionError(f"{step.step_id} empty derived group: {name}")
        else:
            spec = ExplorationSpec(operation="derive_boolean", selected_columns=(column,), numerical_version=version,
                                   options={**recipe, "quantile_method": STATA_QUANTILE_METHOD})
            result = execute_exploration(target, spec)
            actual = result.get("derived", {}).get("threshold")
            if version >= 2:
                matches = decimal_literal(actual) == decimal_literal(threshold)
            else:
                matches = actual is not None and isfinite(actual) and abs(float(actual) - float(threshold)) <= 1e-12
            if not matches:
                raise WorkflowExecutionError(f"{step.step_id} threshold for {name} is not sourced from {source}")
            counts[name] = int(result["source_row_count"])
        record, digest = _persist_workflow_exploration(root, draft, lineage, spec=spec, result=result, frame=target)
        artifacts.extend(_record_artifact_ids(record))
        digests[record["artifact_id"]] = digest
    payload = {"groups": counts} if grouped else {"detail": detail, "threshold_source": {
        "step_id": source, "artifact_role": "result", "result_fingerprint": fingerprint}}
    return WorkflowStepResult(artifact_ids=list(dict.fromkeys(artifacts)), row_counts=counts, payload=payload,
                              product_sha256=exploration_digest(digests), result_fingerprint=None if grouped else step.fingerprint)


def _persist_data_management_step(
    *,
    root: Path,
    draft: WorkflowDraft,
    lineage: Mapping[str, str],
    step: Any,
) -> WorkflowStepResult:
    """Execute every declared P4 data producer through one service adapter."""
    operation_id = str(step.operation_id)
    operation = operation_id.removeprefix("data.")
    source_run_id = str(draft.target["run_id"])
    source_node_id = str(lineage["node_ref"])
    source_artifact_id = str(lineage["artifact_id"])
    run_root = root / "runs" / source_run_id
    expected = WorkflowInput(str(lineage["sha256"]), f"exec_{step.fingerprint}",
                             step.spec.get("data_input_fingerprint", {}), root_input="source" not in step.spec)
    if operation == "feature_recipe":
        recipe = FeatureRecipeV1(
            recipe_id=str(step.spec["recipe_id"]),
            operation_id=str(step.spec["recipe_operation_id"]),
            operation_version=1,
            inputs=tuple(str(item) for item in step.spec["inputs"]),
            outputs=(str(step.spec["output"]),),
            output_types=(str(step.spec.get("output_type", "numeric")),),
            parameters=dict(step.spec["parameters"]),
            fit_scope=str(step.spec.get("fit_scope", "stateless")),
            source_artifact=source_artifact_id,
            lineage_parent=source_node_id,
            missing_policy=str(step.spec.get("missing_policy", "fail_closed")),
            outlier_policy=str(step.spec.get("outlier_policy", "preserve")),
        )
        typed_spec = FeatureRecipeOperationSpecV1(
            source_run_id=source_run_id,
            source_node_id=source_node_id,
            source_artifact_id=source_artifact_id,
            recipe=recipe,
        )
        preview, effect = confirm_feature_recipe(root, typed_spec, expected)
        output_columns = list(preview.output_columns)
        row_count_before = preview.row_count
        row_count_after = preview.row_count
        fingerprint = preview.fingerprint
    else:
        from ...data_operation_registry import get_data_operation

        declaration = get_data_operation(operation)
        version = getattr(step, "operation_version", "v1")
        declaration.executor_for(version)
        typed_spec = DataTransformSpecV1(
            source_run_id=source_run_id,
            source_node_id=source_node_id,
            source_artifact_id=source_artifact_id,
            operation=operation,
            operation_version=version,
            parameters=declaration.parameters_of(step.spec),
            secondary_run_id=step.spec.get("secondary_run_id"),
            secondary_node_id=step.spec.get("secondary_node_id"),
            secondary_artifact_id=step.spec.get("secondary_artifact_id"),
        )
        preview, effect = confirm_data_transform(root, typed_spec, expected)
        output_columns = list(preview.output_columns)
        row_count_before = preview.row_count_before
        row_count_after = preview.row_count_after
        fingerprint = preview.fingerprint
    data_path = run_root / effect.artifact_path
    if not data_path.is_file():
        raise WorkflowExecutionError(
            f"{operation_id} service returned a missing persisted dataset: {effect.artifact_path}"
        )
    return dataset_result(
        data_path, source_run_id, effect.child_node_id, [effect.artifact_id, effect.recipe_artifact_id],
        sha256_file(data_path), fingerprint, {"source": int(row_count_before), "output": int(row_count_after)},
        operation_id=operation_id, output_columns=output_columns,
    )

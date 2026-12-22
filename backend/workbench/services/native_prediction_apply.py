"""Authenticate a saved native forest before preview or shared execution."""

from __future__ import annotations

from pathlib import Path

import numpy as np

from ..api_errors import WorkbenchAPIError
from ..graph_model import NodeKind
from ..data_operations import schema_sidecar_path
from ..data_operations.graph import registered_dataset
from ..data_operations.source_cache import dataset_graph, verify_table_digest
from ..lineage.node_write_validation import _is_simple_run_id
from ..native_prediction_apply import (
    OPERATION_ID, CLASSIFICATION_OPERATION, TRAINING_OPERATIONS, apply_output_columns,
    forest_buffer, score_saved_forest, validate_apply_frame,
)
from ..native_research import NATIVE_RESEARCH_OPERATIONS, native_result_operation
from ..repository.run_repository import _resolve_run_root
from .pinned_run_directory import PinnedRunError
from .server_run_artifacts import RegisteredRunArtifacts


_INVALID = "FOREST_APPLY_MODEL_INVALID: select an unchanged, registered regression or binary forest result"
_READ_ERRORS = WorkbenchAPIError, PinnedRunError, OSError, KeyError, TypeError, AttributeError, ValueError, RecursionError


def _read_forest(index, graph, artifact_id, digest):
    training = native_result_operation(artifact_id) if isinstance(artifact_id, str) else None
    run_id, node_id = index.root.name, f"native-result:{artifact_id}"
    if training not in TRAINING_OPERATIONS or graph.run_id != run_id:
        raise ValueError(_INVALID)
    node = graph.nodes.get(node_id)
    if (node is None or node.kind != NodeKind.OPERATION or node.node_hash != digest
            or node.id != node_id or not node.payload_ref):
        raise ValueError(_INVALID)
    product = index.verified(artifact_id, expected_path=node.payload_ref)
    if product is None or product.sha256 != digest:
        raise ValueError(_INVALID)
    saved = product.payload
    source, result = saved["source"], saved["result"]
    if (source["node_ref"] != node.parent_stage_id
            or result.get("model_type") != training.removeprefix("prediction.")):
        raise ValueError(_INVALID)
    _, _, path, _ = registered_dataset(index.root, graph, source["node_ref"], source["artifact_id"], index=index)
    verify_table_digest(path, schema_sidecar_path(path), source["sha256"])
    forest = forest_buffer(result, saved["local_detail"]["prediction_basis"])
    pin = {"run_id": run_id, "node_id": node_id, "artifact_id": artifact_id, "sha256": digest,
           "training_source": {key: source[key] for key in ("run_id", "node_ref", "artifact_id", "sha256")}}
    return result, forest, pin


def load_saved_forest(project_root, options):
    """Read only the result jointly attested by registry, graph and node index."""
    run_id = options.get("model_run_id")
    if not isinstance(run_id, str) or not _is_simple_run_id(run_id):
        raise ValueError(_INVALID)
    try:
        root = _resolve_run_root(str(project_root), run_id)
        return _read_forest(RegisteredRunArtifacts(root), dataset_graph(root),
                            options.get("model_artifact_id"), options.get("model_sha256"))
    except _READ_ERRORS as exc:
        raise ValueError(_INVALID) from exc


def preview_saved_forest(project_root, frame, options):
    result, forest, pin = load_saved_forest(project_root, options)
    columns = _output_columns(frame, options, result)
    validate_apply_frame(frame, forest[0], columns[0])
    return result, forest, pin


def _output_columns(frame, options, result):
    columns = apply_output_columns(options, classification=result["operation_id"] == CLASSIFICATION_OPERATION)
    if any(column in frame.columns for column in columns):
        raise ValueError("FOREST_APPLY_INVALID_OUTPUT: choose new output column names")
    return columns


def execute_saved_forest(project_root, frame, request):
    """The caller has entered the normal approved workflow execution boundary."""
    from ..research_contracts import WorkflowCapabilityExecution

    options = request["options"]
    result, forest, pin = load_saved_forest(project_root, options)
    columns = _output_columns(frame, options, result)
    column = columns[0]
    classification = result["operation_id"] == CLASSIFICATION_OPERATION
    predictions, receipt = score_saved_forest(frame, forest=forest, prediction_column=column, classification=classification)
    # Existing input blocks stay shared; only the new score vector is allocated.
    output = frame.copy(deep=False)
    output[column] = (predictions >= .5).astype(np.int64) if classification else predictions
    if classification:
        output[columns[1]] = predictions
    return WorkflowCapabilityExecution(
        payload={
            "schema_version": 1, "operation_id": OPERATION_ID, "dataset_kind": "derived_data",
            "input_rows": len(frame), "output_rows": len(output), "prediction_column": column,
            "model_type": result["model_type"], "engine": result["engine"],
            "predictors": list(result["predictors"]), "model_source": pin,
            "training_native_build": result["native_build"], "native_build": receipt,
            "assumptions": list(NATIVE_RESEARCH_OPERATIONS[OPERATION_ID].assumptions),
            "prediction_summary": {"minimum": float(np.min(predictions)), "maximum": float(np.max(predictions))},
            **({"probability_column": columns[1], "classification_threshold": .5,
                "prediction_summary": {"minimum": int(output[column].min()), "maximum": int(output[column].max())},
                "probability_summary": {"minimum": float(np.min(predictions)), "maximum": float(np.max(predictions))},
            } if classification else {}),
            "policy": {"scope": "offline_prediction", "refit": False, "row_order": "input_order",
                       "outcome_required": False, "evaluation_metrics": False},
        },
        output_frame=output, dataset_kind="derived_data", artifact_type="derived_data",
    )


def saved_forest_choices(project_root) -> list[dict]:
    """Publish at most 100 authenticated choices without exposing their trees."""
    runs = Path(project_root).expanduser().resolve() / "runs"
    if not runs.is_dir():
        return []
    choices = []
    for run_root in sorted(runs.iterdir(), key=lambda path: path.name, reverse=True):
        if not run_root.is_dir() or not _is_simple_run_id(run_root.name):
            continue
        try:
            run_root = _resolve_run_root(str(project_root), run_root.name)
            index, graph = RegisteredRunArtifacts(run_root), None
        except _READ_ERRORS:
            continue
        for entry in index.recent_capabilities(TRAINING_OPERATIONS):
            try:
                if graph is None:
                    graph = dataset_graph(run_root)
                result, _, pin = _read_forest(index, graph, entry["artifact_id"], entry["sha256"])
                choices.append({
                    **{key: pin[key] for key in ("run_id", "node_id", "artifact_id", "sha256")},
                    "label": (f"{result['outcome']} · {result['split']['train_rows']:,} training rows · "
                              f"{result['options']['n_trees']} trees · {pin['run_id']} / {pin['artifact_id'][-8:]}"),
                    "predictors": list(result["predictors"]),
                    "model_type": result["model_type"],
                })
            except _READ_ERRORS:
                continue
            if len(choices) == 100:
                return choices
    return choices

"""Inputs service for workflow execution."""

from __future__ import annotations
from pathlib import Path
from typing import Any, Mapping
import numpy as np
import pandas as pd
from ...statistical_exploration import resolve_statistical_source
from ..workflow import WorkflowDraft, WorkflowExecutionError, WorkflowStepResult
from ...contracts.workflow import registry
from .constants import _PRODUCED_DATASET_FIELDS, _PRODUCED_DATASET_SCHEMA
from ...data_operations.source_cache import schema_snapshot, source_generation


def _companion(path, key):
    if key.startswith("workflow_capability_dataset_metadata_"):
        return path.with_name("metadata.json"), "workflow_capability_metadata"
    if path.parent.name == "workflow_datasets" and path.suffix == ".parquet":
        return path.with_suffix(".json"), "metadata"
    return path.with_name("recipe.json"), "metadata"


def _dataset_digest(path, binding, key):
    from ...data_operations import schema_sidecar_path
    from ...research_contracts import workflow_fingerprint

    schema, _ = schema_snapshot(schema_sidecar_path(path))
    proof, _ = schema_snapshot(_companion(path, key)[0])
    if not proof:
        raise WorkflowExecutionError("The dataset recipe or metadata is missing.")
    return workflow_fingerprint([binding, schema, key, proof]).removeprefix("sha256:")


def _dataset_companion(ids, key):
    if (not isinstance(ids, (list, tuple)) or len(ids) != 2 or ids[0] != key or ids[1] == key
            or not all(isinstance(item, str) and item for item in ids)):
        raise WorkflowExecutionError("Expected one dataset followed by its registered companion.")
    return ids[1]


def _verify_companion(products, source, receipt, step):
    key = source.artifact_id
    companion = _dataset_companion(receipt.artifact_ids, key)
    path, kind = _companion(source.path, companion)
    item = products.entry(source.run_id, key)
    record = products.entry(source.run_id, companion)
    evidence = products.load({"run_id": source.run_id, "artifact_id": companion})
    if (not evidence or evidence.artifact_type != kind or not evidence.payload
            or products.runs / source.run_id / record["path"] != path
            or item["sha256"] != source.sha256 or item["step"] != record["step"]
            or not item["inputs"] or evidence.inputs != (*item["inputs"], key)):
        raise ValueError("invalid dataset companion")
    proof = evidence.payload
    if kind == "workflow_capability_metadata":
        if (proof["data_sha256"] != source.sha256 or proof["operation_id"] != step.operation_id
                or proof["source"]["artifact_id"] != item["inputs"][0]
                or proof["source"]["sha256"] != products.entry(source.run_id, item["inputs"][0])["sha256"]):
            raise ValueError("invalid capability receipt")
    elif item["step"] == "workflow.derive_numeric":
        if (proof["workflow_step_fingerprint"] != step.fingerprint or proof["result"]["path"] != item["path"]
                or proof["source"]["artifact_id"] != item["inputs"][0]):
            raise ValueError("invalid derivation receipt")
    elif path.name == "recipe.json" and proof["result"] != {"artifact_id": key, "path": item["path"]}:
        raise ValueError("invalid recipe output")
    return companion


def dataset_result(path, run_id, node, artifact_ids, digest, fingerprint, counts, *, kind="derived_data", **payload):
    binding = {"schema_version": _PRODUCED_DATASET_SCHEMA, "run_id": run_id, "node_ref": node,
               "artifact_id": artifact_ids[0], "content_sha256": digest, "dataset_kind": kind,
               "result_fingerprint": fingerprint}
    if "result" in payload:
        payload["result"] = {**payload["result"], "produced_dataset": binding}
    return WorkflowStepResult(artifact_ids=artifact_ids, row_counts=counts, result_fingerprint=fingerprint,
                              product_sha256=_dataset_digest(path, binding, artifact_ids[1]), payload={**payload, "produced_dataset": binding})


def check_types(context, reviewed):
    from ...data_operations.source_cache import same_table

    generation = context["generation"]
    if (schema_snapshot(generation[2])[0] != reviewed
            or not same_table(generation, context["source_sha256"], recheck_metadata=True)):
        raise WorkflowExecutionError("The workflow input or its column types changed.")


def verify_produced(root, run, step, receipt, products):
    from ..research_history import registered_workflow_context

    data = receipt.produced_dataset
    _require_binding_shape(step, step.step_id, data, run, producer=True)
    try:
        context = registered_workflow_context(root, data)
        source = context.source
        if (step.operation_id not in registry.STEP_PRODUCES_DATASET
                or source.artifact_id != data["artifact_id"] or source.sha256 != data["content_sha256"]
                or receipt.result_fingerprint != data.get("result_fingerprint")):
            raise ValueError("inconsistent dataset receipt")
        companion = _verify_companion(products, source, receipt, step)
        generation = source.verify()
        digest = receipt.product_sha256
        if digest is None:
            node = context.graph.nodes[source.node_ref]
            if generation[3] and (step.operation_id == "statistical.derive_numeric" or source.path.suffix == ".parquet"):
                raise WorkflowExecutionError("The published dataset column types changed.")
            for info in node.annotations:
                if info.get("type") == "data_operation":
                    from ...canonical import load_request_json
                    from ...data_operations.frames import read_column_names, schema_fingerprint

                    _, raw = schema_snapshot(source.schema_sidecar, include_bytes=True)
                    columns = read_column_names(source.path)
                    types = load_request_json(raw)["dtypes"]
                    if (set(types) != set(columns) or schema_fingerprint(((name, types[name]) for name in columns),
                            receipt.row_counts["output"]) != info.get("schema_fingerprint")):
                        raise WorkflowExecutionError("The published dataset column types changed.")
            digest = _dataset_digest(source.path, data, companion)
        check_dataset(generation, data, digest, companion)
        return digest
    except (OSError, KeyError, TypeError, ValueError) as exc:
        raise WorkflowExecutionError("The completed dataset no longer matches the published result.") from exc


def check_dataset(generation, binding, digest, companion):
    path, _, schema, _ = generation
    if _dataset_digest(path, binding, companion) != digest or source_generation(path, schema) != generation:
        raise WorkflowExecutionError("The published dataset or its column types changed.")


def _apply_numeric_recipes(
    frame: pd.DataFrame,
    recipes: list[Mapping[str, Any]] | tuple[Mapping[str, Any], ...],
) -> tuple[pd.DataFrame, list[dict[str, Any]]]:
    """Apply the closed transform vocabulary to a copy of a source frame.

    Contract validation owns recipe shape; runtime validation owns actual data
    domain checks.  In particular, a log is never silently evaluated on zero,
    negative, or non-numeric values, and arithmetic cannot produce infinities.
    """

    derived = frame.copy()
    summaries: list[dict[str, Any]] = []
    for recipe in recipes:
        operator = str(recipe["operator"])
        inputs = [str(column) for column in recipe["input_columns"]]
        output_name = str(recipe["output_name"])
        if output_name in derived.columns:
            raise WorkflowExecutionError(
                f"numeric derivation output already exists: {output_name}"
            )
        missing = [column for column in inputs if column not in derived.columns]
        if missing:
            raise WorkflowExecutionError(
                "numeric derivation source column is unavailable: " + ", ".join(missing)
            )
        numeric_inputs: list[pd.Series] = []
        for column in inputs:
            original = derived[column]
            converted = pd.to_numeric(original, errors="coerce")
            if bool((original.notna() & converted.isna()).any()):
                raise WorkflowExecutionError(
                    f"numeric derivation input is not numeric: {column}"
                )
            numeric_inputs.append(converted.astype(float))
        if operator == "natural_log":
            value = numeric_inputs[0]
            if bool((value.dropna() <= 0).any()):
                raise WorkflowExecutionError(
                    f"natural_log requires strictly positive values: {inputs[0]}"
                )
            result = np.log(value)
        elif operator == "multiply":
            result = numeric_inputs[0] * numeric_inputs[1]
        else:
            raise WorkflowExecutionError(f"numeric derivation operator is unsupported: {operator}")
        finite = result.notna()
        if bool((~np.isfinite(result[finite])).any()):
            raise WorkflowExecutionError(
                f"numeric derivation produced non-finite values: {output_name}"
            )
        derived[output_name] = result
        summaries.append(
            {
                "operator": operator,
                "input_columns": inputs,
                "output_name": output_name,
                "nonmissing_count": int(finite.sum()),
                "missing_count": int(result.isna().sum()),
            }
        )
    return derived, summaries


def _upstream_numeric_steps(
    draft: WorkflowDraft,
    step_id: str,
    dependency_graph: Mapping[str, tuple[str, ...]],
) -> tuple[Any, ...]:
    """Return declared numeric ancestors in compiled topological order."""

    seen: set[str] = set()

    def visit(current: str) -> None:
        for dependency in dependency_graph.get(current, ()):
            if dependency in seen:
                continue
            seen.add(dependency)
            visit(dependency)

    visit(step_id)
    return tuple(
        item
        for item in draft.steps
        if item.step_id in seen and item.operation_id in registry.STEP_REPLAYABLE_BY_RECIPE
    )


def _workflow_input_frame(
    source_frame: pd.DataFrame,
    draft: WorkflowDraft,
    step: Any,
    dependency_graph: Mapping[str, tuple[str, ...]],
    lineage: dict[str, Any],
    root: Path,
) -> pd.DataFrame:
    """Use a committed table as-is or replay its declared ancestors exactly once."""
    if "source" in step.spec:
        context, frame = resolve_statistical_source(
            root, source_run_id=lineage["run_id"], source_node_id=lineage["node_ref"],
            source_artifact_id=lineage["artifact_id"], pin=True)
        if context["source_sha256"] != lineage["sha256"]:
            raise WorkflowExecutionError(
                f"workflow step {step.step_id} source {step.spec['source']['from_step']} resolved to different "
                "content than the completed step published")
        if lineage.get("product_sha256") is not None:
            check_dataset(context["generation"], lineage["produced_dataset"], lineage["product_sha256"],
                          lineage["companion"])
        lineage["generation"] = context["generation"]
        return frame
    frame = source_frame
    for transform in _upstream_numeric_steps(draft, str(step.step_id), dependency_graph):
        recipes = transform.spec["recipes"]
        frame, _ = _apply_numeric_recipes(frame, recipes)
        lineage.setdefault("recipes", []).extend(recipes)
    return frame


def _require_binding_shape(
    step: Any, from_step: str, produced: Mapping[str, Any], workflow_run_id: str, *, producer=False
) -> None:
    """Check persisted identity for publication and the accepted role at each consumer."""
    version = produced.get("schema_version")
    if version != _PRODUCED_DATASET_SCHEMA:
        raise WorkflowExecutionError(
            f"workflow step {step.step_id} source {from_step} published a "
            f"{version!r} binding, but this runtime reads {_PRODUCED_DATASET_SCHEMA!r}"
        )
    missing = [field for field in _PRODUCED_DATASET_FIELDS if not produced.get(field)]
    if missing:
        raise WorkflowExecutionError(
            f"workflow step {step.step_id} source {from_step} published an incomplete "
            "binding, missing: " + ", ".join(missing)
        )
    if str(produced["run_id"]) != workflow_run_id:
        raise WorkflowExecutionError(
            f"workflow step {step.step_id} source {from_step} published a binding on "
            f"run {produced['run_id']}, but this workflow runs on run "
            f"{workflow_run_id}; consuming it would give this step a parent node "
            "that the mutated graph does not contain"
        )
    if producer:
        return
    contract = registry.WORKFLOW_STEP_SPEC_CONTRACTS.get(step.operation_id)
    accepted_roles = contract.accepted_dataset_kinds if contract is not None else ()
    if accepted_roles:
        dataset_kind = produced.get("dataset_kind")
        if not isinstance(dataset_kind, str) or not dataset_kind:
            raise WorkflowExecutionError(
                f"workflow step {step.step_id} source {from_step} published an incomplete binding, missing: dataset_kind"
            )
        if dataset_kind not in accepted_roles:
            raise WorkflowExecutionError(
                f"workflow step {step.step_id} source {from_step} published dataset role "
                f"{dataset_kind!r}; accepted roles: " + ", ".join(accepted_roles)
            )


def _committed_source_binding(
    step: Any,
    previous: Mapping[str, WorkflowStepResult],
    workflow_run_id: str,
) -> Mapping[str, Any]:
    """Return the validated binding a step committed to consuming.

    One resolution shared by the two halves that must agree: the frame a step
    computes from, and the lineage it then claims. Resolving them separately is
    how a step ends up correctly consuming an upstream dataset while reporting
    the original table as its parent.
    """

    commitment = step.spec["source"]
    from_step = str(commitment["from_step"])
    upstream = previous.get(from_step)
    if upstream is None:
        raise WorkflowExecutionError(
            f"workflow step {step.step_id} source {from_step} has not completed"
        )
    produced = upstream.payload.get(str(commitment["output"]))
    if not isinstance(produced, Mapping):
        if upstream.restored_from_state:
            raise WorkflowExecutionError(
                f"workflow step {step.step_id} source {from_step} completed in an "
                f"earlier pass, but its {commitment['output']!r} binding did not "
                "survive into the persisted workflow state. Two things can cause "
                "this and they need different fixes: the state record was written "
                "before bindings were persisted, in which case re-running the plan "
                "from the start resolves it; or the producing step completes "
                "without publishing the binding, in which case a re-run fails the "
                "same way and the producer is what to fix"
            )
        raise WorkflowExecutionError(
            f"workflow step {step.step_id} source {from_step} published no "
            f"{commitment['output']!r} binding"
        )
    _require_binding_shape(step, from_step, produced, workflow_run_id)
    return produced


def _lineage_source(
    draft: WorkflowDraft,
    step: Any,
    source_context: Mapping[str, Any],
    previous: Mapping[str, WorkflowStepResult],
) -> dict[str, Any]:
    """Bind the declared producer once for the reader and every publisher."""
    if "source" not in step.spec:
        return {"run_id": str(draft.target["run_id"]), "artifact_id": str(draft.target["artifact_id"]),
                "node_ref": str(draft.target["node_ref"]), "sha256": str(source_context["source_sha256"]),
                "generation": source_context.get("generation")}
    produced = _committed_source_binding(step, previous, str(draft.target["run_id"]))
    producer = previous[step.spec["source"]["from_step"]]
    return {"run_id": str(produced["run_id"]), "artifact_id": str(produced["artifact_id"]),
            "node_ref": str(produced["node_ref"]), "sha256": str(produced["content_sha256"]),
            "produced_dataset": produced, "product_sha256": producer.product_sha256,
            "companion": _dataset_companion(producer.artifact_ids, produced["artifact_id"])
            if producer.product_sha256 is not None else None}

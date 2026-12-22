"""Datasets service for workflow execution."""

from __future__ import annotations
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping
import pandas as pd
from ...artifacts import durable_file, read_json, write_json
from ...graph_model import BranchRef, Edge, Graph, Node, NodeKind, Stage, Trust
from ...graph_store import GraphStore
from ...statistical_exploration import (
    ExplorationSpec,
    exploration_fingerprint,
    persist_exploration,
)
from ..workflow import WorkflowDraft, WorkflowExecutionError, WorkflowStepResult
from .artifacts import register_workflow_artifact
from .inputs import _apply_numeric_recipes, dataset_result
from .constants import _NUMERIC_DERIVATION_SCHEMA


def _publish_dataset(path: Path, frame: pd.DataFrame, conflict: str) -> None:
    try:
        with durable_file(path, binary=True, require_identical=True) as stream:
            if path.suffix == ".csv":
                frame.to_csv(stream, index=False, encoding="utf-8")
            elif path.suffix == ".parquet":
                frame.to_parquet(stream, index=False)
            else:
                raise WorkflowExecutionError(f"Unsupported dataset format {path.suffix}")
    except FileExistsError as exc:
        raise WorkflowExecutionError(conflict) from exc


def _persist_numeric_derivation(
    *,
    root: Path,
    draft: WorkflowDraft,
    lineage: Mapping[str, str],
    frame: pd.DataFrame,
    step: Any,
) -> WorkflowStepResult:
    """Persist a derived dataset + recipe and add one visible graph child."""

    derived, summaries = _apply_numeric_recipes(frame, step.spec["recipes"])
    source_run_id = str(draft.target["run_id"])
    run_root = root / "runs" / source_run_id
    result_fingerprint = str(step.fingerprint)
    fingerprint = result_fingerprint.replace(":", "_")
    relative_dir = Path("derived") / "workflow_numeric" / fingerprint
    data_rel = (relative_dir / "data.csv").as_posix()
    recipe_rel = (relative_dir / "recipe.json").as_posix()
    data_path = run_root / data_rel
    recipe_path = run_root / recipe_rel
    data_path.parent.mkdir(parents=True, exist_ok=True)
    recipe = {
        "schema_version": _NUMERIC_DERIVATION_SCHEMA,
        "workflow_id": draft.workflow_id,
        "workflow_step_id": str(step.step_id),
        "workflow_step_fingerprint": result_fingerprint,
        "source": {
            "artifact_id": lineage["artifact_id"],
            "sha256": lineage["sha256"],
        },
        "recipes": [dict(recipe) for recipe in step.spec["recipes"]],
        "result": {"path": data_rel, "output_columns": summaries},
    }
    if recipe_path.exists():
        planless = lambda value: {k: v for k, v in value.items() if k not in {"workflow_id", "workflow_step_id"}}
        if planless(read_json(recipe_path)) != planless(recipe):
            raise WorkflowExecutionError("numeric derivation recipe path is occupied")
    else:
        write_json(recipe_path, recipe)
    _publish_dataset(data_path, derived, "numeric derivation data path is occupied")
    data_artifact_id = f"workflow_derived_numeric_{str(fingerprint)[:24]}"
    recipe_artifact_id = f"workflow_derived_numeric_recipe_{str(fingerprint)[:24]}"
    data_sha256 = register_workflow_artifact(
        run_root,
        artifact_id=data_artifact_id,
        path=data_path,
        artifact_type="derived_data",
        step="workflow.derive_numeric",
        inputs=[lineage["artifact_id"]], lineage=lineage, companion=(recipe_artifact_id, recipe_path, "metadata"),
    )
    child_node_id = f"data-derive-numeric:{str(fingerprint)[:24]}"
    branch_id = f"workflow-numeric:{str(fingerprint)[:20]}"
    source_node_id = lineage["node_ref"]

    def add_child(graph: Graph) -> Graph:
        if child_node_id in graph.nodes:
            return graph
        child = Node(
            id=child_node_id,
            kind=NodeKind.DATASET_STAGE,
            display_label="Derived numeric columns",
            created_at=datetime.now(timezone.utc).isoformat(),
            parent_stage_id=source_node_id,
            branch_id=branch_id,
            trust=Trust.OK,
            payload_ref=data_rel,
            summary=(
                f"{len(summaries)} declared numeric transform(s); "
                f"{len(derived)} rows"
            ),
            annotations=(
                {
                    "type": "workflow_numeric_derivation",
                    "workflow_id": draft.workflow_id,
                    "workflow_step_id": str(step.step_id),
                    "recipe_path": recipe_rel,
                },
            ),
            stage=Stage.TRANSFORM,
        )
        return Graph(
            schema_version=graph.schema_version,
            run_id=graph.run_id,
            nodes={**graph.nodes, child_node_id: child},
            edges={
                **graph.edges,
                f"edge:{child_node_id}": Edge(
                    id=f"edge:{child_node_id}",
                    source_id=source_node_id,
                    target_id=child_node_id,
                    op="workflow.derive_numeric",
                    params={"workflow_step_id": str(step.step_id)},
                ),
            },
            branches={
                **graph.branches,
                branch_id: BranchRef(
                    id=branch_id,
                    forked_from_node_id=source_node_id,
                    head_node_ids=(child_node_id,),
                ),
            },
            legacy=graph.legacy,
        )

    GraphStore(root / "runs").mutate(source_run_id, add_child)
    node_index_path = run_root / "node_index.json"
    if node_index_path.is_file():
        node_index = read_json(node_index_path)
        entry = {
            "node_hash": data_sha256,
            "producing_stage": "workflow.derive_numeric",
            "cas_ref": {"node_hash": data_sha256, "artifact": data_rel},
        }
        existing = node_index.get(child_node_id)
        if existing is not None and existing != entry:
            raise WorkflowExecutionError("numeric derivation node identity is not deterministic")
        if existing is None:
            write_json(node_index_path, {**node_index, child_node_id: entry})
    return dataset_result(
        data_path, source_run_id, child_node_id, [data_artifact_id, recipe_artifact_id], data_sha256, fingerprint,
        {item["output_name"]: item["nonmissing_count"] for item in summaries}, output_columns=summaries,
    )


def _exploration_spec(spec: Mapping[str, Any]) -> ExplorationSpec:
    from ...contracts.workflow.validation import workflow_explorations

    request, = workflow_explorations(spec)
    return request


def _persist_workflow_exploration(
    root: Path,
    draft: WorkflowDraft,
    lineage: Mapping[str, str],
    *,
    spec: ExplorationSpec,
    result: Mapping[str, Any],
    frame: pd.DataFrame,
) -> tuple[dict[str, Any], str]:
    """Include replayed columns when the owning artifact predates a transformation."""
    if recipes := lineage.get("recipes"):
        from dataclasses import replace

        spec = replace(spec, derived_definitions=(*recipes, *spec.derived_definitions))
    fingerprint = exploration_fingerprint(str(lineage["sha256"]), spec)
    record = persist_exploration(
        root,
        source_run_id=str(draft.target["run_id"]),
        source_node_id=str(lineage["node_ref"]),
        source_artifact_id=str(lineage["artifact_id"]),
        source_sha256=str(lineage["sha256"]),
        spec=spec,
        result=dict(result),
        fingerprint=fingerprint,
        source_frame=frame, generation=lineage.get("generation"), include_digest=True,
    )
    return record, record.pop("sha256")

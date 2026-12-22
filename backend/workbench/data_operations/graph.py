"""Committing an operation's output as a child node in the run's lineage graph."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from ..artifacts import register_artifact, read_json, sha256_file, write_json
from ..graph_model import BranchRef, Edge, Graph, Node, NodeKind, Stage, Trust
from .frames import _schema_sidecar_path
from .source_cache import SourceGeneration, dataset_graph, load_verified_frame, schema_snapshot, source_generation
from .specs import DataColumnCastPreview, DataColumnCastSpecV1, DataColumnCastValidationError, DataColumnsCastPreview, DataColumnsCastSpecV1, DataTransformPreview, DataTransformSpecV1, FeatureRecipeOperationSpecV1, FeatureRecipePreview


def _batch_cast_label(spec: DataColumnsCastSpecV1) -> str:
    if len(spec.casts) == 1:
        item = spec.casts[0]
        return f"Cast {item.column} → {item.target_dtype}"
    return f"Cast {len(spec.casts)} columns"


def _commit_batch_graph_child(
    graph: Graph,
    *,
    spec: DataColumnsCastSpecV1,
    preview: DataColumnsCastPreview,
    artifact_rel: str,
    recipe_rel: str,
    child_node_id: str,
    execution_key: str,
    node_hash: str,
) -> Graph:
    branch_id = f"data-casts:{execution_key.removeprefix('exec_')[:20]}"
    columns_summary = ", ".join(f"{i.column}→{i.target_dtype}" for i in preview.items)
    child = Node(
        id=child_node_id,
        kind=NodeKind.DATASET_STAGE,
        display_label=_batch_cast_label(spec),
        created_at=datetime.now(timezone.utc).isoformat(),
        parent_stage_id=spec.source_node_id,
        branch_id=branch_id,
        trust=Trust.OK,
        payload_ref=artifact_rel,
        summary=(
            f"{len(spec.casts)} columns cast ({columns_summary}); "
            f"{preview.row_count} rows; downstream rerun required"
        ),
        annotations=(
            {
                "type": "data_operation",
                "operation_id": spec.operation_id,
                "execution_key": execution_key,
                "recipe_path": recipe_rel,
                "schema_fingerprint": preview.schema_fingerprint_after,
                "casts": [item.to_dict() for item in spec.casts],
            },
        ),
        stage=Stage.TRANSFORM,
        node_hash=node_hash,
    )
    nodes = dict(graph.nodes)
    nodes[child_node_id] = child
    nodes = _mark_downstream_invalidation(
        nodes,
        reason="data_columns_cast",
        source_node_id=spec.source_node_id,
        child_node_id=child_node_id,
    )
    edges = dict(graph.edges)
    edge_id = f"edge:{child_node_id}"
    edges[edge_id] = Edge(
        id=edge_id,
        source_id=spec.source_node_id,
        target_id=child_node_id,
        op=spec.operation_id,
        params={
            "casts": [item.to_dict() for item in spec.casts],
            "execution_key": execution_key,
            "schema_fingerprint_before": preview.schema_fingerprint_before,
            "schema_fingerprint_after": preview.schema_fingerprint_after,
        },
    )
    branches = dict(graph.branches)
    branches[branch_id] = BranchRef(
        id=branch_id,
        forked_from_node_id=spec.source_node_id,
        head_node_ids=(child_node_id,),
    )
    return Graph(
        schema_version=graph.schema_version,
        run_id=graph.run_id,
        nodes=nodes,
        edges=edges,
        branches=branches,
        legacy=graph.legacy,
    )


def node_artifact(records: list[dict[str, Any]], node: Any, node_id: str, artifact_id=None) -> dict[str, Any]:
    """The registered artifact a dataset node's payload is: by its payload path, or the one raw snapshot."""

    if not isinstance(records, list) or any(not isinstance(item, dict) for item in records):
        raise DataColumnCastValidationError("source artifact index is malformed")
    if node.payload_ref:
        candidates = [item for item in records if item.get("path") == node.payload_ref]
        if len(candidates) != 1:
            raise DataColumnCastValidationError("source node must resolve to exactly one registered artifact")
        return candidates[0]
    if node_id in {"stage:raw", "stage:source"}:
        raw_artifacts = [
            item
            for item in records
            if item.get("artifact_type") == "raw_data"
            and (artifact_id is None or item.get("artifact_id") == artifact_id)
            and str(item.get("path") or "").startswith("raw_snapshot/")
        ]
        if len(raw_artifacts) != 1:
            raise DataColumnCastValidationError(
                "raw source node does not resolve to exactly one raw artifact"
            )
        return raw_artifacts[0]
    raise DataColumnCastValidationError("source dataset node has no materialized artifact")


def locate_source(project_root, run_id, node_id, artifact_id=None):
    root = Path(project_root).expanduser().resolve()
    runs_root = root / "runs"
    run_root = runs_root / run_id
    if run_root.parent != runs_root or run_root.resolve() != run_root or run_id != run_root.name:
        raise DataColumnCastValidationError("source run is outside project runs")
    if not run_root.is_dir():
        raise DataColumnCastValidationError("source run was not found")
    graph = dataset_graph(run_root)
    node, artifact, source_path, _ = registered_dataset(run_root, graph, node_id, artifact_id)
    return run_root, graph, node, artifact, source_path


def registered_dataset(run_root, graph, node_id, artifact_id=None, *, index=None):
    """Resolve one owned stage, immutable artifact address and the metadata that proved it."""
    from ..services.pinned_run_directory import PinnedRunError
    from ..services.server_run_artifacts import read_workflow_index

    try:
        node = graph.nodes[node_id]
    except KeyError as exc:
        raise DataColumnCastValidationError("source graph node was not found") from exc
    if graph.run_id != run_root.name or node.id != node_id:
        raise DataColumnCastValidationError("source graph or node identity does not match the request")
    if node.kind != NodeKind.DATASET_STAGE:
        raise DataColumnCastValidationError("source node must be a dataset_stage node")
    try:
        if index is None:
            records = read_workflow_index(run_root).get("artifacts", [])
        elif index.root == run_root and artifact_id and index.current():
            records = [index.entry(artifact_id)]
        else:
            raise DataColumnCastValidationError("source artifact index changed")
    except PinnedRunError as exc:
        raise DataColumnCastValidationError("source artifact index is invalid or linked") from exc
    artifact = node_artifact(records, node, node_id, artifact_id)
    registered = artifact.get("artifact_id")
    if (not isinstance(registered, str) or not registered or artifact_id is not None and registered != artifact_id
            or sum(item.get("artifact_id") == registered for item in records) != 1):
        raise DataColumnCastValidationError("source artifact identity is missing, ambiguous or outside the node")
    relative = artifact.get("path")
    if not isinstance(relative, str) or not relative:
        raise DataColumnCastValidationError("source artifact has no path")
    source_path = run_root / relative
    if sum(item.get("path") == relative for item in records) != 1:
        raise DataColumnCastValidationError("source artifact path is ambiguous")
    if (Path(relative).is_absolute() or Path(relative).as_posix() != relative
            or source_path.resolve() != source_path or _schema_sidecar_path(source_path).is_symlink()):
        raise DataColumnCastValidationError("source artifact escapes run root or uses a link")
    if not source_path.is_file():
        raise DataColumnCastValidationError("source artifact file is missing")
    return node, artifact, source_path, records


def _resolve_source(project_root, spec):
    resolved = locate_source(project_root, spec.source_run_id, spec.source_node_id, spec.source_artifact_id)
    expected = resolved[3].get("sha256")
    if expected and expected != sha256_file(resolved[4]):
        raise DataColumnCastValidationError("source artifact fingerprint changed")
    return resolved


@dataclass(frozen=True)
class VerifiedInput:
    address: tuple[Path | str, str, str, str]
    generation: SourceGeneration
    digest: str
    schema_digest: str | None

    def current(self):
        root, graph, node, artifact, path = locate_source(*self.address)
        registered = artifact.get("sha256")
        if ((registered and registered != self.digest)
                or self.generation != source_generation(path, _schema_sidecar_path(path))):
            raise DataColumnCastValidationError("source artifact fingerprint changed")
        return root, graph, node, artifact


def read_operation_source(project_root, spec, decode, *, secondary=False):
    """Verify and decode the same descriptor. Keep the binding, without keeping the decoded input."""
    address = ((project_root, spec.secondary_run_id, spec.secondary_node_id, spec.secondary_artifact_id)
               if secondary else (project_root, spec.source_run_id, spec.source_node_id, spec.source_artifact_id))
    _, graph, _, artifact, path = locate_source(*address)
    schema = _schema_sidecar_path(path)
    generation = source_generation(path, schema)
    digest, frame = load_verified_frame(path, schema, artifact.get("sha256"),
                                        lambda stream: decode(path, stream=stream), cached=False)
    schema_digest, _ = schema_snapshot(schema)
    if generation != source_generation(path, schema):
        raise DataColumnCastValidationError("source artifact fingerprint changed during read")
    return graph, VerifiedInput(address, generation, digest, schema_digest), frame


def preview_fingerprint(identity, primary: VerifiedInput, secondary: VerifiedInput | None = None) -> str:
    if primary.schema_digest:
        identity["source_schema_sha256"] = primary.schema_digest
    if secondary and secondary.schema_digest:
        identity["secondary_schema_sha256"] = secondary.schema_digest
    return hashlib.sha256(
        json.dumps(identity, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _ensure_registered_artifact(
    run_root: Path,
    *,
    artifact_id: str,
    path: Path,
    artifact_type: str,
    step: str,
    inputs: list[str],
) -> str:
    index_path = run_root / "artifacts_index.json"
    index = read_json(index_path)
    existing = [item for item in index.get("artifacts", []) if item.get("artifact_id") == artifact_id]
    if existing:
        if len(existing) != 1 or existing[0].get("sha256") != sha256_file(path):
            raise DataColumnCastValidationError("artifact binding is not deterministic")
        return existing[0]["sha256"]
    return register_artifact(run_root, artifact_id, path, artifact_type, step, inputs).sha256


def _ensure_node_index_entry(
    run_root: Path,
    *,
    child_node_id: str,
    node_hash: str,
    artifact_rel: str,
    producing_stage: str = "data.column.cast",
    create_if_missing: bool = False,
) -> None:
    """Give the derived child node a Merkle identity in node_index.json.

    The derived artifact's content hash is the child's natural identity (same
    convention as stage:raw using the upload hash). Legacy runs without a
    node_index stay opaque unless the operation explicitly opts into creating a
    child-only index. New typed data-management operations use that opt-in so
    their graph nodes remain addressable even when the source run predates the
    incremental lineage index.
    """

    from ..lineage.node_index import NODE_INDEX_FILENAME

    index_path = run_root / NODE_INDEX_FILENAME
    if not index_path.is_file():
        if not create_if_missing:
            return
        index = {}
    else:
        index = read_json(index_path)
    entry = {
        "node_hash": node_hash,
        "producing_stage": producing_stage,
        "cas_ref": {"node_hash": node_hash, "artifact": artifact_rel},
    }
    existing = index.get(child_node_id)
    if existing == entry:
        return
    if existing is not None:
        raise DataColumnCastValidationError("node index entry is not deterministic")
    index[child_node_id] = entry
    write_json(index_path, index)


def _mark_downstream_invalidation(
    nodes: dict[str, Node],
    *,
    reason: str,
    source_node_id: str,
    child_node_id: str,
) -> dict[str, Node]:
    """Flag every model node as needing a rerun after an upstream data operation.

    Shared by every data operation that derives a new dataset child, so a new
    operation cannot silently forget to invalidate what it invalidated.
    """

    updated = dict(nodes)
    for node_id, node in tuple(updated.items()):
        if node_id == child_node_id or node.kind != NodeKind.MODEL:
            continue
        annotations = tuple(node.annotations) + (
            {
                "type": "downstream_invalidation",
                "reason": reason,
                "source_node_id": source_node_id,
                "child_node_id": child_node_id,
                "rerun_required": True,
            },
        )
        updated[node_id] = Node(
            id=node.id,
            kind=node.kind,
            display_label=node.display_label,
            created_at=node.created_at,
            parent_stage_id=node.parent_stage_id,
            branch_id=node.branch_id,
            trust=Trust.CAUTION,
            trust_reason="data source changed; rerun required",
            archived=node.archived,
            payload_ref=node.payload_ref,
            decision_points=node.decision_points,
            summary=node.summary,
            annotations=annotations,
            stage=node.stage,
        )
    return updated


def _graph_store_for(run_root: Path):
    from ..graph_store import GraphStore

    return GraphStore(run_root.parent)


def _commit_graph_child(
    graph: Graph,
    *,
    spec: DataColumnCastSpecV1,
    preview: DataColumnCastPreview,
    artifact_rel: str,
    recipe_rel: str,
    child_node_id: str,
    execution_key: str,
    node_hash: str,
) -> Graph:
    branch_id = f"data-cast:{execution_key.removeprefix('exec_')[:20]}"
    child = Node(
        id=child_node_id,
        kind=NodeKind.DATASET_STAGE,
        display_label=f"Cast {spec.column} → {spec.target_dtype}",
        created_at=datetime.now(timezone.utc).isoformat(),
        parent_stage_id=spec.source_node_id,
        branch_id=branch_id,
        trust=Trust.OK,
        payload_ref=artifact_rel,
        summary=(
            f"{spec.column}: {preview.before_dtype} → {preview.after_dtype}; "
            f"{preview.row_count} rows; downstream rerun required"
        ),
        annotations=(
            {
                "type": "data_operation",
                "operation_id": spec.operation_id,
                "execution_key": execution_key,
                "recipe_path": recipe_rel,
                "schema_fingerprint": preview.schema_fingerprint_after,
            },
        ),
        stage=Stage.TRANSFORM,
        node_hash=node_hash,
    )
    nodes = dict(graph.nodes)
    nodes[child_node_id] = child
    nodes = _mark_downstream_invalidation(
        nodes,
        reason="data_column_cast",
        source_node_id=spec.source_node_id,
        child_node_id=child_node_id,
    )
    edges = dict(graph.edges)
    edge_id = f"edge:{child_node_id}"
    edges[edge_id] = Edge(
        id=edge_id,
        source_id=spec.source_node_id,
        target_id=child_node_id,
        op=spec.operation_id,
        params={
            "column": spec.column,
            "target_dtype": spec.target_dtype,
            "execution_key": execution_key,
            "schema_fingerprint_before": preview.schema_fingerprint_before,
            "schema_fingerprint_after": preview.schema_fingerprint_after,
        },
    )
    branches = dict(graph.branches)
    branches[branch_id] = BranchRef(
        id=branch_id,
        forked_from_node_id=spec.source_node_id,
        head_node_ids=(child_node_id,),
    )
    return Graph(
        schema_version=graph.schema_version,
        run_id=graph.run_id,
        nodes=nodes,
        edges=edges,
        branches=branches,
        legacy=graph.legacy,
    )


def _commit_feature_recipe_graph_child(
    graph: Graph,
    *,
    spec: FeatureRecipeOperationSpecV1,
    preview: FeatureRecipePreview,
    artifact_rel: str,
    recipe_rel: str,
    child_node_id: str,
    execution_key: str,
    node_hash: str,
) -> Graph:
    branch_id = f"feature-recipe:{execution_key.removeprefix('exec_')[:20]}"
    child = Node(
        id=child_node_id,
        kind=NodeKind.DATASET_STAGE,
        display_label=f"Derived {spec.recipe.operation_id}",
        created_at=datetime.now(timezone.utc).isoformat(),
        parent_stage_id=spec.source_node_id,
        branch_id=branch_id,
        trust=Trust.OK,
        payload_ref=artifact_rel,
        summary=(
            f"{spec.recipe.operation_id} → {', '.join(spec.recipe.outputs)}; "
            f"{preview.row_count} rows; downstream rerun required"
        ),
        annotations=(
            {
                "type": "data_operation",
                "operation_id": spec.recipe.operation_id,
                "execution_key": execution_key,
                "recipe_path": recipe_rel,
                "schema_fingerprint": preview.schema_fingerprint_after,
                "typed_payload": spec.recipe.to_dict(),
            },
        ),
        stage=Stage.TRANSFORM,
        node_hash=node_hash,
    )
    nodes = _mark_downstream_invalidation(
        {**graph.nodes, child_node_id: child},
        reason="feature_recipe",
        source_node_id=spec.source_node_id,
        child_node_id=child_node_id,
    )
    edges = dict(graph.edges)
    edge_id = f"edge:{child_node_id}"
    edges[edge_id] = Edge(
        id=edge_id,
        source_id=spec.source_node_id,
        target_id=child_node_id,
        op=spec.operation_id,
        params={
            "recipe_operation_id": spec.recipe.operation_id,
            "recipe_id": spec.recipe.recipe_id,
            "execution_key": execution_key,
            "schema_fingerprint_before": preview.schema_fingerprint_before,
            "schema_fingerprint_after": preview.schema_fingerprint_after,
        },
    )
    branches = dict(graph.branches)
    branches[branch_id] = BranchRef(
        id=branch_id,
        forked_from_node_id=spec.source_node_id,
        head_node_ids=(child_node_id,),
    )
    return Graph(
        schema_version=graph.schema_version,
        run_id=graph.run_id,
        nodes=nodes,
        edges=edges,
        branches=branches,
        legacy=graph.legacy,
    )


def _commit_data_transform_graph_child(
    graph: Graph,
    *,
    spec: DataTransformSpecV1,
    preview: DataTransformPreview,
    artifact_rel: str,
    recipe_rel: str,
    child_node_id: str,
    execution_key: str,
    node_hash: str,
    secondary_graph: Graph | None = None,
    secondary_node: Node | None = None,
) -> Graph:
    branch_id = f"data-{spec.operation}:{execution_key.removeprefix('exec_')[:20]}"
    child = Node(
        id=child_node_id,
        kind=NodeKind.DATASET_STAGE,
        display_label=f"{spec.operation.title()} data",
        created_at=datetime.now(timezone.utc).isoformat(),
        parent_stage_id=spec.source_node_id,
        branch_id=branch_id,
        trust=Trust.OK,
        payload_ref=artifact_rel,
        summary=(
            f"{spec.operation}: {preview.row_count_before} → {preview.row_count_after} rows; "
            "downstream rerun required" + (f". {preview.reason}" if preview.reason else "")
        ),
        annotations=(
            {
                "type": "data_operation",
                "operation_id": f"data.{spec.operation}",
                "execution_key": execution_key,
                "recipe_path": recipe_rel,
                "schema_fingerprint": preview.schema_fingerprint_after,
                **({"impact": preview.impact} if preview.impact else {}),
                "typed_payload": spec.to_dict(),
            },
        ),
        stage=Stage.TRANSFORM,
        node_hash=node_hash,
    )
    nodes = {**graph.nodes, child_node_id: child}
    secondary_id: str | None = None
    if spec.secondary_node_id and spec.secondary_run_id:
        if spec.secondary_run_id == graph.run_id and spec.secondary_node_id in nodes:
            secondary_id = spec.secondary_node_id
        else:
            if secondary_graph is None or secondary_node is None:
                raise DataColumnCastValidationError(
                    "merge/append secondary graph projection is unavailable"
                )
            secondary_id = f"{spec.secondary_run_id}:{spec.secondary_node_id}"
            nodes.setdefault(
                secondary_id,
                Node(
                    id=secondary_id,
                    kind=secondary_node.kind,
                    display_label=secondary_node.display_label,
                    created_at=secondary_node.created_at,
                    parent_stage_id=None,
                    branch_id=f"external:{spec.secondary_run_id}",
                    trust=secondary_node.trust,
                    trust_reason=secondary_node.trust_reason,
                    archived=secondary_node.archived,
                    payload_ref=None,
                    summary=(
                        f"External input from run {spec.secondary_run_id}; "
                        f"artifact {spec.secondary_artifact_id}"
                    ),
                    annotations=(
                        {
                            "type": "external_input",
                            "external_run_id": spec.secondary_run_id,
                            "external_node_id": spec.secondary_node_id,
                            "external_artifact_id": spec.secondary_artifact_id,
                            "external_payload_ref": secondary_node.payload_ref,
                        },
                    ),
                    stage=secondary_node.stage,
                    node_hash=secondary_node.node_hash,
                ),
            )
    nodes = _mark_downstream_invalidation(
        nodes,
        reason=f"data_{spec.operation}",
        source_node_id=spec.source_node_id,
        child_node_id=child_node_id,
    )
    edges = dict(graph.edges)
    edge_id = f"edge:{child_node_id}"
    edges[edge_id] = Edge(
        id=edge_id,
        source_id=spec.source_node_id,
        target_id=child_node_id,
        op=f"data.{spec.operation}",
        params={"execution_key": execution_key, "parameters": dict(spec.parameters)},
    )
    if secondary_id is not None:
        edges[f"edge:{child_node_id}:secondary"] = Edge(
            id=f"edge:{child_node_id}:secondary",
            source_id=secondary_id,
            target_id=child_node_id,
            op=f"data.{spec.operation}",
            params={
                "role": "secondary_input",
                "execution_key": execution_key,
                "run_id": spec.secondary_run_id,
                "node_id": spec.secondary_node_id,
                "artifact_id": spec.secondary_artifact_id,
            },
        )
    branches = dict(graph.branches)
    branches[branch_id] = BranchRef(branch_id, spec.source_node_id, (child_node_id,))
    return Graph(
        schema_version=graph.schema_version,
        run_id=graph.run_id,
        nodes=nodes,
        edges=edges,
        branches=branches,
        legacy=graph.legacy,
    )

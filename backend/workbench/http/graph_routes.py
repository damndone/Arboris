"""Lineage-graph read routes.

``GET /graph`` (project forest) · ``GET /runs/{id}/graph`` (per-run graph or
head-set family view). Also owns the response-time editable-node annotation
(never persisted to graph.json).

Extracted from ``api.py`` in v1.6.10 (D1 decomposition, Phase 4).
"""
from __future__ import annotations


from functools import partial

from fastapi import APIRouter
from pydantic import BaseModel, ConfigDict

from .. import flags
from ..api_errors import WorkbenchAPIError
from ..graph_store import GraphDeserializationError, GraphStore, graph_to_json
from ..lineage.family import scan_family
from ..lineage.headset import build_headset
from ..lineage.node_index import NODE_INDEX_FILENAME
from ..lineage.op_contract import RerunCatalog, resolve_operation_contract
from ..lineage.compare_nodes import CompareNodeError
from ..lineage.project_forest import build_project_forest
from ..services.run_lifecycle import read_run_manifest
from ..repository.run_repository import (
    _resolve_project_runs_dir,
    _resolve_run_root,
)
from ..services.compare_node_service import (
    create_compare_node,
    delete_compare_node,
    list_compare_nodes,
)
from ..services.draft_materialization import saved_schema_values
from .responses.graph import CompareNodeDeleted, CompareNodeList, CompareNodeView, ForestGraph, RunGraph
from .typed_routes import TypedAPIRoute

router = APIRouter(route_class=TypedAPIRoute)


def _annotate_editable_node(node: dict, manifest: dict, form: dict | None = None, *, catalog=None) -> None:
    """Guardrail #7: RESPONSE-TIME decoration only — never persisted to graph.json.
    If `form` is given (head-set view), backfill each control's current value from the
    run's run_inputs.form; otherwise keep capabilities defaults (legacy per-run shape)."""
    contract = resolve_operation_contract(stage=node.get("stage"), manifest=manifest, catalog=catalog)
    if contract is None:
        return
    node["editable"] = True
    node["op_type"] = contract.op_type
    node["schema_id"] = contract.schema_id
    if form:
        node["editable_schema"] = saved_schema_values(contract.editable_schema, form)
        node["editable_schema_source"] = "run_inputs"
    else:
        node["editable_schema"] = contract.editable_schema
        node["editable_schema_source"] = "capabilities"


def _annotate_editable_nodes(body: dict, manifest: dict) -> None:
    annotate = _graph_annotator()
    for node in body.get("nodes", {}).values():
        annotate(node, manifest)


def _graph_annotator():
    return partial(_annotate_editable_node, catalog=RerunCatalog())


@router.get("/graph")
def get_project_graph(project_root: str) -> ForestGraph:
    """v1.6.8 F1 — project-keyed forest (union of all family head-sets).

    A zero-run project returns an EMPTY forest so the canvas can render as the
    genesis starting point. Same body shape as the per-run headset view."""
    runs_root = _resolve_project_runs_dir(project_root)  # 404 PROJECT_NOT_FOUND
    return build_project_forest(runs_root, annotate=_graph_annotator())


@router.get("/runs/{run_id}/graph")
def get_run_graph(run_id: str, project_root: str, view: str | None = None) -> RunGraph | ForestGraph:
    runs_root = _resolve_project_runs_dir(project_root)
    run_root = _resolve_run_root(project_root, run_id)  # 404 if run dir missing
    store = GraphStore(runs_root=runs_root)
    try:
        graph = store.read(run_id)
    except GraphDeserializationError as exc:
        raise WorkbenchAPIError(
            status_code=422,
            code="GRAPH_CORRUPT",
            message=f"graph.json for run {run_id} is corrupt or unreadable: {exc}",
            details={"run_id": run_id},
        ) from exc

    # 2B.2 — head-set family view (flag- or query-gated, non-breaking by default).
    headset_requested = view == "headset" or flags.graph_headset()
    target_legacy = not (run_root / NODE_INDEX_FILENAME).is_file()
    if headset_requested and not target_legacy:
        family = scan_family(runs_root, run_id)
        body = build_headset(runs_root, family, annotate=_graph_annotator())
        return body

    body = graph_to_json(graph)
    try:
        _annotate_editable_nodes(body, read_run_manifest(run_root))
    except Exception:
        pass  # legacy / manifest-less runs stay non-editable (defensive)
    if headset_requested and target_legacy:
        body["legacy"] = True  # R5: opaque/legacy head, degrade to per-run shape
    sources = {edge.source_id for edge in graph.edges.values()}
    body["stats"] = {
        "node_count": len(graph.nodes),
        "edge_count": len(graph.edges),
        "leaf_count": sum(1 for node_id in graph.nodes if node_id not in sources),
        "has_dp_count": sum(1 for node in graph.nodes.values() if node.decision_points),
    }
    return body


class CompareEndpointRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str
    node_id: str


class CompareNodeCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    left: CompareEndpointRequest
    right: CompareEndpointRequest


@router.post("/compare-nodes")
def post_compare_node(project_root: str, body: CompareNodeCreateRequest) -> CompareNodeView:
    """Create (or reuse) the durable comparison joining two graph nodes."""

    runs_root = _resolve_project_runs_dir(project_root)
    try:
        record = create_compare_node(
            runs_root,
            left_run_id=body.left.run_id,
            left_node_id=body.left.node_id,
            right_run_id=body.right.run_id,
            right_node_id=body.right.node_id,
        )
    except CompareNodeError as exc:
        # The pack's own refusal reaches the client, so the UI can explain why
        # this particular pair cannot be compared rather than saying "failed".
        raise WorkbenchAPIError(
            status_code=422,
            code=exc.code,
            message=exc.message,
            details=exc.evidence,
        ) from exc
    return record.to_dict()


@router.get("/compare-nodes")
def get_compare_nodes(project_root: str) -> CompareNodeList:
    runs_root = _resolve_project_runs_dir(project_root)
    return {"compare_nodes": [record.to_dict() for record in list_compare_nodes(runs_root)]}


@router.delete("/compare-nodes/{compare_id}")
def remove_compare_node(compare_id: str, project_root: str) -> CompareNodeDeleted:
    runs_root = _resolve_project_runs_dir(project_root)
    if not delete_compare_node(runs_root, compare_id):
        raise WorkbenchAPIError(
            status_code=404,
            code="COMPARE_NODE_NOT_FOUND",
            message=f"no comparison node {compare_id}",
            details={"compare_id": compare_id},
        )
    return {"deleted": compare_id}

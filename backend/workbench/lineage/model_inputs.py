"""The dataset nodes a node reads, from the run's lineage edges."""

from __future__ import annotations

from pathlib import Path

from ..graph_model import NodeKind
from ..graph_store import GraphStore


def input_datasets(project_root: Path | str, run_id: str, node_id: str) -> tuple[NodeKind, list[str], list[str]] | None:
    """``(kind, inputs, datasets)``: the node's kind, the dataset nodes with an edge into it, and every dataset node.

    ``None`` when the run has no readable graph or the node is not in it.
    """

    graph = _read_graph(project_root, run_id)
    if graph is None or node_id not in graph.nodes:
        return None
    inputs, datasets = _sources(graph, {node_id})
    return graph.nodes[node_id].kind, inputs, datasets


def fitted_datasets(project_root: Path | str, run_id: str) -> tuple[list[str], list[str]]:
    """Return the fitted and available datasets from the same graph revision."""
    graph = _read_graph(project_root, run_id)
    if graph is None:
        return [], []
    models = {key for key, node in graph.nodes.items() if node.kind == NodeKind.MODEL}
    return _sources(graph, models)


def _read_graph(project_root, run_id):
    try:
        return GraphStore(Path(project_root) / "runs").read(run_id)
    except (FileNotFoundError, KeyError, OSError, TypeError, ValueError):
        return None


def _sources(graph, targets):
    datasets = {key for key, node in graph.nodes.items() if node.kind == NodeKind.DATASET_STAGE}
    inputs = {edge.source_id for edge in graph.edges.values()
              if edge.target_id in targets and edge.source_id in datasets} if targets else set()
    return sorted(inputs), sorted(datasets)

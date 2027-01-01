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


def same_dataset_in(project_root: Path | str, run_id: str, node_id: str, other_run_id: str) -> str | None:
    """The dataset node of ``other_run_id`` whose registered file has the content of this node's.

    A node hash records how the data came about, so one dataset has another in the run of a plan step. ``None`` when
    either node has no registered content or the other run holds other data.
    """
    from ..data_operations.graph import locate_source

    def content(run, node):
        try:
            return locate_source(project_root, run, node)[3].get("sha256")
        except (KeyError, OSError, ValueError):
            return None

    digest = content(run_id, node_id)
    if not digest:
        return None
    held = [node for node in fitted_datasets(project_root, other_run_id)[1] if content(other_run_id, node) == digest]
    return node_id if node_id in held else held[0] if held else None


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

"""2B.2 — head-set graph response (the family union DAG).

Builds a cross-run lineage forest view from a `Family` (see `family.py`). Every run in
the family contributes its per-run graph (graph.json) + node↔hash bridge (node_index.json,
2A.7). Nodes are re-keyed by `node_hash` and the family is collapsed into a single union
DAG: shared-prefix nodes (same hash across runs) appear exactly once, divergence (e.g. a
re-estimated model) shows as sibling branches, and each member run contributes one `head`.

Decorate-only (v1.6.0 discipline): this is computed at response time from graph.json +
node_index.json and is NEVER written back. graph.json stays byte-identical, so golden holds.

Dedup key per node:
- node_hash::node_id when the node is in node_index.json (cacheable stage-output);
- for unindexed variables, the parent dataset's hash or the owning run scopes the key;
- other unindexed nodes keep their bare node_id, except dataset parents that need a run key.

Legacy degrade (R5): a run with no node_index.json (flag-off / pre-v1.6.1) has no node
identity. If the *target* run is legacy the caller returns the old per-run graph shape
with `legacy: true`; legacy *members* inside a new family are skipped from the union.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Optional

from ..artifacts import read_json
from ..graph_model import Node
from ..graph_store import GraphStore, graph_to_json
from ..contracts.model.presentation import sample_label
from .card_preview import build_card_previews
from .family import Family
from .node_index import read_node_index
from .rerun_provenance import run_rerun_from, settle_node_rerun_from

HEADSET_SCHEMA_VERSION = 4


def _read_manifest(runs_dir: Path, run_id: str) -> dict:
    try:
        return read_json(runs_dir / run_id / "run_manifest.json")
    except (FileNotFoundError, OSError, ValueError):
        return {}


# v1.6.11 A2 — dataset-aware Ask AI context. Serve-time decoration only (graph.json
# untouched, same philosophy as editable_schema): dataset nodes get an `artifacts`
# list with a compact schema/profile preview so the LLM can actually describe the
# data (rows/cols, dtypes, missingness) instead of disclosing an empty packet.
_PROFILE_CORRELATION_MAX_COLS = 12


def _dataset_artifacts(runs_dir: Path, run_id: str, node_id: str) -> list[dict] | None:
    if node_id in {"stage:raw", "stage:source"}:
        artifacts: list[dict] = []
        try:
            profile = read_json(runs_dir / run_id / "staged" / "data_profile.json")
        except (FileNotFoundError, OSError, ValueError):
            profile = None
        if profile is not None:
            preview: dict[str, Any] = {
                "row_count": profile.get("row_count"),
                "column_count": profile.get("column_count"),
                "columns": profile.get("columns"),
            }
            columns = profile.get("columns") or {}
            if len(columns) <= _PROFILE_CORRELATION_MAX_COLS and profile.get("correlations"):
                preview["correlations"] = profile["correlations"]
            artifacts.append({
                "name": "data_profile.json",
                "mime": "application/json",
                "summary": {
                    "row_count": profile.get("row_count"),
                    "column_count": profile.get("column_count"),
                },
                "preview": preview,
            })
        try:
            index = read_json(runs_dir / run_id / "artifacts_index.json")
        except (FileNotFoundError, OSError, ValueError):
            index = {}
        for record in index.get("artifacts", []):
            if not isinstance(record, dict) or record.get("artifact_type") != "statistical_exploration":
                continue
            artifact_id = record.get("artifact_id")
            if not isinstance(artifact_id, str):
                continue
            artifacts.append({
                "name": artifact_id,
                "artifact_id": artifact_id,
                "mime": "application/json",
                "sha256": record.get("sha256"),
                "summary": {"artifact_type": "statistical_exploration"},
            })
        return artifacts or None
    if node_id == "stage:cleaned":
        try:
            actions = read_json(runs_dir / run_id / "processed" / "cleaning_actions.json")
        except (FileNotFoundError, OSError, ValueError):
            return None
        return [{
            "name": "cleaning_actions.json",
            "mime": "application/json",
            "preview": actions,
        }]
    return None


# v1.6.11 C-2 — model-aware fact table / Ask AI context. Same serve-time
# decoration discipline: the model node gets a `stats` dict (fit metrics +
# n_observations + compact coefficient rows) read from diagnostic_summary.json,
# so the report fact table can cite R²/coefficients instead of an empty node.
_COEFFICIENT_ROW_KEYS = (
    "variable",
    "display_name",
    "estimate",
    "std_error",
    "p_value",
    "significance_label",
)


def _model_stats(runs_dir: Path, run_id: str, node_id: str) -> dict[str, Any] | None:
    if not node_id.startswith("model:"):
        return None
    try:
        summary = read_json(runs_dir / run_id / "diagnostic_summary.json")
    except (FileNotFoundError, OSError, ValueError):
        return None
    stats: dict[str, Any] = {}
    identity = summary.get("model_identity") or {}
    n_obs = identity.get("n_observations")
    if isinstance(n_obs, (int, float)) and n_obs:
        stats["n_observations"] = n_obs
    quality = summary.get("model_quality") or {}
    metrics = quality.get("metrics")
    if isinstance(metrics, dict):
        stats.update(
            {k: v for k, v in metrics.items() if isinstance(v, (int, float))}
        )
    rows = (summary.get("coefficients_summary") or {}).get("rows")
    coefficients = []
    for row in rows or []:
        if not isinstance(row, dict) or row.get("estimate") is None:
            continue
        coefficients.append({k: row.get(k) for k in _COEFFICIENT_ROW_KEYS})
    if coefficients:
        stats["coefficients"] = coefficients
    try:
        index = read_json(runs_dir / run_id / "artifacts_index.json")
    except (FileNotFoundError, OSError, ValueError):
        index = {}
    diagnostic_artifacts = []
    for record in index.get("artifacts", []):
        if not isinstance(record, dict) or record.get("artifact_type") != "figure":
            continue
        artifact_id = record.get("artifact_id")
        if not isinstance(artifact_id, str):
            continue
        if not (
            artifact_id in {"residuals_fitted", "qq_residuals", "coef_plot"}
            or artifact_id.startswith("residuals_vs_")
            or artifact_id.startswith("fitted_vs_")
        ):
            continue
        path = str(record.get("path") or "")
        mime = "image/png" if path.lower().endswith(".png") else "application/octet-stream"
        diagnostic_artifacts.append({
            "artifact_id": artifact_id,
            "mime": mime,
            "sha256": record.get("sha256"),
        })
    if diagnostic_artifacts:
        stats["diagnostic_artifacts"] = diagnostic_artifacts
    return stats or None


def forest_node_key(node_id: str, node_index: dict[str, dict]) -> str:
    """Cross-run dedup key. Two nodes merge iff they are the SAME node_id with the SAME
    node_hash — so the shared prefix (raw/cleaned/variables) collapses across reruns, a
    re-estimated model forks (same id, new hash → distinct), and distinct graph nodes that
    happen to share a stage-output hash (e.g. the cleaned dataset and its per-variable
    nodes) stay SEPARATE (different id → kept, so variables remain visible)."""
    entry = node_index.get(node_id)
    if entry and entry.get("node_hash"):
        return f"{entry['node_hash']}::{node_id}"
    return node_id


def _run_node_keys(
    run_id: str, graph_nodes: dict[str, dict], node_index: dict[str, dict],
) -> dict[str, str]:
    keys = {node_id: forest_node_key(node_id, node_index) for node_id in graph_nodes}
    for node_id, node in graph_nodes.items():
        if node["kind"] != "variable":
            continue
        parent = node.get("parent_stage_id")
        dataset_hash = None
        if graph_nodes.get(parent, {}).get("kind") == "dataset_stage":
            dataset_hash = (node_index.get(parent) or {}).get("node_hash")
            if not dataset_hash:
                keys[parent] = f"run:{run_id}::{parent}"
        if keys[node_id] == node_id:
            # Role-only and dropped columns may be missing from the index.
            # An indexed dataset proves the same identity as an indexed column
            # from that dataset. A column name alone does not.
            scope = dataset_hash or f"run:{run_id}"
            keys[node_id] = f"{scope}::{node_id}"
    return keys


def _family_run_ids(family: Family):
    members = [family.self_id, *family.ancestors, *family.descendants, *family.siblings]
    for run_id in dict.fromkeys(members):
        member = family.members.get(run_id)
        if member is not None and member.legacy:
            continue  # legacy member: no node identity, excluded from the union
        yield run_id


def read_node_identity(store: GraphStore, run_id: str, node_id: str) -> tuple[Node, dict]:
    """Retain only the selected node and the fields used by the shared forest key calculation."""
    nodes = store.read(run_id).nodes
    node = nodes.get(node_id)
    if node is None or node.id != node_id:
        raise ValueError("invalid_operation_target: op_node_id")
    return node, _identity_fields(nodes, (node_id,))


def _identity_fields(nodes, node_ids):
    fields = {}
    for node_id in node_ids:
        node = nodes.get(node_id)
        if node is None or node.id != node_id:
            continue
        fields[node_id] = {"kind": node.kind.value, "parent_stage_id": node.parent_stage_id}
        parent = nodes.get(node.parent_stage_id)
        if parent is not None:
            fields.setdefault(node.parent_stage_id, {"kind": parent.kind.value})
    return fields


def node_identity_headset(runs_dir: Path, family: Family, node_ids: tuple[str, ...],
                          owner_fields: dict | None = None, owner_index: dict | None = None) -> dict:
    """Resolve selected identities from one transient snapshot of each family member."""
    store = GraphStore(runs_root=runs_dir)
    nodes = {}
    heads = []
    for run_id in _family_run_ids(family):
        if run_id == family.self_id and owner_fields is not None:
            fields = owner_fields
        else:
            try:
                fields = _identity_fields(store.read(run_id).nodes, node_ids)
            except (ValueError, OSError):
                continue
        if not fields:
            continue
        if run_id == family.self_id:
            manifest = _read_manifest(runs_dir, run_id)
            heads.append({"run_id": run_id, "created_at": manifest.get("started_at") or manifest.get("created_at")})
        index = owner_index if run_id == family.self_id and owner_index is not None else read_node_index(runs_dir / run_id)
        keys = _run_node_keys(run_id, fields, index)
        for node_id in node_ids:
            if node_id not in fields or "parent_stage_id" not in fields[node_id]:
                continue
            key = keys[node_id]
            if key not in nodes:
                nodes[key] = {"id": node_id, "node_hash": (index.get(node_id) or {}).get("node_hash"), "runs": []}
            nodes[key]["runs"].append(run_id)
    return {"nodes": nodes, "heads": heads, "schema_version": HEADSET_SCHEMA_VERSION}


def build_headset(
    runs_dir: Path,
    family: Family,
    *,
    annotate: Optional[Callable[..., None]] = None,
    include_card_previews: bool = True,
) -> dict[str, Any]:
    """Build the head-set union DAG for `family`. `annotate` (optional) is applied to
    each NodeView as `annotate(view, manifest, form)` with the manifest + run_inputs.form
    of the run that produced it (editable decoration + 2B.4 value backfill)."""
    nodes: dict[str, dict] = {}
    # `graph.json` is immutable, but a later run can legitimately improve a
    # shared node's human-facing presentation (for example, a model label
    # corrected after its original result was cached).  Keep that presentation
    # in the serve-time projection rather than rewriting historical evidence.
    presentation_created_at: dict[str, str] = {}
    sample_labels = {}
    edges: list[dict] = []
    edge_seen: set[tuple[str, str]] = set()
    heads: list[dict] = []
    produced_markers: list[tuple[str, str, str]] = []
    # Node-level rerun_from records per forest key, from every run sharing it.
    node_provenance: dict[str, list[dict]] = {}

    store = GraphStore(runs_root=runs_dir)

    for run_id in _family_run_ids(family):
        try:
            graph = graph_to_json(store.read(run_id))
        except Exception:
            continue
        try:
            node_index = read_node_index(runs_dir / run_id)
        except ValueError:
            node_index = {}
        manifest = _read_manifest(runs_dir, run_id)
        try:
            inputs = read_json(runs_dir / run_id / "run_inputs.json")
        except (FileNotFoundError, OSError, ValueError):
            inputs = {}
        form = inputs.get("form") or {}

        # id -> dedup key for this run's nodes
        keymap = _run_node_keys(run_id, graph["nodes"], node_index)
        samples = {}
        card_previews = build_card_previews(
            runs_dir / run_id, graph, manifest, inputs,
            [nid for nid, key in keymap.items() if key not in nodes], samples=samples,
        ) if include_card_previews else {}
        # Only well-formed provenance is served (older runs also used the key
        # for dataset bridges and context-less Agent reruns).
        rerun_from = run_rerun_from(inputs)
        from_node = inputs.get("from_node")
        if (
            isinstance(rerun_from, dict)
            and isinstance(from_node, str)
            and rerun_from.get("op_node_id") == from_node
            and from_node in keymap
        ):
            request_id = rerun_from.get("rerun_request_id")
            if request_id:
                produced_markers.append((run_id, keymap[from_node], str(request_id)))

        for nid, node in graph.get("nodes", {}).items():
            key = keymap[nid]
            entry = node_index.get(nid) or {}
            if isinstance(entry.get("rerun_from"), dict):
                node_provenance.setdefault(key, []).append(entry["rerun_from"])
            if key not in nodes:
                view = dict(node)
                # Remap parent_stage_id to the parent's dedup KEY so the FE (whose node
                # ids ARE the keys) can attach children (e.g. variable nodes) to their
                # parent for folding / layout. The node's own `id` stays the per-run id
                # (the adapter reuses it as opNodeId / rerun from_node).
                parent = node.get("parent_stage_id")
                if parent is not None:
                    view["parent_stage_id"] = keymap.get(parent, parent)
                view["node_hash"] = entry.get("node_hash")
                view["producing_stage"] = entry.get("producing_stage")
                view["cas_ref"] = entry.get("cas_ref")
                view["runs"] = [run_id]
                if nid in card_previews:
                    view["card_preview"] = card_previews[nid]
                dataset_artifacts = _dataset_artifacts(runs_dir, run_id, nid)
                if dataset_artifacts:
                    view["artifacts"] = dataset_artifacts
                model_stats = _model_stats(runs_dir, run_id, nid)
                if nid in samples:
                    family_label, counts = samples[nid]
                    model_stats = {**(model_stats or {}), **counts}
                    if family_label:
                        sample_labels[key] = family_label, sample_label(counts)
                if model_stats:
                    view["stats"] = model_stats
                if annotate is not None:
                    try:
                        annotate(view, manifest, form)
                    except Exception:
                        pass
                nodes[key] = view
                presentation_created_at[key] = str(node.get("created_at") or "")
                view["presentation_created_at"] = presentation_created_at[key]
            elif run_id not in nodes[key]["runs"]:
                nodes[key]["runs"].append(run_id)
                incoming_created_at = str(node.get("created_at") or "")
                if incoming_created_at > presentation_created_at.get(key, ""):
                    for field in ("display_label", "summary", "decision_points"):
                        if field in node:
                            nodes[key][field] = node[field]
                    presentation_created_at[key] = incoming_created_at
                    nodes[key]["presentation_created_at"] = incoming_created_at

        for edge in graph.get("edges", {}).values():
            src = keymap.get(edge["source_id"])
            dst = keymap.get(edge["target_id"])
            op = edge.get("op")
            # v1.6.5: carry op + params into the forest projection so the
            # canvas can render variable roles (role lives on the edge). Dedup
            # on (src, dst, op) so a column holding two roles (e.g. Unit +
            # Cluster) keeps both role edges instead of collapsing to one.
            if src is None or dst is None or (src, dst, op) in edge_seen:
                continue
            edge_seen.add((src, dst, op))
            edges.append(
                {"source": src, "target": dst, "op": op, "params": edge.get("params")}
            )

        # Head = leaf node of this run's graph (not a source of any edge).
        run_edges = graph.get("edges", {}).values()
        sources = {e["source_id"] for e in run_edges}
        leaves = [nid for nid in graph.get("nodes", {}) if nid not in sources]
        head_id = leaves[-1] if leaves else None
        head_key = keymap.get(head_id) if head_id else None
        heads.append({
            "run_id": run_id,
            "head_node_hash": nodes[head_key]["node_hash"] if head_key in nodes else None,
            "from_node": inputs.get("from_node"),
            "rerun_of": inputs.get("rerun_of"),
            "rerun_from": rerun_from,
            "rerun_reason": inputs.get("rerun_reason"),
            "status": manifest.get("status"),
            "created_at": manifest.get("started_at") or manifest.get("created_at"),
        })

    for key, candidates in node_provenance.items():
        if key in nodes:
            settle_node_rerun_from(nodes[key], candidates)

    for run_id, produced_key, request_id in produced_markers:
        node = nodes.get(produced_key)
        if node is not None and node.get("runs") == [run_id]:
            node["produced_by_rerun_request_id"] = request_id

    for key, (family_label, label) in sample_labels.items():
        summary = str(nodes[key].get("summary"))
        prefix = f"{family_label} (n="
        if summary.startswith(prefix) and summary.endswith(")") and summary[len(prefix):-1].isdigit():
            nodes[key]["summary"] = f"{family_label} ({label})"

    return {
        "nodes": nodes,
        "edges": edges,
        "heads": heads,
        "schema_version": HEADSET_SCHEMA_VERSION,
        "legacy": False,
    }

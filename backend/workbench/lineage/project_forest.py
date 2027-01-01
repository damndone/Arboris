"""v1.6.8 F1 — project-level forest: union of all family head-sets.

The canvas home is /p/:slug/graph; a zero-run project must render an EMPTY
forest (genesis starts on the empty canvas). Reuses scan_family + build_headset
per family — build_headset internals are untouched.

Shape parity with the per-run headset body (the HARD requirement — the frontend
feeds both through the same adaptHeadSet adapter):
- `nodes`  : dict keyed by the dedup key (node_hash::node_id, or bare node_id),
             exactly as build_headset returns it. `runs` lists are merged
             across families; if a later graph corrects a shared node's
             human-facing presentation, its newer label and summary win.
- `edges`  : list of {source, target, op, params}, deduped on (source, target, op)
             — the same triple build_headset dedups on within one family.
- `heads`  : one entry per run, deduped by run_id across overlapping scans.
- `schema_version` / `legacy: False` : carried through unchanged (legacy runs
  have no node identity and are skipped INSIDE build_headset, so a project
  forest never degrades to the legacy per-run shape — it just omits them,
  matching the per-run headset's treatment of legacy family members).

Project-only addition (absent from the per-run body, additive & adapter-safe):
- `families`: [{family_root, members}] — one entry per rerun family, rooted at
  the family's topmost ancestor.

Omitted per-run-only keys (they belong to the LEGACY per-run graph shape that
the run-keyed endpoint returns when view!=headset, never to a headset body):
- `stats` (node/edge/leaf counts of a single run's graph.json).
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable, Optional

from ..artifacts import read_json
from .compare_nodes import CompareNodeStore, compare_forest_projection
from .family import scan_family
from .headset import HEADSET_SCHEMA_VERSION, build_headset
from .rerun_provenance import dataset_source, node_rerun_from_candidates, settle_node_rerun_from

RUN_MANIFEST_FILENAME = "run_manifest.json"
INPUT_NODE_ID = "stage:raw"
DATASET_SOURCE_OP = "dataset_source"


def link_dataset_sources(runs_dir: Path, nodes: dict[str, dict]) -> list[dict]:
    """Join each run's input table to the step that produced it, and name it after that step.

    Cleaning in one run and modelling in the next are two families, so only the
    project level can show them as one path. The run recorded the link when it started, so nothing is inferred from
    equal bytes. A table whose runs disagree about its origin keeps its own name.
    """

    held = {(run_id, node["id"]): key for key, node in nodes.items() for run_id in node.get("runs", ())}
    edges: list[dict] = []
    named_after: dict[str, str] = {}
    for key, node in nodes.items():
        if node["id"] != INPUT_NODE_ID:
            continue
        origins: dict[str | None, None] = {}
        for run_id in node.get("runs", ()):
            try:
                source = dataset_source(read_json(runs_dir / run_id / "run_inputs.json"))
            except (OSError, ValueError):
                source = None
            origins[source and held.get((source["source_run_id"], source["op_node_id"]))] = None
        origins.pop(key, None)
        edges += [{"source": origin, "target": key, "op": DATASET_SOURCE_OP, "params": None}
                  for origin in origins if origin]
        if len(origins) == 1 and (origin := next(iter(origins))):
            named_after[key] = origin
    for key in named_after:
        origin, passed = key, {key}
        while (following := named_after.get(origin)) and following not in passed:
            origin = following
            passed.add(origin)
        label = nodes[origin]["display_label"]
        nodes[key]["display_label"] = label
        if nodes[key].get("card_preview"):
            nodes[key]["card_preview"] = {**nodes[key]["card_preview"], "title": label}
    return edges


def build_project_forest(
    runs_dir: Path,
    *,
    annotate: Optional[Callable[..., None]] = None,
) -> dict[str, Any]:
    nodes: dict[str, dict] = {}
    # Project forests merge the outputs of distinct head-sets.  They must use
    # the same presentation rule as `build_headset`: preserve immutable result
    # evidence, but serve the newest human-facing label/summary for a shared
    # result node.
    presentation_created_at: dict[str, str] = {}
    edges: list[dict] = []
    edge_seen: set[tuple[str, str, Any]] = set()
    heads: list[dict] = []
    head_seen: set[str] = set()
    families: list[dict] = []
    seen: set[str] = set()

    if runs_dir.is_dir():
        run_ids = sorted(
            entry.name
            for entry in runs_dir.iterdir()
            if entry.is_dir() and (entry / RUN_MANIFEST_FILENAME).is_file()
        )
    else:
        run_ids = []

    for run_id in run_ids:
        if run_id in seen:
            continue
        family = scan_family(runs_dir, run_id)
        if family.ancestors:
            # Re-root at the topmost ancestor: the root family's descendants
            # cover the WHOLE tree (a mid-tree family misses cousins, e.g. a
            # sibling's children), so each rerun tree is unioned exactly once.
            family = scan_family(runs_dir, family.ancestors[-1])
        members = {
            family.self_id,
            *family.ancestors,
            *family.descendants,
            *family.siblings,
        }
        seen |= members

        body = build_headset(runs_dir, family, annotate=annotate)
        for key, node in body["nodes"].items():
            existing = nodes.get(key)
            if existing is None:
                nodes[key] = node
                presentation_created_at[key] = str(node.get("presentation_created_at") or node.get("created_at") or "")
            else:  # defensive: merge run membership across overlapping scans
                for rid in node.get("runs", []):
                    if rid not in existing.get("runs", []):
                        existing.setdefault("runs", []).append(rid)
                settle_node_rerun_from(
                    existing,
                    node_rerun_from_candidates(existing) + node_rerun_from_candidates(node),
                )
                # The run-level fallback marker attributes a node to the one
                # run that produced it; a node now shared by several runs no
                # longer qualifies (the head-set applies the same rule).
                if len(existing.get("runs", [])) != 1:
                    existing.pop("produced_by_rerun_request_id", None)
                incoming_created_at = str(node.get("presentation_created_at") or node.get("created_at") or "")
                if incoming_created_at > presentation_created_at.get(key, ""):
                    for field in ("display_label", "summary", "decision_points"):
                        if field in node:
                            existing[field] = node[field]
                    presentation_created_at[key] = incoming_created_at
                    existing["presentation_created_at"] = incoming_created_at
        for edge in body["edges"]:
            k = (edge["source"], edge["target"], edge.get("op"))
            if k not in edge_seen:
                edge_seen.add(k)
                edges.append(edge)
        for head in body["heads"]:
            if head["run_id"] not in head_seen:
                head_seen.add(head["run_id"])
                heads.append(head)
        families.append(
            {"family_root": family.self_id, "members": sorted(members)}
        )

    edges.extend(link_dataset_sources(runs_dir, nodes))

    # Compare nodes are merged last, and only here: a comparison may join two
    # nodes from different families, which a single-family head-set cannot see.
    # They are never written into any run's graph.json, so per-run graphs stay
    # byte-identical.
    compare_nodes, compare_edges = compare_forest_projection(
        nodes, CompareNodeStore(runs_dir.parent, create=False).list()
    )
    nodes.update(compare_nodes)
    for edge in compare_edges:
        key = (edge["source"], edge["target"], edge.get("op"))
        if key not in edge_seen:
            edge_seen.add(key)
            edges.append(edge)

    return {
        "nodes": nodes,
        "edges": edges,
        "heads": heads,
        "families": families,
        "schema_version": HEADSET_SCHEMA_VERSION,
        "legacy": False,
    }

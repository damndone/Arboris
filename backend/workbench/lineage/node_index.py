"""node_index.json — the 2A.7 bridge mapping graph node_id → stage-output node_hash.

Written by RecordingStage ONLY when the incremental cache is active (i.e. when
ctx carries `_node_hashes`). graph.json itself stays byte-identical (decorate-only,
same philosophy as v1.6.0's serve-layer editable_schema), so golden 0-drift holds
with the flag off and legacy/flag-off runs simply have no node_index (2B treats
them as opaque/legacy heads).

2B reads node_index.json + graph.json to dedup shared-prefix nodes across the rerun
family by node_hash. Each entry also carries cas_ref (node_hash + run-relative
payload) and the producing stage.
"""
from __future__ import annotations

import os
from pathlib import Path
import stat

from typing_extensions import TypedDict

from ..artifacts import read_json, write_json
from ..canonical import load_request_json
from .rerun_provenance import node_level_rerun_from

NODE_INDEX_FILENAME = "node_index.json"


def read_node_index(run_root: Path) -> dict:
    """Open the owner's index once, without accepting redirects or ambiguous identities."""
    try:
        directory = os.open(run_root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fd = os.open(NODE_INDEX_FILENAME, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        finally:
            os.close(directory)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError
            index = load_request_json(stream.read())
            if not isinstance(index, dict) or any(not isinstance(v, dict) for v in index.values()):
                raise ValueError
            if not os.path.samestat((run_root / NODE_INDEX_FILENAME).lstat(), info):
                raise ValueError
            return index
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise ValueError("invalid_operation_target: node_index") from exc


def indexed_node_hash(index: dict, node_id: str) -> str | None:
    digest = index.get(node_id, {}).get("node_hash")
    return digest if isinstance(digest, str) and digest else None


def named_nodes(index: dict, name: str) -> list[str]:
    """The nodes of this run that ``name`` identifies: a node id, a lineage key ``<node hash>::<node id>`` or a
    node hash. Decided by the hashes the run recorded, never by what the name looks like."""
    if name in index:
        return [name]
    digest, separator, node_id = name.partition("::")
    if separator:
        return [node_id] if indexed_node_hash(index, node_id) == digest else []
    return [node for node in index if indexed_node_hash(index, node) == digest]


def runs_recording(runs_root: Path, node_hash: str) -> dict[str, list[str]]:
    """The runs whose index holds ``node_hash``, with the nodes that have it. Unreadable indexes name nothing."""
    found = {}
    for run_root in sorted(runs_root.iterdir()) if runs_root.is_dir() else ():
        try:
            index = read_node_index(run_root)
        except (OSError, ValueError):
            continue
        if nodes := [node for node in index if indexed_node_hash(index, node) == node_hash]:
            found[run_root.name] = nodes
    return found


class CasRef(TypedDict):
    """Where a node's content lives: its hash and the run-relative artifact."""

    node_hash: str
    artifact: str


def _entry(node_hash: str, producing_stage: str, payload: str) -> dict:
    return {
        "node_hash": node_hash,
        "producing_stage": producing_stage,
        "cas_ref": CasRef(node_hash=node_hash, artifact=payload),
    }


def build_node_index(
    node_hashes: dict, *, normalized_y, normalized_x, model_results,
    upload_hash: str = "", raw_payload: str = "_uploads",
    extra_entries: dict[str, dict] | None = None,
) -> dict:
    """Map the graph node_ids RecordingStage records to their stage-output node_hash."""
    idx: dict[str, dict] = {}

    # v1.6.11: stage:raw was the one graph node without an identity hash, which
    # left Ask AI permanently disabled on raw dataset nodes (missing_node_hash).
    # The Merkle chain root (content hash of the upload) is its natural identity;
    # same upload across runs dedups to one forest node, which is semantically right.
    if upload_hash:
        idx["stage:raw"] = _entry(upload_hash, "ingestion", raw_payload)

    clean_h = node_hashes.get("cleaning")
    if clean_h:
        idx["stage:cleaned"] = _entry(clean_h, "cleaning", "processed/cleaned_dataset.parquet")
        for var in filter(None, [normalized_y, *normalized_x]):
            idx[f"var:{var}:cleaned"] = _entry(
                clean_h, "cleaning", "processed/cleaned_dataset.parquet"
            )

    est_h = node_hashes.get("estimation")
    if est_h and model_results:
        primary_model_id = model_results[0][0]
        idx[f"model:{primary_model_id}"] = _entry(
            est_h, "estimation", f"model_results/{primary_model_id}.json"
        )
        report_h = node_hashes.get("report")
        if report_h:
            idx["report:html"] = _entry(report_h, "report", "reports/report.html")

    if extra_entries:
        idx.update(extra_entries)

    return idx


def write_node_index(
    run_root: Path, node_hashes: dict, *, normalized_y, normalized_x, model_results,
    upload_hash: str = "",
    extra_entries: dict[str, dict] | None = None,
) -> None:
    idx = build_node_index(
        node_hashes, normalized_y=normalized_y,
        normalized_x=normalized_x, model_results=model_results,
        upload_hash=upload_hash, raw_payload=_raw_payload(run_root),
        extra_entries=extra_entries,
    )
    _attach_node_level_rerun_from(run_root, idx)
    write_json(run_root / NODE_INDEX_FILENAME, idx)


def _attach_node_level_rerun_from(run_root: Path, idx: dict) -> None:
    """A context-driven rerun's produced node records where it came from."""

    try:
        run_inputs = read_json(run_root / "run_inputs.json")
    except (FileNotFoundError, OSError, ValueError):
        return
    produced = node_level_rerun_from(run_inputs) if isinstance(run_inputs, dict) else None
    if produced is not None and produced[0] in idx:
        idx[produced[0]]["rerun_from"] = produced[1]


def _raw_payload(run_root: Path) -> str:
    """Run-relative path of the first uploaded file (cas_ref is informational)."""
    uploads = run_root / "_uploads"
    try:
        first = next(p for p in sorted(uploads.iterdir()) if p.is_file())
        return f"_uploads/{first.name}"
    except (OSError, StopIteration):
        return "_uploads"

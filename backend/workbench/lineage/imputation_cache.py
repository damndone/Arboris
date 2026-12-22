"""A single-imputation result includes the frame, both summaries and the decision record."""
from __future__ import annotations

import os
from pathlib import Path
from tempfile import TemporaryDirectory

from ..artifact_index import artifact_index_transaction
from ..artifacts import artifact_record, read_json
from ..engine.context import ModelingContext
from .node_store import read_node_result, regular_node_file, write_node_result
from .upload_store import copy_upload


_CLEAN = {"cleaned_dataset": "processed/cleaned_dataset.parquet"}
_OUTPUTS = {
    "imputed_dataset": "processed/imputed_dataset.parquet",
    "mice_summary": "imputation/mice_summary.json",
    "mice_decisions": "imputation/mice_decisions.json",
    "imputation_summary": "imputation_summary.json",
}
_INVALID = "IMPUTATION_CACHE_INVALID"


def _registered(index, files):
    hashes = {}
    for record in index["artifacts"]:
        name = record["artifact_id"]
        path = record["path"]
        if name in files or path in files.values():
            if name in hashes or files.get(name) != path or not record.get("sha256"):
                raise ValueError(_INVALID)
            hashes[name] = record["sha256"]
    if hashes.keys() != files.keys():
        raise ValueError(_INVALID)
    return hashes


def materialize_imputation(project_root: Path, node_hash: str, run_root: Path) -> None:
    with artifact_index_transaction(run_root) as index:
        hashes = _registered(index, {**_CLEAN, **_OUTPUTS})
    published = write_node_result(
        project_root, node_hash,
        meta={"node_hash": node_hash, "sha256": hashes, "source_run_id": run_root.name},
        artifacts={Path(path).name: run_root / path for path in _OUTPUTS.values()},
    )
    if not published:
        existing = read_node_result(project_root, node_hash, as_paths=True)
        meta = existing["meta"]
        if (not isinstance(meta, dict) or meta.get("node_hash") != node_hash or meta.get("sha256") != hashes
                or set(existing["artifacts"]) != {Path(p).name for p in _OUTPUTS.values()}):
            raise ValueError(_INVALID)


def _verified_origin(run_root, node_hash, meta):
    source = meta.get("source_run_id")
    if not isinstance(source, str) or not source or source in (".", "..") or Path(source).name != source:
        raise ValueError(_INVALID)
    origin = run_root.parent / source
    trace = origin / "incremental_trace.json"
    if origin == run_root or origin.is_symlink() or trace.is_symlink():
        raise ValueError(_INVALID)
    if not regular_node_file(trace):
        return False
    stages = read_json(trace)
    if not isinstance(stages, list) or not all(isinstance(row, dict) for row in stages):
        raise ValueError(_INVALID)
    ids = [row.get("node_hash") for row in stages if row.get("stage") == "imputation"]
    if ids != [node_hash]:
        raise ValueError(_INVALID)
    with artifact_index_transaction(origin) as index:
        if _registered(index, {**_CLEAN, **_OUTPUTS}) != meta["sha256"]:
            raise ValueError(_INVALID)
    return True


def _validated_summary(root, ctx):
    summary = read_json(root / _OUTPUTS["imputation_summary"])
    if (not isinstance(summary, dict) or summary.get("status") != "completed"
            or summary.get("method") != "mice" or summary.get("mode") != "single_imputation"
            or summary.get("m") != 1 or summary.get("remaining_missing_columns")
            or summary.get("output_artifacts") != ["imputed_dataset"]):
        raise ValueError(_INVALID)
    config = ctx.artifacts["_config"]
    if (summary != read_json(root / _OUTPUTS["mice_summary"])
            or summary.get("random_seed") != config.random_seed or summary.get("max_iter") != config.imputation_max_iter
            or summary.get("max_missing_rate") != config.max_missing_rate or summary.get("row_count") != len(ctx.data.frame)):
        raise ValueError(_INVALID)
    selected = summary.get("selected_columns")
    skipped = summary.get("skipped_columns")
    expected = dict.fromkeys([ctx.artifacts["_normalized_y"], *ctx.artifacts["_normalized_x"]])
    if (not isinstance(selected, list) or not isinstance(skipped, list)
            or not all(isinstance(x, str) for x in selected + skipped)
            or set(selected + skipped) != expected.keys()):
        raise ValueError(_INVALID)
    ignored = set(skipped)
    if selected != [x for x in expected if x not in ignored]:
        raise ValueError(_INVALID)
    entries = summary.get("dataset_artifacts")
    if (not isinstance(entries, list) or len(entries) != 1 or not isinstance(entries[0], dict)
            or entries[0].get("artifact_id") != "imputed_dataset"
            or entries[0].get("path") != _OUTPUTS["imputed_dataset"]):
        raise ValueError(_INVALID)
    return summary


def _restore_files(cached, hashes, run_root, ctx):
    from ..engine.stages.imputation import bind_imputation_datasets

    if cached.keys() != {Path(path).name for path in _OUTPUTS.values()}:
        raise ValueError(_INVALID)
    with TemporaryDirectory(dir=run_root) as scratch:
        root = Path(scratch)
        records = []
        for name, relative in _OUTPUTS.items():
            staged = root / relative
            staged.parent.mkdir(exist_ok=True)
            copy_upload(cached[staged.name], staged)
            kind = "processed_data" if name == "imputed_dataset" else "metadata"
            record = artifact_record(root, name, staged, kind, "imputation", ["cleaned_dataset"])
            if record.sha256 != hashes.get(name):
                raise ValueError(_INVALID)
            records.append(record.to_dict())
        summary = _validated_summary(root, ctx)
        bound = bind_imputation_datasets(ctx, root, summary)
        with artifact_index_transaction(run_root) as index:
            if _registered(index, _CLEAN)["cleaned_dataset"] != hashes.get("cleaned_dataset"):
                raise ValueError(_INVALID)
            for relative in _OUTPUTS.values():
                target = run_root / relative
                if target.parent.is_symlink() or target.exists() or target.is_symlink():
                    raise ValueError(_INVALID)
                target.parent.mkdir(exist_ok=True)
                os.link(root / relative, target)
            index["artifacts"].extend(records)
        bound.artifacts["_imputation_summary"] = summary
        bound.artifacts["_model_input_ids"] = list(bound.artifacts["_imputation_dataset_ids"])
        return bound


def restore_imputation(
    project_root: Path, node_hash: str, run_root: Path, ctx: ModelingContext,
) -> ModelingContext | None:
    cached = read_node_result(project_root, node_hash, as_paths=True)
    meta = cached["meta"]
    if meta == {"stage": "imputation", "identity_only": True} and not cached["artifacts"]:
        return None
    if not isinstance(meta, dict) or meta.get("node_hash") != node_hash or not isinstance(meta.get("sha256"), dict):
        raise ValueError(_INVALID)
    if not _verified_origin(run_root, node_hash, meta):
        return None
    return _restore_files(cached["artifacts"], meta["sha256"], run_root, ctx)

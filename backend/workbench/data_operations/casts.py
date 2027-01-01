"""Column type casts, single and batch: preview, resolve, apply."""

from __future__ import annotations

import asyncio
import hashlib
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import json
from pathlib import Path
from typing import Any
import pandas as pd
from ..column_types import applying, run_version
from ..data_v2 import missing_count
from ..data_v2.bitmaps import mask_summary
from .specs import StaleDataPreview, BlockedDataPreview, DataCastTarget, DataColumnCastEffect, DataColumnCastItemResult, DataColumnCastPreview, DataColumnCastSpecV1, DataColumnCastValidationError, DataColumnsCastEffect, DataColumnsCastPreview, DataColumnsCastSpecV1
from .frames import date_storage, _convert_strict, _read_frame, _schema_fingerprint, _schema_sidecar_path, write_derived_artifact
from .source_cache import load_verified_frame, source_generation
from .graph import downstream_models, _commit_batch_graph_child, _commit_graph_child, _ensure_node_index_entry, _ensure_registered_artifact, _graph_store_for, locate_source, preview_fingerprint, read_operation_source


def _preview_cast_item(
    source: pd.Series, target_dtype: DataCastTarget, output: pd.DataFrame | None,
) -> DataColumnCastItemResult:
    converted, failures = _convert_strict(source, target_dtype)
    before_missing = missing_count(source)
    failure_count, examples = mask_summary(failures.to_numpy(dtype=bool), 5)
    if output is not None and not failure_count:
        output[source.name] = converted
    return DataColumnCastItemResult(
        column=source.name,
        target_dtype=target_dtype,
        before_dtype=str(source.dtype),
        after_dtype=str(converted.dtype),
        success_count=len(source) - before_missing - failure_count,
        failure_count=failure_count,
        failure_examples=tuple(str(value) for value in source.iloc[examples].tolist()),
        new_missing_count=max(0, missing_count(converted) - before_missing),
        status="blocked" if failure_count else "ready",
    )


@dataclass(slots=True)
class _Confirmation:
    owner: asyncio.Task | None
    prepared: tuple | None = None


_confirmation: ContextVar[_Confirmation | None] = ContextVar("cast_confirmation", default=None)


@asynccontextmanager
async def cast_confirmation(*, reuse=False):
    """Share one conversion with the shielded execution worker of this confirmation."""
    slot = _confirmation.get()
    task = asyncio.current_task()
    if reuse and slot is not None and slot.owner is task:
        yield
        return
    slot = _Confirmation(task)
    token = _confirmation.set(slot)
    try:
        yield
    finally:
        slot.owner = None
        slot.prepared = None
        _confirmation.reset(token)


def _conversion(root, spec, *, publish):
    slot = _confirmation.get()
    if slot is None or slot.owner is None:
        return _prepare_cast(root, spec, materialize=publish)
    if slot.prepared is not None:
        preview, _, source = slot.prepared
        if preview.spec == spec and source.address[0] == root:
            _, graph, _, _ = source.current()
            if preview.downstream_invalidation != downstream_models(graph, spec.source_node_id):
                raise DataColumnCastValidationError("downstream models changed during confirmation")
            prepared = slot.prepared
            if publish:
                slot.prepared = None
            return prepared
        slot.prepared = None
    prepared = _prepare_cast(root, spec, materialize=True)
    if not publish:
        slot.prepared = prepared
    return prepared


def _preview_cast(project_root, spec):
    return _conversion(project_root, spec, publish=False)[0]


def preview_data_column_cast(
    project_root: Path | str,
    spec: DataColumnCastSpecV1,
) -> DataColumnCastPreview:
    """Read and strictly preview a cast without creating project metadata."""

    return _preview_cast(project_root, spec)


def _prepare_cast(
    project_root: Path | str,
    spec: DataColumnCastSpecV1 | DataColumnsCastSpecV1,
    *,
    materialize: bool,
):
    graph, source, frame = read_operation_source(project_root, spec, _read_frame)
    casts = spec.casts if isinstance(spec, DataColumnsCastSpecV1) else (spec,)
    for item in casts:
        if item.column not in frame.columns:
            raise DataColumnCastValidationError(
                f"column {item.column!r} is not present in source artifact"
            )
    output = frame.copy(deep=False) if materialize else None
    results = []
    for item in casts:
        with applying(run_version(Path(project_root) / "runs" / spec.source_run_id)):
            result = _preview_cast_item(frame[item.column], item.target_dtype, output)
        results.append(result)
        if result.failure_count:
            output = None
    schema_before = _schema_fingerprint(frame)
    converted = {item.column: item.after_dtype for item in results}
    schema_after = _schema_fingerprint(frame, converted)
    source_sha = source.digest
    identity = {
        "spec": spec.to_dict(),
        "source_sha256": source_sha,
        "schema_before": schema_before,
        "schema_after": schema_after,
        **date_storage((converted.get(c, t) for c, t in frame.dtypes.items()), getattr(spec, "output_format", "csv")),
    }
    fingerprint = preview_fingerprint(identity, source)
    common = dict(
        source_sha256=source_sha,
        row_count=len(frame),
        schema_fingerprint_before=schema_before,
        schema_fingerprint_after=schema_after,
        fingerprint=fingerprint,
        downstream_invalidation=downstream_models(graph, spec.source_node_id),
        status="ready" if all(item.status == "ready" for item in results) else "blocked",
    )
    if isinstance(spec, DataColumnsCastSpecV1):
        return DataColumnsCastPreview(spec=spec, items=tuple(results), **common), output, source
    item = results[0]
    return DataColumnCastPreview(
        spec=spec,
        before_dtype=item.before_dtype,
        after_dtype=item.after_dtype,
        success_count=item.success_count,
        failure_count=item.failure_count,
        failure_examples=item.failure_examples,
        new_missing_count=item.new_missing_count,
        **common,
    ), output, source


def resolve_data_column_cast_context(
    project_root: Path | str,
    *,
    source_run_id: str,
    source_node_id: str,
) -> dict[str, Any]:
    """Resolve the read-only UI context for a dataset-node cast.

    The graph node owns the payload reference; the artifact index owns the
    durable artifact identity. Keeping this lookup here prevents the browser
    from guessing an artifact id from display text or from an Agent message.
    """

    context, _frame = _resolve_data_column_cast_source(
        project_root, source_run_id=source_run_id, source_node_id=source_node_id
    )
    return context


def dataset_node_artifact_id(project_root: Path | str, run_id: str, node_id: str) -> str | None:
    """The artifact id of a dataset node's registered payload, without reading the data; None if none.

    ``node_id`` may also be the node's lineage key or its hash; it resolves only when every dataset node of the run
    it names holds one and the same artifact.
    """
    from ..lineage.node_index import named_nodes, read_node_index

    try:
        named = named_nodes(read_node_index(Path(project_root) / "runs" / run_id), node_id) or [node_id]
    except (OSError, ValueError):
        named = [node_id]
    found = set()
    for name in named:
        try:
            _, _, _, artifact, _ = locate_source(project_root, run_id, name)
        except (KeyError, OSError, ValueError):
            continue
        found.add(artifact.get("artifact_id"))
    [artifact_id] = found if len(found) == 1 else [None]
    return artifact_id if isinstance(artifact_id, str) and artifact_id else None


def read_verified_table(path: Path, expected_sha: str | None, *, cached: bool = False) -> tuple[str, pd.DataFrame]:
    """Validate the artifact and decode the same open stream with its schema sidecar."""
    return load_verified_frame(
        path, _schema_sidecar_path(path), expected_sha,
        lambda stream: _read_frame(path, stream=stream), cached=cached,
    )


def verified_model_input(path: Path, digest: str | None):
    """Retain schema restoration when type information lives outside the registered file."""
    from ..tabular_io import TABULAR_SUFFIXES
    from .source_cache import verify_table_digest

    schema = _schema_sidecar_path(path)
    generation = source_generation(path, schema)
    if not digest or generation[3] is not None or path.suffix.lower() not in TABULAR_SUFFIXES:
        return read_verified_table(path, digest)
    if verify_table_digest(path, schema, digest) != generation:
        raise DataColumnCastValidationError("source artifact fingerprint changed during review")
    return digest, None


def _resolve_data_column_cast_source(
    project_root: Path | str,
    *,
    source_run_id: str,
    source_node_id: str,
    cached: bool = False,
    pin: bool = False,
    kernels_only: bool = False,
) -> tuple[dict[str, Any], pd.DataFrame | None]:
    """Resolve the validated source and its context once within one call.

    Hash and decode the same open file. The Data view sets ``cached`` to reuse the digest
    and frame within a byte budget. A workflow may reuse its last source during one confirmation.
    """

    _, graph, _, artifact, source_path = locate_source(project_root, source_run_id, source_node_id)
    relative = artifact["path"]
    generation = source_generation(source_path, _schema_sidecar_path(source_path)) if pin else None
    if kernels_only:
        actual_sha, frame = verified_model_input(source_path, artifact.get("sha256"))
    else:
        actual_sha, frame = read_verified_table(source_path, artifact.get("sha256"), cached=cached)

    context = {
        "operation_id": "data.column.cast",
        "operation_version": "v1",
        "source_run_id": source_run_id,
        "source_node_id": source_node_id,
        "source_artifact_id": artifact.get("artifact_id"),
        "source_artifact_path": relative,
        **({"generation": generation} if pin else {}),
        "source_sha256": actual_sha,
    }
    if frame is None:
        return context, None
    return {**context,
        "row_count": len(frame),
        "columns": [
            {"name": str(column), "dtype": str(frame[column].dtype)}
            for column in frame.columns
        ],
        "downstream_invalidation": list(downstream_models(graph, source_node_id)),
    }, frame


def _cast_execution_key(
    spec: DataColumnCastSpecV1 | DataColumnsCastSpecV1,
    preview: DataColumnCastPreview | DataColumnsCastPreview,
) -> str:
    identity = {
        "spec": spec.to_dict(),
        "preview_fingerprint": preview.fingerprint,
        "source_sha256": preview.source_sha256,
    }
    digest = hashlib.sha256(
        json.dumps(identity, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
            "utf-8"
        )
    ).hexdigest()
    return f"exec_{digest[:32]}"


def data_column_cast_execution_key(
    spec: DataColumnCastSpecV1,
    preview: DataColumnCastPreview,
) -> str:
    return _cast_execution_key(spec, preview)


def confirm_cast(project_root, spec, expected_fingerprint: str, *, execution_key_value=None, materialize=True):
    """Validate a single or batch conversion against its approved preview before publishing."""
    fresh, output, source = _conversion(project_root, spec, publish=True) if materialize else _prepare_cast(project_root, spec, materialize=False)
    if fresh.fingerprint != expected_fingerprint:
        raise StaleDataPreview(fresh)
    if not materialize:
        return fresh, None
    if fresh.status != "ready":
        raise BlockedDataPreview(fresh)
    return fresh, _persist_cast(fresh, output, source, execution_key_value)


def _apply_cast(project_root, spec, preview, execution_key_value):
    if preview.spec != spec:
        raise DataColumnCastValidationError("preview spec does not match operation spec")
    _, effect = confirm_cast(project_root, spec, preview.fingerprint, execution_key_value=execution_key_value)
    return effect


def apply_data_column_cast(
    project_root: Path | str,
    spec: DataColumnCastSpecV1,
    preview: DataColumnCastPreview,
    *,
    execution_key_value: str | None = None,
) -> DataColumnCastEffect:
    """Materialize one deterministic child artifact and graph node.

    The function is deliberately idempotent for one execution key. It is the
    domain effect hook used by the shared Agent lifecycle and by focused tests.
    """

    return _apply_cast(project_root, spec, preview, execution_key_value)


def preview_data_columns_cast(
    project_root: Path | str,
    spec: DataColumnsCastSpecV1,
) -> DataColumnsCastPreview:
    """Strictly preview N casts against one source without writing project state."""

    return _preview_cast(project_root, spec)


def data_columns_cast_execution_key(
    spec: DataColumnsCastSpecV1,
    preview: DataColumnsCastPreview,
) -> str:
    return _cast_execution_key(spec, preview)


def apply_data_columns_cast(
    project_root: Path | str,
    spec: DataColumnsCastSpecV1,
    preview: DataColumnsCastPreview,
    *,
    execution_key_value: str | None = None,
) -> DataColumnsCastEffect:
    """Materialize one deterministic child (all N casts) — idempotent per key."""

    return _apply_cast(project_root, spec, preview, execution_key_value)


def _persist_cast(fresh, output_frame, source, execution_key_value):
    spec = fresh.spec
    run_root, _, _, source_artifact = source.current()
    execution = execution_key_value or _cast_execution_key(spec, fresh)
    key = execution.removeprefix("exec_")
    batch = isinstance(spec, DataColumnsCastSpecV1)
    if batch:
        stage, prefix = "data.columns.cast", "data_casts"
        commit_child, effect = _commit_batch_graph_child, DataColumnsCastEffect
        output_format = spec.output_format
    else:
        stage, prefix = "data.column.cast", "data_cast"
        commit_child, effect = _commit_graph_child, DataColumnCastEffect
        output_format = "csv"
    data_ext = "xlsx" if output_format == "xlsx" else "csv"
    artifact_id = f"{prefix}_{key}"
    recipe_artifact_id = f"{prefix}_recipe_{key}"
    relative_dir = Path("derived") / stage.replace(".", "_") / key
    artifact_rel = (relative_dir / f"data.{data_ext}").as_posix()
    recipe_rel = (relative_dir / "recipe.json").as_posix()
    artifact_path = run_root / artifact_rel
    recipe_path = run_root / recipe_rel

    recipe = {
        "schema_version": stage.replace(".", "-") + ".v1",
        "execution_key": execution,
        "spec": spec.to_dict(),
        "preview": fresh.to_dict(),
        **({"casts": [item.to_dict() for item in spec.casts]} if batch else {}),
        "source": {
            "artifact_id": spec.source_artifact_id,
            "sha256": source_artifact.get("sha256"),
            "path": source_artifact.get("path"),
        },
        "result": {
            "artifact_id": artifact_id,
            "path": artifact_rel,
            "schema_fingerprint": fresh.schema_fingerprint_after,
        },
    }
    write_derived_artifact(artifact_path, output_frame, output_format, recipe_path, recipe)

    digest = _ensure_registered_artifact(
        run_root,
        artifact_id=artifact_id,
        path=artifact_path,
        artifact_type="derived_data",
        step=stage,
        inputs=[spec.source_artifact_id],
    )
    _ensure_registered_artifact(
        run_root,
        artifact_id=recipe_artifact_id,
        path=recipe_path,
        artifact_type="metadata",
        step=stage,
        inputs=[spec.source_artifact_id, artifact_id],
    )

    child_node_id = f"{prefix.replace('_', '-')}:{key}"
    store = _graph_store_for(run_root)
    store.mutate(
        spec.source_run_id,
        lambda current: (
            current
            if child_node_id in current.nodes
            else commit_child(
                current,
                spec=spec,
                preview=fresh,
                artifact_rel=artifact_rel,
                recipe_rel=recipe_rel,
                child_node_id=child_node_id,
                execution_key=execution,
                node_hash=digest,
            )
        ),
    )
    _ensure_node_index_entry(
        run_root,
        child_node_id=child_node_id,
        node_hash=digest,
        artifact_rel=artifact_rel,
        producing_stage=stage,
    )

    return effect(
        execution_key=execution,
        artifact_id=artifact_id,
        artifact_path=artifact_rel,
        recipe_artifact_id=recipe_artifact_id,
        recipe_path=recipe_rel,
        child_node_id=child_node_id,
    )

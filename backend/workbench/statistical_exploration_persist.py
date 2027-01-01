"""Typed, source-bound statistical exploration contracts. (persist)."""

from __future__ import annotations

import json
import os
from functools import wraps
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping
import pandas as pd
from .artifacts import json_output_bytes, read_json, register_artifact, sha256_file, write_json
from .contracts.common.errors import WorkflowExecutionError
from .data_v2 import threshold_flags
from .graph_model import Edge, Graph, Node, NodeKind, Stage, Trust
from .statistical_exploration_compute import (
    _apply_filters,
    _scatter_columns,
    exploration_input_frame,
)
from .statistical_exploration_spec import (
    ExplorationSpec,
    exploration_fingerprint,
    SCHEMA_VERSION,
    StatisticalExplorationValidationError,
)


def resolve_statistical_source(
    project_root: Path | str,
    *,
    source_run_id: str,
    source_node_id: str,
    source_artifact_id: str,
    pin: bool = False,
    kernels_only: bool = False,
) -> tuple[dict[str, Any], pd.DataFrame | None]:
    """Resolve a dataset node through the existing data-operation binding."""
    from .data_operations.casts import _resolve_data_column_cast_source

    context, frame = _resolve_data_column_cast_source(
        project_root,
        source_run_id=source_run_id,
        source_node_id=source_node_id, pin=pin, kernels_only=kernels_only,
    )
    if context["source_artifact_id"] != source_artifact_id:
        raise StatisticalExplorationValidationError(
            "source artifact is not owned by the selected dataset node"
        )
    return context, frame


def _serialized_publication(function):
    @wraps(function)
    def publish(project_root, *, source_run_id, **kwargs):
        from .artifact_index import locked_owner_index

        root = Path(project_root).expanduser().resolve() / "runs" / source_run_id
        if not source_run_id or Path(source_run_id).name != source_run_id or root.resolve() != root or not root.is_dir():
            raise StatisticalExplorationValidationError("Invalid source run")
        directory = root / "artifacts" / "statistical_exploration"
        if directory.resolve() != directory:
            raise StatisticalExplorationValidationError("Invalid exploration directory")
        directory.mkdir(parents=True, exist_ok=True)
        owner = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            with locked_owner_index(owner):
                return function(project_root, source_run_id=source_run_id, **kwargs)
        except WorkflowExecutionError as error:
            raise StatisticalExplorationValidationError(str(error)) from error
        finally:
            os.close(owner)
    return publish


@_serialized_publication
def persist_exploration(
    project_root: Path | str,
    *,
    source_run_id: str,
    source_node_id: str,
    source_artifact_id: str,
    source_sha256: str,
    spec: ExplorationSpec,
    result: dict[str, Any],
    fingerprint: str,
    source_frame: pd.DataFrame | None = None,
    generation=None, include_digest=False,
) -> dict[str, Any]:
    """Write one idempotent result and transcript pair into the source run."""
    root = Path(project_root).expanduser().resolve()
    run_root = root / "runs" / source_run_id
    result_rel = f"artifacts/statistical_exploration/{fingerprint}.json"
    transcript_rel = f"artifacts/statistical_exploration/{fingerprint}.txt"
    result_path = run_root / result_rel
    transcript_path = run_root / transcript_rel
    from .services.workflow_runtime_parts.artifacts import product_publication, publish_result, require_publication_source

    if exploration_fingerprint(source_sha256, spec) != fingerprint:
        raise StatisticalExplorationValidationError("Source or specification changed before publication")
    if spec.operation in ("scatter", "derive_boolean") and source_frame is None:
        raise StatisticalExplorationValidationError(f"{spec.operation} requires the resolved source frame")
    request = spec.to_dict()
    raw = json_output_bytes({
        "schema_version": SCHEMA_VERSION, "fingerprint": fingerprint, "source_artifact_id": source_artifact_id,
        "source_sha256": source_sha256, "spec": request, "result": result,
    })
    artifact_id = f"statistical_exploration_{fingerprint[:24]}"
    transcript_artifact_id = f"statistical_exploration_transcript_{fingerprint[:24]}"
    transcript = "\n".join(
        [
            "# Statistical exploration transcript",
            f"source_artifact_id: {source_artifact_id}",
            f"source_sha256: {source_sha256}",
            f"operation: {spec.operation}",
            f"filters: {json.dumps(request['filters'], ensure_ascii=False, sort_keys=True)}",
            f"filtered_row_count: {result.get('filtered_row_count')}",
            f"result_artifact_id: {artifact_id}",
        ]
    ) + "\n"
    with product_publication(run_root) as entries:
        require_publication_source(run_root, entries, source_artifact_id, source_sha256, generation,
                                   error=StatisticalExplorationValidationError)
        digest = publish_result(run_root, entries, artifact_id, result_path, "statistical_exploration",
                                "statistical_exploration", [source_artifact_id], raw)
        publish_result(run_root, entries, transcript_artifact_id, transcript_path, "transcript",
                       "statistical_exploration", [artifact_id], transcript.replace("\n", os.linesep).encode())
    exports = _persist_exploration_exports(run_root, artifact_id=artifact_id, fingerprint=fingerprint,
                                           spec=spec, result=result, entries=entries)
    record = {
        "artifact_id": artifact_id,
        "path": result_rel,
        **({"sha256": digest} if include_digest else {}),
        "transcript_artifact_id": transcript_artifact_id,
        "transcript_path": transcript_rel,
        "fingerprint": fingerprint,
        "source_sha256": source_sha256,
        "exports": exports,
    }
    if spec.operation == "derive_boolean":
        record["derived"] = _persist_derived_boolean(
            run_root,
            source_run_id=source_run_id,
            source_node_id=source_node_id,
            source_artifact_id=source_artifact_id,
            source_sha256=source_sha256,
            source_frame=source_frame,
            spec=spec,
            fingerprint=fingerprint,
            result=result,
        )
    if spec.operation == "scatter":
        record["plot"] = _persist_statistical_scatter(
            run_root, entries,
            source_artifact_id=source_artifact_id,
            source_frame=source_frame,
            spec=spec,
            fingerprint=fingerprint,
            result=result,
        )
    return record


def _persist_exploration_exports(
    run_root: Path,
    *,
    artifact_id: str,
    fingerprint: str,
    spec: ExplorationSpec,
    result: dict[str, Any],
    entries=None,
) -> list[dict[str, str]]:
    """Persist inspectable report files for one confirmed exploration.

    The JSON result remains authoritative.  These are presentation/export
    views of that bounded result, each keyed by the same exploration
    fingerprint so repeated confirmation cannot overwrite another action.
    """
    from .exports import export_pdf, export_xlsx

    from .reporting import render_html_report

    if entries is None:
        entries = read_json(run_root / "artifacts_index.json")["artifacts"]
    stem = f"statistical_exploration_{fingerprint[:24]}"
    report, outputs = None, []
    for suffix, folder, writer, kind, step in (
        ("html", "reports", render_html_report, "report", "reporting"),
        ("pdf", "reports", export_pdf, "report", "export"),
        ("xlsx", "exports", export_xlsx, "table_export", "export"),
    ):
        name, key = f"{stem}.{suffix}", f"{stem}_{suffix}"
        relative = f"{folder}/{name}"
        if not _verified_output(run_root, entries, key, relative, kind, step, artifact_id):
            if suffix != "xlsx" and report is None:
                report = _exploration_report(spec, result)
            writer(_exploration_tables(result) if suffix == "xlsx" else report,
                   run_root, filename=name, artifact_id=key, inputs=[artifact_id])
        outputs.append({"format": suffix, "artifact_id": key, "path": relative})
    return outputs


def _verified_output(root, entries, key, relative, kind, step, source):
    from .services.workflow_runtime_parts.artifacts import registered_product

    path = root / relative
    item = registered_product(root, entries, key, path, kind, step, [source])
    if item and item.get("sha256") == sha256_file(path):
        return True
    if item or (kind != "figure" and path.exists()):
        raise StatisticalExplorationValidationError(f"Unverified exploration artifact: {key}")
    return False


def _exploration_report(spec: ExplorationSpec, result: dict[str, Any]) -> dict[str, Any]:
    facts = [
        f"Operation: {spec.operation}",
        f"Source rows: {result.get('source_row_count', 0)}",
        f"Rows after filters: {result.get('filtered_row_count', 0)}",
    ]
    return {
        "title": f"Statistical exploration — {spec.operation}",
        "facts": facts,
        "descriptive_stats": _exploration_descriptive_rows(result),
        "exploration": {
            "operation": spec.operation,
            "source_row_count": result.get("source_row_count", 0),
            "filtered_row_count": result.get("filtered_row_count", 0),
            "missing_policy": result.get("missing_policy"),
            "rows": _result_table_rows(result),
        },
        "claims": [],
        "warnings": [],
    }


def _exploration_descriptive_rows(result: Mapping[str, Any]) -> list[dict[str, Any]]:
    variables = result.get("variables")
    if not isinstance(variables, Mapping):
        return []
    rows: list[dict[str, Any]] = []
    for name, values in variables.items():
        if not isinstance(values, Mapping):
            continue
        obs = values.get("obs")
        missing = values.get("missing")
        rows.append(
            {
                "column": str(name),
                "dtype": "exploration",
                "count": obs if isinstance(obs, (int, float)) else 0,
                "missing_rate": (
                    float(missing) / (float(obs) + float(missing))
                    if isinstance(missing, (int, float)) and isinstance(obs, (int, float)) and obs + missing
                    else 0.0
                ),
                "mean": values.get("mean"),
                "std": values.get("std_dev"),
                "min": values.get("min"),
                "max": values.get("max"),
            }
        )
    return rows


def _correlation_table_rows(result: Mapping[str, Any]) -> list[dict[str, Any]] | None:
    """Render a correlation result as a named square table.

    ``variables`` is a *list* for ``corr`` (not the mapping every other
    operation returns), so the generic branches below skip it and the matrix
    used to reach every surface as an unlabelled JSON array.
    """
    variables = result.get("variables")
    matrix = result.get("matrix")
    if not isinstance(variables, list) or not isinstance(matrix, list):
        return None
    if len(matrix) != len(variables):
        return None
    rows: list[dict[str, Any]] = []
    for index, name in enumerate(variables):
        row = matrix[index]
        if not isinstance(row, list) or len(row) != len(variables):
            return None
        entry: dict[str, Any] = {"variable": str(name)}
        for position, column in enumerate(variables):
            entry[str(column)] = _table_cell(row[position])
        rows.append(entry)
    return rows


def _result_table_rows(result: Mapping[str, Any]) -> list[dict[str, Any]]:
    correlation_rows = _correlation_table_rows(result)
    if correlation_rows is not None:
        return correlation_rows
    variables = result.get("variables")
    if isinstance(variables, Mapping):
        rows: list[dict[str, Any]] = []
        for name, values in variables.items():
            row: dict[str, Any] = {"variable": str(name)}
            if isinstance(values, Mapping):
                for key, value in values.items():
                    row[str(key)] = _table_cell(value)
            else:
                row["value"] = _table_cell(values)
            rows.append(row)
        return rows
    groups = result.get("groups")
    if isinstance(groups, list):
        return [
            {str(key): _table_cell(value) for key, value in item.items()}
            for item in groups
            if isinstance(item, Mapping)
        ]
    matrix = result.get("matrix")
    if isinstance(matrix, list):
        return [
            {"row": index, "values": json.dumps(row, ensure_ascii=False)}
            for index, row in enumerate(matrix)
        ]
    return [
        {
            "operation": result.get("operation"),
            "filtered_row_count": result.get("filtered_row_count"),
            "correlation_n": result.get("correlation_n"),
        }
    ]


def _table_cell(value: Any) -> Any:
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def _exploration_tables(result: Mapping[str, Any]) -> dict[str, list[dict[str, Any]]]:
    tables = {"result": _result_table_rows(result)}
    correlation_rows = _correlation_table_rows(result)
    if correlation_rows is not None:
        tables["correlation_matrix"] = correlation_rows
        pairs = result.get("pairs")
        if isinstance(pairs, list) and pairs:
            # Ranked pairs answer "most correlated with X" directly; the square
            # matrix answers "what is corr(a, b)".  Both are cheap, so ship both.
            tables["correlation_pairs"] = [
                {str(key): _table_cell(value) for key, value in item.items()}
                for item in pairs
                if isinstance(item, Mapping)
            ]
    return tables


def _persist_derived_boolean(
    run_root: Path,
    *,
    source_run_id: str,
    source_node_id: str,
    source_artifact_id: str,
    source_sha256: str,
    source_frame: pd.DataFrame,
    spec: ExplorationSpec,
    fingerprint: str,
    result: dict[str, Any],
) -> dict[str, Any]:
    from .data_operations import (
        _ensure_node_index_entry,
        _ensure_registered_artifact,
        _graph_store_for,
        _mark_downstream_invalidation,
        write_frame_artifact,
    )
    from .graph_model import BranchRef

    definition = result["derived"]
    source_column = definition["source_column"]
    output_name = definition["output_name"]
    output, _ = threshold_flags(
        source_frame[source_column],
        definition["threshold"],
        at_least=definition["comparison"] == "gte",
    )
    output_frame = source_frame.copy(deep=False)
    output_frame[output_name] = output

    relative_dir = Path("derived") / "statistical_exploration" / fingerprint
    artifact_rel = (relative_dir / "data.csv").as_posix()
    recipe_rel = (relative_dir / "recipe.json").as_posix()
    artifact_path = run_root / artifact_rel
    recipe_path = run_root / recipe_rel
    write_frame_artifact(artifact_path, output_frame, "csv")
    artifact_id = f"derived_data_{fingerprint[:24]}"
    recipe_artifact_id = f"derived_data_recipe_{fingerprint[:24]}"
    recipe = {
        "schema_version": "statistical-derived-boolean.v1",
        "spec": spec.to_dict(),
        "source": {
            "artifact_id": source_artifact_id,
            "sha256": source_sha256,
        },
        "definition": definition,
        "result": {
            "artifact_id": artifact_id,
            "path": artifact_rel,
            "child_node_id": f"data-derive:{fingerprint[:24]}",
        },
    }
    if recipe_path.exists() and read_json(recipe_path) != recipe:
        raise StatisticalExplorationValidationError(
            "deterministic derived recipe path is occupied"
        )
    if not recipe_path.exists():
        write_json(recipe_path, recipe)
    _ensure_registered_artifact(
        run_root,
        artifact_id=artifact_id,
        path=artifact_path,
        artifact_type="derived_data",
        step="data.derive.boolean",
        inputs=[source_artifact_id],
    )
    _ensure_registered_artifact(
        run_root,
        artifact_id=recipe_artifact_id,
        path=recipe_path,
        artifact_type="metadata",
        step="data.derive.boolean",
        inputs=[source_artifact_id, artifact_id],
    )

    child_node_id = f"data-derive:{fingerprint[:24]}"
    execution_key = f"derive_{fingerprint[:24]}"
    branch_id = f"data-derive:{fingerprint[:20]}"

    threshold_label = (str(definition["threshold"]) if spec.numerical_version >= 2
                       else format(definition["threshold"], ".6g"))

    def commit_graph_child(current: Graph) -> Graph:
        if child_node_id in current.nodes:
            return current
        child = Node(
            id=child_node_id,
            kind=NodeKind.DATASET_STAGE,
            display_label=f"Derive {output_name}",
            created_at=datetime.now(timezone.utc).isoformat(),
            parent_stage_id=source_node_id,
            branch_id=branch_id,
            trust=Trust.OK,
            payload_ref=artifact_rel,
            summary=(
                f"{output_name} = {source_column} {definition['comparison']} "
                f"p{definition['percentile']:.0f} ({threshold_label}); "
                f"{len(output_frame)} rows"
            ),
            annotations=(
                {
                    "type": "data_operation",
                    "operation_id": "data.derive.boolean",
                    "execution_key": execution_key,
                    "recipe_path": recipe_rel,
                    "source_fingerprint": fingerprint,
                    "definition": definition,
                },
            ),
            stage=Stage.TRANSFORM,
        )
        nodes = _mark_downstream_invalidation(
            {**current.nodes, child_node_id: child},
            reason="data_derive_boolean",
            source_node_id=source_node_id,
            child_node_id=child_node_id,
        )
        edges = dict(current.edges)
        edges[f"edge:{child_node_id}"] = Edge(
            id=f"edge:{child_node_id}",
            source_id=source_node_id,
            target_id=child_node_id,
            op="data.derive.boolean",
            params={"definition": definition, "execution_key": execution_key},
        )
        branches = dict(current.branches)
        branches[branch_id] = BranchRef(
            id=branch_id,
            forked_from_node_id=source_node_id,
            head_node_ids=(child_node_id,),
        )
        return Graph(
            schema_version=current.schema_version,
            run_id=current.run_id,
            nodes=nodes,
            edges=edges,
            branches=branches,
            legacy=current.legacy,
        )

    _graph_store_for(run_root).mutate(source_run_id, commit_graph_child)
    _ensure_node_index_entry(
        run_root,
        child_node_id=child_node_id,
        node_hash=sha256_file(artifact_path),
        artifact_rel=artifact_rel,
        producing_stage="data.derive.boolean",
    )
    return {
        "child_node_id": child_node_id,
        "artifact_id": artifact_id,
        "artifact_path": artifact_rel,
        "recipe_artifact_id": recipe_artifact_id,
        "recipe_path": recipe_rel,
        "threshold": definition["threshold"],
        "output_name": output_name,
    }


def _persist_statistical_scatter(
    run_root: Path,
    entries,
    *,
    source_artifact_id: str,
    source_frame: pd.DataFrame,
    spec: ExplorationSpec,
    fingerprint: str,
    result: dict[str, Any],
) -> dict[str, Any]:
    from .visualization import write_statistical_scatter

    artifact_id = f"statistical_scatter_{fingerprint[:24]}"
    artifact_rel = f"figures/{artifact_id}.png"
    artifact_path = run_root / artifact_rel
    x_column, y_column = _scatter_columns(source_frame, spec)
    plotted_n = result["plot"]["plotted_row_count"]
    if not _verified_output(run_root, entries, artifact_id, artifact_rel, "figure", "statistical_exploration",
                            source_artifact_id):
        filtered = _apply_filters(exploration_input_frame(source_frame, spec), spec.filters)
        if write_statistical_scatter(filtered, artifact_path, x_column=x_column, y_column=y_column) != plotted_n:
            raise StatisticalExplorationValidationError("Plot row count differs from the verified result")
        register_artifact(run_root, artifact_id, artifact_path, "figure", "statistical_exploration", [source_artifact_id])
    return {
        "artifact_id": artifact_id,
        "path": artifact_rel,
        "x_column": x_column,
        "y_column": y_column,
        "plotted_row_count": plotted_n,
        "fingerprint": fingerprint,
    }

"""Read a run's dataset nodes for the Data view: rows by page, variables.

Rows are served as stored, including declared missing codes, so the grid shows
what the file holds; each variable reports how many values its declared codes
match. Frames are cached by verified content so paging does not re-read the file.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from ..column_types import RECORD_KEY, applying, recorded_version, version_in_force
from ..data_operations.casts import _resolve_data_column_cast_source
from ..data_v2 import observed_distinct_counts, ordered_page
from ..egress import EgressPolicyError, load_policy, suggested_sensitivity
from ..graph_model import NodeKind
from ..graph_store import GraphStore
from ..lineage.run_inputs import read_run_inputs
from ..repository.run_repository import _resolve_run_root
from ..user_missing import FIELD, check_missing_edits, code_mask, normalize_user_missing

MAX_PAGE_ROWS = 500
_TOP_VALUES = 12


def json_cell(value: object) -> object:
    """A pandas cell as a JSON value; missing becomes null."""

    if value is None:
        return None
    if isinstance(value, float) and math.isnan(value):
        return None
    if value is pd.NaT or value is pd.NA:
        return None
    if isinstance(value, pd.Timestamp):
        return value.isoformat()
    if hasattr(value, "item"):
        value = value.item()
        if isinstance(value, float) and math.isnan(value):
            return None
    return value


def json_records(frame: pd.DataFrame) -> list[dict[str, object]]:
    return [
        {str(column): json_cell(value) for column, value in zip(frame.columns, row)}
        for row in frame.itertuples(index=False, name=None)
    ]


def list_dataset_nodes(project_root: Path | str, run_id: str) -> list[dict[str, Any]]:
    run_root = _resolve_run_root(str(project_root), run_id)
    graph = GraphStore(runs_root=run_root.parent).read(run_id)
    nodes = []
    for node_id, node in graph.nodes.items():
        if node.kind != NodeKind.DATASET_STAGE:
            continue
        nodes.append(
            {
                "node_id": node_id,
                "label": node.display_label or node_id,
                "stage": node.stage.value if node.stage is not None else None,
                "parent_stage_id": node.parent_stage_id,
            }
        )
    order = {"stage:raw": 0, "stage:cleaned": 1}
    return sorted(nodes, key=lambda item: (order.get(item["node_id"], 2), item["node_id"]))


def load_dataset(project_root: Path | str, run_id: str, node_id: str) -> tuple[dict[str, Any], pd.DataFrame]:
    """The validated source and its table: one hash per file state, one decode per content."""
    return _resolve_data_column_cast_source(project_root, source_run_id=run_id, source_node_id=node_id, cached=True)


def run_labels(project_root: Path | str, run_id: str, source: dict[str, Any] | None = None) -> dict[str, Any]:
    """Bind the dataset's conversion rule to the same saved inputs as its labels."""
    inputs = read_run_inputs(_resolve_run_root(str(project_root), run_id))
    if source is not None:
        source[RECORD_KEY] = recorded_version(inputs)
    labels = (inputs.get("form") or {}).get("labels") or {}
    return labels if isinstance(labels, dict) else {}


def dataset_page(
    project_root: Path | str,
    run_id: str,
    node_id: str,
    *,
    offset: int = 0,
    limit: int = 100,
    sort_by: str | None = None,
    descending: bool = False,
    mark_missing: bool = False,
) -> dict[str, Any]:
    if offset < 0 or not 1 <= limit <= MAX_PAGE_ROWS:
        raise ValueError(f"offset must be >= 0 and limit between 1 and {MAX_PAGE_ROWS}")
    context, frame = load_dataset(project_root, run_id, node_id)
    if sort_by is None:
        page = frame.iloc[offset : offset + limit]
    else:
        if sort_by not in frame.columns:
            raise ValueError(f"cannot sort by unknown column {sort_by!r}")
        # A view-only order: the dataset itself is not changed.
        if sort_by in frame.index.names or frame.columns.nlevels > 1 or not frame.columns.is_unique:
            view = frame.sort_values(sort_by, ascending=not descending, kind="mergesort", na_position="last")
            page = view.iloc[offset : offset + limit]
        else:
            positions = ordered_page(frame[sort_by], offset=offset, limit=limit, descending=descending)
            page = frame.iloc[positions]
    marks = {}
    if mark_missing:
        labels = run_labels(project_root, run_id, context)
        with applying(context[RECORD_KEY]):
            for name, codes in (labels.get(FIELD) or {}).items():
                if name in page:
                    mask = code_mask(page[name], codes).fillna(False)
                    marks[name] = np.flatnonzero(mask).tolist()
    return {
        **({"declared_missing": marks} if mark_missing else {}),
        "run_id": run_id,
        "node_id": node_id,
        "artifact_id": context["source_artifact_id"],
        "columns": [str(column) for column in frame.columns],
        "total_rows": int(len(frame)),
        "offset": offset,
        # Row numbers are positions in the stored dataset, stable under sort.
        "row_numbers": [int(position) + 1 for position in frame.index.get_indexer(page.index)],
        "rows": json_records(page),
    }


def _kind(series: pd.Series) -> str:
    if pd.api.types.is_bool_dtype(series):
        return "boolean"
    if pd.api.types.is_numeric_dtype(series):
        return "numeric"
    if pd.api.types.is_datetime64_any_dtype(series):
        return "date"
    return "string"


def preview_missing(project_root, run_id, codes, types):
    context, frame = load_dataset(project_root, run_id, "stage:raw")
    original = run_labels(project_root, run_id, context)
    rule = context[RECORD_KEY]
    edits = normalize_user_missing({key: values for key, values in codes.items() if values is not None})
    check_missing_edits({RECORD_KEY: rule, "labels": {FIELD: edits}}, {"labels": original})
    if set(types) != set(codes):
        raise ValueError("Choose each missing code in the raw dataset and review its column type.")
    results = {}
    with applying(rule):
        for name in codes:
            if name not in frame or types[name] != _kind(frame[name]):
                raise ValueError(f"Check the raw type of {name!r}. Set missing codes on the original column.")
            mask = code_mask(frame[name], edits.get(name, [])).to_numpy(dtype=bool, na_value=False)
            count = int(mask.sum())
            rows = []
            start = 0
            for _ in range(min(count, 3)):
                start += int(mask[start:].argmax()) + 1
                rows.append(start)
            results[name] = {"count": count, "rows": rows}
    return results


def dataset_variables(project_root: Path | str, run_id: str, node_id: str) -> dict[str, Any]:
    context, frame = load_dataset(project_root, run_id, node_id)
    labels = run_labels(project_root, run_id, context)
    rule = context.get(RECORD_KEY, version_in_force())
    variable_labels = labels.get("variable_labels") or {}
    value_labels = labels.get("value_labels") or {}
    levels = labels.get("measurement_level") or {}
    missing_codes = labels.get("user_missing_values") or {}
    try:
        policy = load_policy(Path(project_root))
        sensitivity_error = None
    except EgressPolicyError as exc:
        policy, sensitivity_error = None, str(exc)
    variables = []
    for position, column in enumerate(frame.columns):
        name = str(column)
        series = frame[column]
        kind = _kind(series)
        codes = missing_codes.get(name) or []
        declared = None
        if codes:
            with applying(rule):
                declared = code_mask(series, codes)
        present, distinct = observed_distinct_counts(series)
        entry: dict[str, Any] = {
            "position": position + 1,
            "name": name,
            "type": kind,
            "dtype": str(series.dtype),
            "missing": len(series) - present,
            "declared_missing_matches": int(declared.sum()) if declared is not None else 0,
            "unique": distinct,
            "variable_label": variable_labels.get(name),
            "value_labels": value_labels.get(name) or {},
            "measurement_level": levels.get(name),
            "user_missing_values": codes,
        }
        if policy is not None:
            # Project-wide: who may see this column's values (workbench.egress).
            entry["sensitivity"] = policy.column_level(name)
            entry["sensitivity_source"] = "project" if name in policy.columns else "suggested"
            entry["sensitivity_suggested"] = suggested_sensitivity(name)
        valid = series[~declared] if declared is not None else series
        if kind == "numeric":
            numbers = valid.dropna()
            entry["min"] = json_cell(numbers.min()) if len(numbers) else None
            entry["max"] = json_cell(numbers.max()) if len(numbers) else None
            from ..profiling import summary_mean

            entry["mean"] = summary_mean(numbers)
        if entry["unique"] <= _TOP_VALUES:
            counts = valid.value_counts(dropna=True).head(_TOP_VALUES)
            entry["values"] = [
                {"value": json_cell(value), "count": int(count)} for value, count in counts.items()
            ]
        variables.append(entry)
    return {
        "run_id": run_id,
        "node_id": node_id,
        "artifact_id": context["source_artifact_id"],
        "total_rows": int(len(frame)),
        "variables": variables,
        "sensitivity_error": sensitivity_error,
    }

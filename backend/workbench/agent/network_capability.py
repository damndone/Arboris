"""network.centrality as a workflow capability: request schema, validation and execution."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import pandas as pd

from ..network_analysis import INPUT_FORMS, MATRIX_FORMS, NetworkInputError, check_network_input, network_centrality

_STRING = {"type": "string", "minLength": 1}

REQUEST_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["operation_id", "input_mode", "column_bindings", "options"],
    "properties": {
        "operation_id": {"type": "string", "minLength": 1},
        "input_mode": {"const": "frame"},
        "column_bindings": {
            "type": "object",
            "properties": {
                "matrix_columns": {"type": "array", "items": _STRING, "minItems": 2},
                "label_column": _STRING,
                "source_column": _STRING,
                "target_column": _STRING,
            },
            "required": [],
            "additionalProperties": False,
        },
        "options": {
            "type": "object",
            "properties": {
                "input_form": {"type": "string", "enum": list(INPUT_FORMS),
                               "description": "For a labeled_matrix, bind label_column and matrix_columns in any "
                                              "order. Rows match one-to-one ignoring case and outer spaces. "
                                              "Use exact column names for nodes."},
                "directed": {"type": "boolean"},
                "nodes": {"type": "array", "items": _STRING, "minItems": 1},
            },
            "required": ["input_form"],
            "additionalProperties": False,
        },
    },
    "additionalProperties": False,
}

SUMMARY = (
    "Unweighted degree, closeness, betweenness and undirected eigenvector. options.input_form: "
    "labeled_matrix matches label_column to matrix_columns in any order (options.nodes uses exact column names), "
    "adjacency_matrix needs matrix_columns in row order with optional label_column, "
    "edge_list needs source_column and target_column."
)


def validate_network_request(operation_id: str, request: Mapping[str, Any], common: Any, error: type[Exception]) -> dict[str, Any]:
    normalized = common(operation_id, request)
    bindings, options = normalized["column_bindings"], normalized["options"]
    unknown = sorted(set(bindings) - set(REQUEST_SCHEMA["properties"]["column_bindings"]["properties"]))
    unknown += sorted(set(options) - set(REQUEST_SCHEMA["properties"]["options"]["properties"]))
    if unknown:
        raise error(f"{operation_id} has unsupported field(s): {', '.join(unknown)}")
    form = options.get("input_form")
    if form in MATRIX_FORMS:
        columns = bindings.get("matrix_columns")
        if not isinstance(columns, list) or len(columns) < 2 or any(type(item) is not str or not item for item in columns):
            raise error(f"{operation_id} {form} needs column_bindings.matrix_columns listing every matrix column")
        if len(set(columns)) != len(columns):
            raise error(f"{operation_id} matrix_columns lists a column twice")
        if form == "labeled_matrix" and not bindings.get("label_column"):
            raise error(f"{operation_id} labeled_matrix needs column_bindings.label_column")
        if bindings.get("label_column") in columns:
            raise error(f"{operation_id} keep label_column separate from matrix_columns")
        if {"source_column", "target_column"} & set(bindings):
            raise error(f"{operation_id} source_column and target_column belong to input_form edge_list")
    elif form == "edge_list":
        if any(type(bindings.get(key)) is not str or not bindings.get(key) for key in ("source_column", "target_column")):
            raise error(f"{operation_id} edge_list needs column_bindings.source_column and target_column")
        if {"matrix_columns", "label_column"} & set(bindings):
            raise error(f"{operation_id} matrix_columns and label_column require a matrix input_form")
    else:
        raise error(f"{operation_id} options.input_form must be one of: {', '.join(INPUT_FORMS)}")
    if "directed" in options and type(options["directed"]) is not bool:
        raise error(f"{operation_id} options.directed must be true or false")
    nodes = options.get("nodes")
    if nodes is not None and (not isinstance(nodes, list) or not nodes or any(type(item) is not str or not item for item in nodes)):
        raise error(f"{operation_id} options.nodes must be a non-empty list of node names")
    return normalized


def _bound_network(frame: pd.DataFrame, request: Mapping[str, Any]) -> dict[str, Any]:
    bindings = request["column_bindings"]
    if request["options"]["input_form"] in MATRIX_FORMS:
        columns = [*bindings["matrix_columns"], *([bindings["label_column"]] if bindings.get("label_column") else [])]
    else:
        columns = [bindings["source_column"], bindings["target_column"]]
    missing = [column for column in columns if column not in frame.columns]
    if missing:
        raise NetworkInputError(f"references missing column(s): {', '.join(missing)}")
    return {**request["options"], **bindings}


def check_network_bindings(frame, spec):
    check_network_input(frame, _bound_network(frame, spec))
    return "Network identities, requested nodes and unweighted ties passed the input checks."


def execute_network_request(frame: pd.DataFrame, request: Mapping[str, Any], error: type[Exception]) -> dict[str, Any]:
    operation_id = str(request["operation_id"])
    options = request["options"]
    try:
        result = network_centrality(frame, _bound_network(frame, request))
    except NetworkInputError as exc:
        raise error(f"{operation_id}: {exc}") from exc
    wanted = set(options.get("nodes") or ())
    if wanted:
        result["nodes"] = [row for row in result["nodes"] if row["node"] in wanted]
    return {
        "operation_id": operation_id,
        "status": "completed",
        "result": result,
        "assumptions": [
            *(["Rows match columns one-to-one after trimming and ignoring case. Nodes use exact matrix column names."]
              if options["input_form"] == "labeled_matrix" else []),
            "Ties are unweighted: an entry is 1 for a tie and 0 for none.",
            "Shortest paths count ties; a node another cannot reach is left out of closeness, closeness_normalized and "
            "closeness_wasserman_faust, and counted at distance n by closeness_unreachable_at_n.",
            "Undirected networks treat each tie as running both ways; betweenness counts each pair once.",
        ],
    }

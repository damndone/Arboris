"""Node centrality of one unweighted network (degree, closeness, betweenness, eigenvector).

The network comes from the frame in one of three forms:
- an adjacency matrix: the declared columns are the matrix, row i is node i and column i is the
  same node, so the matrix is square; ``label_column`` optionally names each row's node;
- a labeled matrix: each row key uniquely selects the matching matrix column, whose exact name identifies the node;
- an edge list: each row is one tie between ``source_column`` and ``target_column``.

Ties are present or absent (entries 0 or 1; a weighted network is refused rather than read as
binary). An undirected matrix must be symmetric. Self-ties are refused.

Definitions (shortest paths count ties; a node that cannot be reached is left out of the sums):
- degree: number of ties (directed: in and out separately);
- closeness: 1 / (sum of shortest-path lengths to every reachable other node) -- igraph's
  ``closeness()``; ``closeness_normalized`` multiplies it by the number of reachable other nodes
  (igraph ``normalized=TRUE``); ``closeness_wasserman_faust`` further scales by the reachable share
  of the network (networkx ``closeness_centrality``, which equals the normalized value when every
  node is reachable); ``closeness_unreachable_at_n`` counts each unreachable node at distance n, the
  number of nodes (igraph before 0.10, R igraph before 1.3); all four agree on a connected network;
- betweenness: Brandes' count of shortest paths through the node, unnormalized (igraph), halved
  for an undirected network; ``betweenness_normalized`` divides by the number of node pairs that
  exclude the node ((n-1)(n-2)/2 undirected, (n-1)(n-2) directed; networkx);
- eigenvector (undirected only): the leading eigenvector of the adjacency matrix, scaled so the
  largest entry is 1 (igraph ``scale=TRUE``).
"""

from __future__ import annotations

import json

from collections import deque
from collections.abc import Mapping, Sequence
from typing import Any

import numpy as np
import pandas as pd

from .data_v2 import all_zero_one, factorized_labels, missing_count
from .data_v2.network import network_paths

#: A dense n x n matrix and an O(n * ties) path count stay small up to here.
MAX_NODES = 5_000
UNREACHABLE_NAMES_SHOWN = 10
#: A node outside the leading component has eigenvector centrality 0; eigh leaves about 1e-17 there.
ROUNDING_FLOOR = 1e-12


class NetworkInputError(ValueError):
    """The frame does not describe a network this operation can read."""


MATRIX_FORMS = ("adjacency_matrix", "labeled_matrix")
INPUT_FORMS = (*MATRIX_FORMS, "edge_list")


def adjacency_labels(frame: pd.DataFrame, columns: Sequence[str], label_column: str | None, *,
                     by_label: bool = False) -> list[str]:
    """Validate the identities without constructing or traversing the network."""
    if len(frame) != len(columns):
        raise NetworkInputError(
            f"an adjacency matrix is square: {len(columns)} matrix columns but {len(frame)} rows. "
            "List every matrix column, in the same order as the rows, and nothing else")
    _check_node_limit(len(columns))
    if len(set(columns)) != len(columns) or label_column in columns:
        raise NetworkInputError("Use distinct matrix columns and a separate label_column.")
    if label_column is None:
        if by_label:
            raise NetworkInputError("labeled_matrix requires a label_column to match rows to columns.")
        return [str(column) for column in columns]
    keys = frame[label_column]
    if not isinstance(keys, pd.Series) or missing_count(keys):
        raise NetworkInputError("Use a single label_column with a nonmissing key for every row.")
    labels = [str(value) for value in keys]
    if len(set(labels)) != len(labels):
        raise NetworkInputError(f"{label_column} names a node twice")
    folded = [label.strip().casefold() for label in labels]
    names = [str(column).strip().casefold() for column in columns]
    if by_label:
        lookup = dict(zip(names, columns, strict=True))
        if "" in lookup or len(lookup) != len(columns) or set(folded) != lookup.keys():
            raise NetworkInputError(
                "labeled_matrix requires a one-to-one match between row labels and column names after trimming "
                "and ignoring case. Check for blank, missing or ambiguous keys.")
        return [lookup[key] for key in folded]
    if folded != names:
        if sorted(folded) == sorted(names):
            lookup = dict(zip(names, columns))
            ordered = ([str(lookup[key]) for key in folded] if len(lookup) == len(columns) else None)
            raise NetworkInputError(
                f"the matrix columns are not in the order of the rows named by {label_column}; "
                + (f"in row order they are matrix_columns={json.dumps(ordered, ensure_ascii=False)}, or "
                   if ordered else "list the columns in row order or ")
                + "choose options.input_form=labeled_matrix with a unique "
                "label_column and exact matrix column names for options.nodes")
        raise NetworkInputError(
            f"the matrix column names do not match the node names in {label_column} (ignoring case); "
            "verify the row keys and the selected matrix columns")
    if len(set(names)) != len(names):
        ambiguous = pd.Index(names).duplicated(keep=False)
        if any(duplicate and column != label for duplicate, column, label in zip(ambiguous, columns, labels)):
            raise NetworkInputError("Ambiguous row labels after ignoring case. Use exact matching names in row order.")
    return labels


def _adjacency(frame: pd.DataFrame, columns: Sequence[str], directed: bool) -> np.ndarray:
    numeric = frame.loc[:, list(columns)]
    if numeric.shape[1] != len(columns) or any(dtype.kind == "c" for dtype in numeric.dtypes):
        raise NetworkInputError("Use unambiguous matrix columns with real entries 0 or 1.")
    try:
        if any(dtype.kind not in "biuf" for dtype in numeric.dtypes):
            numeric = numeric.apply(pd.to_numeric, errors="raise")
        matrix = numeric.to_numpy(dtype=float, na_value=np.nan)
    except (TypeError, ValueError) as exc:
        raise NetworkInputError("adjacency matrix entries must be numbers 0 or 1") from exc
    if not all_zero_one(matrix):
        if np.isnan(matrix).any():
            raise NetworkInputError("the adjacency matrix has missing entries; a tie is 1 and no tie is 0")
        raise NetworkInputError(
            "adjacency entries must be 0 or 1. Weighted networks are not supported")
    if np.diag(matrix).any():
        raise NetworkInputError("the adjacency matrix has ties from a node to itself (non-zero diagonal); "
                                "self-ties are not supported")
    if not directed and not np.array_equal(matrix, matrix.T):
        raise NetworkInputError("the adjacency matrix is not symmetric; set directed true for a directed network")
    return matrix


def _edge_labels(series: pd.Series):
    encoded = factorized_labels(series)
    if encoded is None:
        encoded = pd.factorize(np.fromiter(map(str, series), dtype=object, count=len(series)))
    codes, levels = encoded
    return codes, tuple(map(str, levels))


def _check_node_limit(n: int) -> None:
    if n > MAX_NODES:
        raise NetworkInputError(f"the network has {n} nodes, above the limit of {MAX_NODES}")


def _check_nodes(names, wanted, *, preflight, matrix=False):
    if not wanted:
        return
    unknown = set(wanted).difference(names)
    if not unknown:
        return
    message = "Use exact node names, including case."
    if matrix:
        message += " For options.input_form=labeled_matrix, use exact matrix column names in options.nodes."
    if not preflight and len(unknown) == 1:
        name, = unknown
        matches = [node for node in names if node.casefold() == name.casefold()]
        if len(matches) == 1:
            message += f" {name!r} is {matches[0]!r}."
    raise NetworkInputError(message)


def _edge_list(frame: pd.DataFrame, source: str, target: str, directed: bool, *,
               wanted=None, preflight=False) -> tuple[list[str], np.ndarray | None]:
    source_values, target_values = frame[source], frame[target]
    if not isinstance(source_values, pd.Series) or not isinstance(target_values, pd.Series):
        raise NetworkInputError("the edge list needs unambiguous source and target columns")
    if not len(frame):
        raise NetworkInputError("the edge list needs at least one tie")
    if missing_count(source_values) or missing_count(target_values):
        raise NetworkInputError("the edge list has rows with a missing source or target")
    sources, left = _edge_labels(source_values)
    targets, right = _edge_labels(target_values)
    names = sorted(set(left).union(right))
    index = {name: position for position, name in enumerate(names)}
    sources = np.fromiter(map(index.get, left), dtype=np.intp, count=len(left))[sources]
    targets = np.fromiter(map(index.get, right), dtype=np.intp, count=len(right))[targets]
    if (sources == targets).any():
        raise NetworkInputError("the edge list has a tie from a node to itself; self-ties are not supported")
    _check_node_limit(len(names))
    _check_nodes(names, wanted, preflight=preflight)
    if preflight:
        return names, None
    matrix = np.zeros((len(names), len(names)))
    matrix[sources, targets] = 1.0
    if not directed:
        matrix[targets, sources] = 1.0
    return names, matrix


def _betweenness(neighbours: list[np.ndarray], *, observe=None) -> np.ndarray:
    """Brandes (2001) for unweighted ties; ordered pairs, so an undirected caller halves it."""
    n = len(neighbours)
    score = np.zeros(n)
    for source in range(n):
        order, preceding = [], [[] for _ in range(n)]
        paths = np.zeros(n)
        paths[source] = 1.0
        distance = np.full(n, -1)
        distance[source] = 0
        queue = deque([source])
        while queue:
            node = queue.popleft()
            order.append(node)
            for other in neighbours[node]:
                if distance[other] < 0:
                    distance[other] = distance[node] + 1
                    queue.append(other)
                if distance[other] == distance[node] + 1:
                    paths[other] += paths[node]
                    preceding[other].append(node)
        if observe is not None:
            observe(source, distance)
        dependency = np.zeros(n)
        for node in reversed(order):
            for before in preceding[node]:
                dependency[before] += paths[before] / paths[node] * (1.0 + dependency[node])
            if node != source:
                score[node] += dependency[node]
    return score


def _number(value: float) -> float | None:
    return float(value) if np.isfinite(value) else None


def _network_input(frame: pd.DataFrame, options: Mapping[str, Any], *, preflight: bool):
    directed = bool(options.get("directed", False))
    form = options.get("input_form")
    if form in MATRIX_FORMS:
        columns = list(options.get("matrix_columns") or [])
        if len(columns) < 2:
            raise NetworkInputError("an adjacency matrix needs at least two matrix columns")
        by_label = form == "labeled_matrix"
        names = adjacency_labels(frame, columns, options.get("label_column"), by_label=by_label)
        _check_nodes(names, options.get("nodes"), preflight=preflight, matrix=True)
        return names, _adjacency(frame, names if by_label else columns, directed)
    if form == "edge_list":
        return _edge_list(frame, str(options.get("source_column")), str(options.get("target_column")), directed,
                          wanted=options.get("nodes"), preflight=preflight)
    raise NetworkInputError("input_form must be one of " + ", ".join(INPUT_FORMS))


def check_network_input(frame: pd.DataFrame, options: Mapping[str, Any]) -> None:
    """Validate bounded, direct inputs without computing paths or building a dense edge-list matrix."""
    _network_input(frame, options, preflight=True)


def network_centrality(frame: pd.DataFrame, options: Mapping[str, Any]) -> dict[str, Any]:
    directed = bool(options.get("directed", False))
    names, matrix = _network_input(frame, options, preflight=False)
    n = len(names)
    paths = network_paths(matrix, unreachable_limit=UNREACHABLE_NAMES_SHOWN)
    if paths is None:
        count = np.empty(n, dtype=np.int64)
        farness = np.empty(n, dtype=np.float64)
        components = 0
        unreachable = []

        def summarize(source, distance):
            nonlocal components
            reached = distance >= 0
            count[source] = reached.sum() - 1
            farness[source] = distance.sum(where=reached)
            components += int(not reached[:source].any())
            unreachable.append(np.flatnonzero(~reached)[:UNREACHABLE_NAMES_SHOWN].copy())

        betweenness = _betweenness([np.flatnonzero(row) for row in matrix], observe=summarize)
    else:
        count, farness, betweenness, unreachable, components = paths
    if directed:
        components = None
    with np.errstate(divide="ignore", invalid="ignore"):
        closeness = np.where(count > 0, 1.0 / farness, np.nan)
    pairs = (n - 1) * (n - 2)
    if not directed:
        betweenness = betweenness / 2.0
        pairs = pairs / 2
    eigenvector = None
    if not directed:
        values, vectors = np.linalg.eigh(matrix)
        leading = vectors[:, int(np.argmax(values))]
        leading = leading if leading.sum() >= 0 else -leading
        eigenvector = leading / np.abs(leading).max() if np.abs(leading).max() > 0 else leading
        eigenvector = np.where(np.abs(eigenvector) < ROUNDING_FLOOR, 0.0, eigenvector)
        del values, vectors, leading
    nodes = []
    for index, name in enumerate(names):
        row: dict[str, Any] = {"node": name}
        if directed:
            row["out_degree"] = int(matrix[index].sum())
            row["in_degree"] = int(matrix[:, index].sum())
        else:
            row["degree"] = int(matrix[index].sum())
        row.update({
            "reachable_nodes": int(count[index]),
            **({"unreachable_nodes": [names[other] for other in unreachable[index][:n - 1 - count[index]]],
                "unreachable_count": int(n - 1 - count[index])} if count[index] < n - 1 else {}),
            "sum_of_distances": _number(farness[index]) if count[index] else None,
            "closeness": _number(closeness[index]),
            "closeness_normalized": _number(closeness[index] * count[index]),
            "closeness_wasserman_faust": _number(closeness[index] * count[index] ** 2 / (n - 1)),
            "closeness_unreachable_at_n": _number(1.0 / (farness[index] + n * (n - 1 - count[index])))
            if farness[index] + n * (n - 1 - count[index]) > 0 else None,
            "betweenness": float(betweenness[index]),
            "betweenness_normalized": float(betweenness[index] / pairs) if pairs else None,
        })
        if eigenvector is not None:
            row["eigenvector"] = float(eigenvector[index])
        nodes.append(row)
    isolated = [name for name, reached in zip(names, count) if reached == 0]
    return {
        "nodes": nodes,
        "n_nodes": n,
        "n_ties": int(matrix.sum() if directed else matrix.sum() / 2),
        "directed": directed,
        "connected_components": components,
        "isolated_nodes": isolated,
        **({"closeness_note": "Not connected. Summed over every other node, unreachable ones at distance n: "
                              "closeness_unreachable_at_n. Over reachable nodes only: closeness, "
                              "closeness_normalized, closeness_wasserman_faust. Report the one the question defines."}
           if any(count < n - 1) else {}),
        **({"conventions": {"closeness": ["closeness", "closeness_normalized", "closeness_wasserman_faust",
                                          "closeness_unreachable_at_n"]}}
           if any(count < n - 1) else {}),
        "definitions": {
            "closeness": "1 / sum of shortest-path lengths to the reachable other nodes only; a node it cannot "
                         "reach is left out, so on a network that is not connected this is not a sum over all other "
                         "nodes (igraph closeness)",
            "closeness_normalized": "closeness x number of reachable other nodes (igraph normalized=TRUE)",
            "closeness_wasserman_faust": "normalized closeness x reachable share (networkx closeness_centrality)",
            "closeness_unreachable_at_n": "1 / sum of shortest-path lengths to all other nodes, a node it cannot "
                                          "reach counted at distance n (igraph before 0.10, R igraph before 1.3)",
            "betweenness": "shortest paths through the node, unnormalized" + (", undirected" if not directed else ""),
            "betweenness_normalized": "betweenness / pairs of other nodes (networkx normalized=True)",
            **({"eigenvector": "leading adjacency eigenvector, largest entry 1 (igraph scale=TRUE)"} if not directed else {}),
        },
    }


def bind_network_input(frame: pd.DataFrame, request: Mapping[str, Any]) -> dict[str, Any]:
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
    check_network_input(frame, bind_network_input(frame, spec))
    return "Network identities, requested nodes and unweighted ties passed the input checks."

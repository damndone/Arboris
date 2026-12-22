"""Causal graph among discrete variables: the PC algorithm (Spirtes, Glymour and Scheines 2000) in its
order-independent form (Colombo and Maathuis 2014, JMLR 15).

Two variables are adjacent unless some set of the other variables makes them conditionally independent. The
skeleton is found level by level ("PC-stable": each level tests against the adjacencies frozen at its start),
with the G-square test of conditional independence, G2 = 2 sum n_xyz log(n_xyz n_z / (n_xz n_yz)) on
(levels_x - 1)(levels_y - 1) prod(levels_z) degrees of freedom. A test with fewer than ten rows per degree of
freedom is treated as independence, as pcalg does; the result counts those tests.

For each unshielded triple x - y - z (x and z not adjacent) every subset of the neighbours of x and of z is
tested ("conservative PC", Ramsey, Zhang and Spirtes 2006). If every separating set found excludes y, the
triple is the collider x -> y <- z; if every one includes y, it is not; if they disagree, or none separates,
the triple is ambiguous and orients nothing. Colliders and Meek's rules 1 to 3 orient the rest; an edge that
two rules would orient both ways is marked as a conflict instead of being overwritten.

The estimate is a completed partially directed graph: a directed edge is shared by every graph the
conditional independences allow, an undirected edge is oriented both ways among them. A causes B when a
directed path of directed edges runs from A to B; neither causes the other when no path runs either way along
edges that could point forward; any other pair is not identified by the data. This criterion never claims a
relation the class does not share, though it can leave one unidentified that every member shares through two
undirected edges. Uncertainty is the bootstrap share of resamples in which each outcome recurs, and an outcome
is determined only when its share reaches the confidence level.

Reference conventions: pcalg 2.7 pc(skel.method = "stable", conservative = TRUE, solve.confl = TRUE) with
the G-square test of bnlearn 5.3 (pcalg's own gSquareDis conditions on the x column instead of the named set
when the set has five or more variables), and bnlearn pc.stable for the skeleton. The computation is the Rust
kernel native/causal_graph; this module classifies columns, resamples rows and states the result.
"""

from __future__ import annotations

from itertools import combinations
from typing import Any

import numpy as np
import pandas as pd
from scipy import stats

from .contracts.common.field_semantics import CONFIDENCE, level_schema
from .data_v2 import bounded_distinct_count
from .native_causal_graph import NeighbourhoodTooLarge, g_square, pc_stable, pc_stable_resamples
from .statistical_test_requests import TestParameter
from .statistical_test_values import StatisticalTestContractError, finite_or_none

MIN_ROWS = 30
MIN_COLUMNS = 2
MAX_COLUMNS = 100
MAX_LEVELS = 10
DEFAULT_REPLICATIONS = 100
DEFAULT_SEED = 20000101
NEIGHBOUR_LIMIT = 16
MAX_UNFOCUSED_COLUMNS = 20
RESAMPLE_BATCH = 16

DISCRETE_CAUSAL_GRAPH_SUMMARY = (
    f"PC causal graph of {MIN_COLUMNS} to {MAX_COLUMNS} discrete columns ({MIN_COLUMNS} to {MAX_LEVELS} values, "
    f"{MIN_ROWS} complete rows): a pair's direct edge and causal relation."
)

DISCRETE_CAUSAL_GRAPH_PARAMETERS = {
    "focus": TestParameter(
        "The two columns asked about; only their pair is reported. The graph is estimated over every analysis "
        "column, so list every measured variable that could be a common cause or a collider there.",
        "list", {"type": "array", "minItems": 2, "maxItems": 2, "items": {"type": "string", "minLength": 1}},
        column_role="columns"),
    "bootstrap_replications": TestParameter(
        f"Bootstrap resamples for how often each outcome recurs, default {DEFAULT_REPLICATIONS}.",
        "number", {"type": "integer", "minimum": 50, "maximum": 1000}),
    "seed": TestParameter(
        f"Bootstrap seed, default {DEFAULT_SEED}; the same seed and data give the same result.",
        "number", {"type": "integer", "minimum": 0}),
    "confidence_level": TestParameter(
        "Level of the conditional independence tests (independence when p is at least 1 minus it) and for "
        "calling an outcome determined (bootstrap share at least it), default 0.95.", "number",
        {"type": "number", "exclusiveMinimum": 0, "exclusiveMaximum": 1, **level_schema(CONFIDENCE)}),
}

ASSUMPTIONS = [
    "The variables follow a directed acyclic graph and every conditional independence in the data comes from "
    "it (faithfulness).",
    "No unmeasured common cause of two analysis variables and no selection on them: a measured common cause must "
    "be among the analysis columns.",
    "Rows are independent draws from one population; each test needs enough rows per cell for the chi-square "
    "approximation.",
    "Conditional independence alone cannot orient an edge that no collider or rule reaches: such an edge stays "
    "undirected, not decided by the order of the columns.",
]


def _classify(frame: pd.DataFrame, columns: list[str]) -> tuple[list[str], list[str], list[str]]:
    many, empty, constant = [], [], []
    for column in columns:
        series = frame[column]
        if pd.api.types.is_complex_dtype(series):
            many.append(column)
            continue
        distinct = bounded_distinct_count(series, limit=MAX_LEVELS + 1)
        if not distinct:
            empty.append(column)
        elif distinct == 1:
            constant.append(column)
        elif distinct > MAX_LEVELS:
            many.append(column)
    return many, empty, constant


def _names(items: list[str]) -> str:
    shown = items[:8]
    return ", ".join(shown) + (f" and {len(items) - len(shown)} more" if len(items) > len(shown) else "")


def _focus(focus: Any, columns: list[str]) -> list[tuple[str, str]]:
    if focus is None:
        return list(combinations(columns, 2))
    if not isinstance(focus, list) or len(focus) != 2 or focus[0] == focus[1] or any(
            column not in columns for column in focus):
        raise StatisticalTestContractError(
            f"discrete_causal_graph focus names two different analysis columns; got {focus!r}")
    return [(str(focus[0]), str(focus[1]))]


def check_columns(frame: pd.DataFrame, columns: list[str], focus: Any = None) -> list[str]:
    """Refuse what the test cannot take, naming the columns; return the constant columns, which have no edge."""
    if not MIN_COLUMNS <= len(columns) <= MAX_COLUMNS:
        raise StatisticalTestContractError(
            f"discrete_causal_graph takes {MIN_COLUMNS} to {MAX_COLUMNS} columns, got {len(columns)}")
    many, empty, constant = _classify(frame, columns)
    problems = []
    if many:
        problems.append(f"more than {MAX_LEVELS} distinct values: {_names(many)}; for continuous variables use "
                        "test.causal_direction")
    if empty:
        problems.append(f"no observed values: {_names(empty)}")
    if problems:
        raise StatisticalTestContractError("discrete_causal_graph needs discrete columns. " + ". ".join(problems))
    pairs = _focus(focus, columns)
    blocked = sorted({name for pair in pairs for name in pair if name in constant})
    if focus is not None and blocked:
        raise StatisticalTestContractError(
            f"discrete_causal_graph cannot relate a constant column: {_names(blocked)} has one value in every "
            "row, so these data cannot show it causing or being caused by any variable")
    if len(columns) - len(constant) < MIN_COLUMNS:
        raise StatisticalTestContractError(
            f"discrete_causal_graph needs two columns that vary; constant: {_names(constant)}")
    return constant


def _label(item: Any) -> Any:
    value = item.item() if isinstance(item, np.generic) else item
    return value if isinstance(value, (str, int, float, bool)) else str(value)


def _sample(frame: pd.DataFrame, columns: list[str], focus: Any):
    constant = check_columns(frame, columns, focus)
    if focus is None and len(columns) > MAX_UNFOCUSED_COLUMNS:
        raise StatisticalTestContractError(
            f"discrete_causal_graph reports every pair only for up to {MAX_UNFOCUSED_COLUMNS} columns; with "
            f"{len(columns)}, name the pair asked about in options.focus and keep every column in the graph")
    selected = frame if list(frame.columns) == columns else frame.loc[:, columns]
    rows = selected.dropna()
    dropped = int(len(selected) - len(rows))
    if len(rows) < MIN_ROWS:
        raise StatisticalTestContractError(
            f"discrete_causal_graph needs at least {MIN_ROWS} rows complete on every analysis column; "
            f"{len(rows)} remain after {dropped} with a missing value")
    if dropped:
        constant = check_columns(rows, columns, focus)
    varying = [column for column in columns if column not in constant]
    codes = np.empty((len(rows), len(varying)), dtype=np.uint8)
    levels, values = [], {}
    for index, column in enumerate(varying):
        code, uniques = pd.factorize(rows[column], sort=True)
        codes[:, index] = code
        levels.append(len(uniques))
        values[column] = [_label(item) for item in uniques]
    return codes, levels, varying, constant, dropped, values, _focus(focus, columns)


def check_frame(frame: pd.DataFrame, options: dict[str, Any]) -> str | None:
    """Raise for inputs the step refuses, before the person approves it; a valid call has no refusal to return."""
    _sample(frame, [str(column) for column in frame.columns], options.get("focus"))
    return None


def _edge(pdag: np.ndarray, a: int, b: int, first: str, second: str) -> str:
    forward, backward = pdag[a, b], pdag[b, a]
    if forward == 0 and backward == 0:
        return "no direct edge"
    if forward == 2:
        return f"{first} <-> {second} (conflicting orientations)"
    if forward == 1 and backward == 0:
        return f"{first} -> {second}"
    if forward == 0 and backward == 1:
        return f"{second} -> {first}"
    return f"{first} - {second} (direction not identified)"


def _reach(step: np.ndarray) -> np.ndarray:
    """reach[i, j]: a path of the given steps runs from i to j."""
    reach = step.copy()
    for middle in range(len(reach)):
        reach |= reach[:, [middle]] & reach[[middle], :]
    return reach


def _reaches(pdag: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    definite = (pdag == 1) & (pdag.T == 0)
    return _reach(definite), _reach(pdag != 0)


def _relation(definite, possible, a: int, b: int, first: str, second: str) -> str:
    forward, backward = bool(definite[a, b]), bool(definite[b, a])
    if forward != backward:
        return f"{first} causes {second}" if forward else f"{second} causes {first}"
    if not possible[a, b] and not possible[b, a]:
        return "neither causes the other"
    return "not identified"


def _outcomes(first: str, second: str) -> tuple[list[str], list[str]]:
    edges = [f"{first} -> {second}", f"{second} -> {first}", f"{first} - {second} (direction not identified)",
             f"{first} <-> {second} (conflicting orientations)", "no direct edge"]
    relations = [f"{first} causes {second}", f"{second} causes {first}", "neither causes the other",
                 "not identified"]
    return edges, relations


def _most_supported(shares: dict[str, float], estimate: str) -> str:
    return max(shares, key=lambda outcome: (shares[outcome], outcome == estimate))


def _g_test(codes, levels, x: int, y: int, given: list[int]) -> dict[str, Any]:
    statistic = g_square(codes, levels, x, y, given)
    df = (levels[x] - 1) * (levels[y] - 1) * int(np.prod([levels[s] for s in given], dtype=np.int64))
    return {"g_square": finite_or_none(statistic), "df": df,
            "p_value": finite_or_none(float(stats.chi2.sf(statistic, df))),
            "below_ten_rows_per_df": len(codes) < 10 * df}


def _graph(codes, levels, alpha):
    try:
        return pc_stable(codes, levels, alpha=alpha, neighbour_limit=NEIGHBOUR_LIMIT)
    except NeighbourhoodTooLarge as exc:
        return exc


def discrete_causal_graphs(frame: pd.DataFrame, columns: list[str], options: dict[str, Any]) -> list[dict[str, Any]]:
    codes, levels, varying, constant, dropped, values, pairs = _sample(frame, columns, options.get("focus"))
    count = len(codes)
    replications = int(options.get("bootstrap_replications") or DEFAULT_REPLICATIONS)
    seed = int(options["seed"]) if options.get("seed") is not None else DEFAULT_SEED
    level = float(options.get("confidence_level") or 0.95)
    alpha = 1 - level
    graph = _graph(codes, levels, alpha)
    if isinstance(graph, NeighbourhoodTooLarge):
        raise StatisticalTestContractError(
            f"discrete_causal_graph cannot check every separating set: {varying[graph.node]} has {graph.degree} "
            f"neighbours in the skeleton, more than {NEIGHBOUR_LIMIT}. Name fewer columns around it or raise the "
            "confidence level so that fewer edges remain")
    definite, possible = _reaches(graph.pdag)
    index = {column: position for position, column in enumerate(varying)}
    focus = [(first, second) for first, second in pairs if first in index and second in index]
    edge_counts = {pair: dict.fromkeys(_outcomes(*pair)[0], 0) for pair in focus}
    relation_counts = {pair: dict.fromkeys(_outcomes(*pair)[1], 0) for pair in focus}
    rng = np.random.default_rng(seed)
    completed = 0
    for start in range(0, replications, RESAMPLE_BATCH):
        batch = min(RESAMPLE_BATCH, replications - start)
        indices = np.stack([rng.integers(0, count, count) for _ in range(batch)])
        pdags, status = pc_stable_resamples(codes, levels, indices, alpha=alpha, neighbour_limit=NEIGHBOUR_LIMIT)
        for pdag in pdags[status == 0]:
            sure, maybe = _reaches(pdag)
            for first, second in focus:
                a, b = index[first], index[second]
                edge_counts[(first, second)][_edge(pdag, a, b, first, second)] += 1
                relation_counts[(first, second)][_relation(sure, maybe, a, b, first, second)] += 1
            completed += 1
    if completed < 0.9 * replications:
        raise StatisticalTestContractError(
            f"discrete_causal_graph cannot bootstrap the graph: {replications - completed} of {replications} "
            f"resamples left a node with more than {NEIGHBOUR_LIMIT} neighbours")
    edges = int(np.count_nonzero(np.triu((graph.pdag != 0) | (graph.pdag.T != 0))))
    directed = int(np.count_nonzero((graph.pdag == 1) & (graph.pdag.T == 0)))
    conflicts = int(np.count_nonzero(np.triu(graph.pdag == 2)))
    graph_summary = {"edges": edges, "directed_edges": directed, "undirected_edges": edges - directed - conflicts,
                     "conflicting_edges": conflicts, "ambiguous_triples": graph.ambiguous_triples,
                     "tests": graph.tests, "tests_below_ten_rows_per_df": graph.tests_below_min_rows,
                     "max_conditioning_size": graph.max_order, "constant_columns_without_edges": constant}
    results = []
    for first, second in focus:
        a, b = index[first], index[second]
        edge = _edge(graph.pdag, a, b, first, second)
        relation = _relation(definite, possible, a, b, first, second)
        edge_share = {key: value / completed for key, value in edge_counts[(first, second)].items()}
        relation_share = {key: value / completed for key, value in relation_counts[(first, second)].items()}
        separating = [varying[k] for k in range(len(varying))
                      if graph.sepsets[a, b, k] or graph.sepsets[b, a, k]]
        given = [index[name] for name in separating]
        marginal = _g_test(codes, levels, a, b, [])
        separated = _g_test(codes, levels, a, b, given) if edge == "no direct edge" else None
        edge_supported = _most_supported(edge_share, edge)
        relation_supported = _most_supported(relation_share, relation)
        determined = edge_share[edge] >= level
        if edge == "no direct edge":
            detail = (f"no direct edge between {first} and {second}: they are independent given "
                      f"{', '.join(separating) if separating else 'nothing'}")
        elif "not identified" in edge:
            detail = (f"{first} and {second} are adjacent, but the conditional independences fit either direction "
                      "equally: no collider or rule orients this edge")
        elif "conflicting" in edge:
            detail = f"{first} and {second} are adjacent; colliders orient the edge both ways, so it is not oriented"
        else:
            detail = f"{edge} is a direct edge relative to the analysis columns"
        conclusion = (f"{detail}, in {edge_share[edge]:.0%} of resamples, "
                      + ("determined" if determined else "not determined") + f" at the {level:.0%} level; "
                      f"causal relation: {relation} in {relation_share[relation]:.0%} of resamples, "
                      + ("determined" if relation_share[relation] >= level else "not determined")
                      + f" at the {level:.0%} level")
        if relation_supported != relation:
            conclusion += f" (most supported across resamples: {relation_supported})"
        results.append({
            "test_type": "discrete_causal_graph",
            "test_id": f"discrete_causal_graph:{first}:{second}",
            "source_id": f"statistical_tests.discrete_causal_graph.{first}.{second}",
            "variables": [first, second],
            "nobs": count,
            "rows_dropped_missing": dropped,
            "statistic": marginal["g_square"],
            "p_value": marginal["p_value"],
            "effect": {
                "direct_edge": None if edge == "no direct edge" else edge,
                "conclusion": conclusion,
                "direction_determined": determined and "->" in edge and "<->" not in edge,
                "most_supported_edge": edge_supported,
                "most_supported_edge_determined": edge_share[edge_supported] >= level,
                "causal_relation": relation_supported,
                "causal_relation_determined": relation_share[relation_supported] >= level,
                "causal_relation_estimate": relation,
                "causal_relation_share": {key: finite_or_none(value) for key, value in relation_share.items()},
                "bootstrap_share": {key: finite_or_none(value) for key, value in edge_share.items()},
                "bootstrap": {"replications": completed, "seed": seed, "resample_rows": count,
                              "method": "nonparametric bootstrap"},
                "separating_set": separating if edge == "no direct edge" else None,
                "separating_test": separated,
                "marginal_test": marginal,
                "confidence_level": level,
                "graph": graph_summary,
                "graph_context": [column for column in columns if column not in (first, second)],
                "levels": {first: values[first], second: values[second]},
                "method": "PC-stable with conservative collider detection and conflict marking (pcalg pc, "
                          "conservative = TRUE, solve.confl = TRUE); G-square conditional independence tests",
            },
            "assumptions": ASSUMPTIONS,
        })
    return results


def left_out_candidates(source: pd.DataFrame, columns: list[str]) -> dict[str, Any]:
    """The source's discrete columns that the graph does not hold, and how many more it can take.

    A measured common cause left out of the graph can leave an edge the full graph removes, and a collider left
    out can leave an edge undirected; each is listed for the person and the Agent to add or to rule out.
    """
    left_out = [str(column) for column in source.columns if column not in columns
                and 2 <= bounded_distinct_count(source[column], limit=MAX_LEVELS + 1) <= MAX_LEVELS]
    return {"left_out_columns": left_out[:MAX_COLUMNS], "left_out_count": len(left_out),
            "graph_room": MAX_COLUMNS - len(columns)}

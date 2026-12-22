"""Direct causal effects among continuous variables: DirectLiNGAM (Shimizu et al. 2011, JMLR 12).

A linear non-Gaussian acyclic model writes each variable as a linear function of the
variables before it in a causal order plus an independent non-Gaussian disturbance.
DirectLiNGAM finds that order one variable at a time: among the remaining variables it
takes the most exogenous one, removes it from the rest by regression, and repeats. A
variable x_i is scored against each other remaining x_j with the pairwise likelihood
ratio of Hyvarinen and Smith (2013, JMLR 14), in the form python-lingam uses (measure
"pwling"):

    d(i, j) = H(x_j) + H(r_i|j) - H(x_i) - H(r_j|i),    M(i) = -sum_j min(0, d(i, j))^2,

where r_i|j is the standardized residual of x_i on x_j and H is the differential entropy
of a unit-variance variable, approximated by the maximum-entropy expansion (Hyvarinen
1998, NIPS 10, eq. 7):

    H(u) = (1 + log 2 pi) / 2 - k1 (E log cosh u - gamma)^2 - k2 (E u exp(-u^2/2))^2,
    k1 = 79.047, k2 = 7.4129, gamma = 0.37457.

Given the order, each variable is regressed by OLS on all variables before it; an edge
j -> i is kept when the Holm-adjusted two-sided t-test p-value of its coefficient, across
every candidate edge of the graph, is below 1 - confidence_level. (python-lingam prunes
with an adaptive lasso instead; this module uses the t-test so its edges carry p-values.)
Because every named variable is in the graph, a dependence between two variables that
runs through another named variable gives no direct edge between them.

A variable causes another when a directed path of kept edges runs from it to the other: its
total effect, the entry of (I - B)^-1 for the kept coefficients B, is then nonzero (Wright's
path rule). Two variables with no such path either way have no causal relationship in the
graph, though they may share a cause. The acyclic graph cannot show a two-way relation.

Uncertainty is the bootstrap share of resamples in which each outcome for a pair recurs, for
the direct edge (a -> b, b -> a, no direct edge) and for the causal relation (a causes b,
b causes a, neither); an outcome is reported as determined only when its share reaches the
confidence level. The most supported outcome is the one with the largest share. A direct edge
is a cause relative to the analysis columns, the edge of the causal graph over them; it is
what a question about which of two measured variables causes the other is answered with. Above MAX_RESAMPLE_ROWS rows each resample draws that
many rows, and the result says so: the shares then describe samples of that size.

The computation is vectorized NumPy: the order search costs O(p^3 n) for p variables and
n rows, no per-row Python, the same footing as the sibling families in statistical_test_*.

Discrete inputs are refused, not fitted. When every non-continuous column has at least two
values and nothing else blocks the call, the result is a refusal that names the incompatible
columns and the non-causal alternatives: test.chi_square (and test.fisher_exact for two binary
columns) for two discrete columns, test.t_tests or test.anova with test.nonparametric for one
discrete and one continuous column. No graph is fitted, and a refusal is no evidence for any
graph outcome.
"""

from __future__ import annotations

import math
from itertools import combinations
from typing import Any

import numpy as np
import pandas as pd
from scipy import stats

from .contracts.common.field_semantics import CONFIDENCE, level_schema
from .data_v2 import all_finite, bounded_distinct_count
from .statistical_test_requests import TestParameter
from .statistical_test_values import StatisticalTestContractError, finite_or_none

K1, K2, GAMMA = 79.047, 7.4129, 0.37457
MIN_ROWS = 30
MIN_COLUMNS = 2
MIN_DISTINCT = 3
MAX_COLUMNS = 20
DEFAULT_REPLICATIONS = 100
DEFAULT_SEED = 20130101
MAX_RESAMPLE_ROWS = 5_000

CAUSAL_DIRECTION_SUMMARY = (
    f"DirectLiNGAM direct edges and paths. Requires 2 to {MAX_COLUMNS} continuous numeric columns "
    f"with at least three distinct values each and {MIN_ROWS} complete rows."
)

CAUSAL_DIRECTION_PARAMETERS = {
    "focus": TestParameter(
        "The two columns asked about; only their pair is reported. The graph is still estimated over every "
        "analysis column, so list every measured variable that could be a common cause there.",
        "list", {"type": "array", "minItems": 2, "maxItems": 2, "items": {"type": "string", "minLength": 1}},
        column_role="columns"),
    "bootstrap_replications": TestParameter(
        f"Bootstrap resamples for how often each outcome recurs, default {DEFAULT_REPLICATIONS}.",
        "number", {"type": "integer", "minimum": 50, "maximum": 1000}),
    "seed": TestParameter(
        f"Bootstrap seed, default {DEFAULT_SEED}; the same seed and data give the same result.",
        "number", {"type": "integer", "minimum": 0}),
    "confidence_level": TestParameter(
        "Level for keeping an edge (Holm-adjusted p below 1 minus it) and for calling an outcome determined "
        "(bootstrap share at least it), default 0.95.", "number",
        {"type": "number", "exclusiveMinimum": 0, "exclusiveMaximum": 1, **level_schema(CONFIDENCE)}),
}

ASSUMPTIONS = [
    "Each variable is a linear function of the variables that cause it plus an independent disturbance.",
    "The disturbances are continuous and not Gaussian; the closer to Gaussian (negentropy near 0), the weaker the "
    "evidence for an order.",
    "No unmeasured common cause of two named variables, no feedback and no selection on them: a measured "
    "common cause must be among the analysis columns.",
    "Rows are independent draws from one population.",
]


def _negentropies(columns: np.ndarray) -> np.ndarray:
    """Negentropy of each standardized column of a 2-D array (rows are observations)."""
    log_cosh = np.logaddexp(columns, -columns) - math.log(2.0)
    first = log_cosh.mean(axis=0) - GAMMA
    second = (columns * np.exp(-columns * columns / 2)).mean(axis=0)
    return K1 * first * first + K2 * second * second


def _standardized(values: np.ndarray) -> np.ndarray:
    return (values - values.mean(axis=0)) / values.std(axis=0)


def _scores(data: np.ndarray) -> np.ndarray:
    """M(i) for each column: the larger, the more exogenous."""
    standard = _standardized(data)
    count = standard.shape[1]
    rho = np.clip(standard.T @ standard / len(standard), -1.0, 1.0)
    own = _negentropies(standard)
    residual = np.zeros((count, count))
    for index in range(count):
        others = [other for other in range(count) if other != index]
        scale = np.sqrt(1 - rho[index, others] ** 2)
        residual[index, others] = _negentropies(
            (standard[:, [index]] - rho[index, others] * standard[:, others]) / scale)
    difference = own[:, None] + residual.T - own[None, :] - residual
    np.fill_diagonal(difference, 0.0)
    return -np.sum(np.minimum(0.0, difference) ** 2, axis=1)


def causal_order(data: np.ndarray) -> list[int]:
    remaining = list(range(data.shape[1]))
    work = data - data.mean(axis=0)
    order: list[int] = []
    while len(remaining) > 1:
        chosen = remaining[int(np.argmax(_scores(work[:, remaining])))]
        order.append(chosen)
        remaining.remove(chosen)
        source = work[:, chosen]
        slopes = (source @ work[:, remaining]) / (source @ source)
        work[:, remaining] -= source[:, None] * slopes
    return order + remaining


def _holm(p_values: np.ndarray) -> np.ndarray:
    ranked = np.argsort(p_values)
    adjusted = np.empty_like(p_values)
    running = 0.0
    total = len(p_values)
    for rank, index in enumerate(ranked):
        running = max(running, min(1.0, (total - rank) * p_values[index]))
        adjusted[index] = running
    return adjusted


def _edges(data: np.ndarray, order: list[int]) -> tuple[np.ndarray, np.ndarray]:
    """OLS coefficient of each later variable (row) on each earlier one (column), and its Holm p-value."""
    rows, count = data.shape
    coefficient = np.zeros((count, count))
    p_value = np.ones((count, count))
    cells, raw = [], []
    for position in range(1, count):
        target, causes = order[position], order[:position]
        design = np.column_stack((np.ones(rows), data[:, causes]))
        q, r = np.linalg.qr(design)
        beta = np.linalg.solve(r, q.T @ data[:, target])
        residual = data[:, target] - design @ beta
        freedom = rows - design.shape[1]
        variance = residual @ residual / freedom
        inverse = np.linalg.inv(r)
        errors = np.sqrt(variance * np.sum(inverse * inverse, axis=1))
        for slot, cause in enumerate(causes, start=1):
            coefficient[target, cause] = beta[slot]
            statistic = beta[slot] / errors[slot] if errors[slot] > 0 else math.inf
            cells.append((target, cause))
            raw.append(2 * stats.t.sf(abs(statistic), freedom))
    for (target, cause), adjusted in zip(cells, _holm(np.asarray(raw))):
        p_value[target, cause] = adjusted
    return coefficient, p_value


def _graph(data: np.ndarray, alpha: float) -> tuple[list[int], np.ndarray, np.ndarray]:
    order = causal_order(data)
    coefficient, p_value = _edges(data, order)
    return order, np.where(p_value < alpha, coefficient, 0.0), p_value


def _reach(kept: np.ndarray) -> np.ndarray:
    """reach[effect, cause]: a directed path of kept edges runs from cause to effect."""
    reach = kept != 0
    for middle in range(len(reach)):
        reach = reach | (reach[:, [middle]] & reach[[middle], :])
    return reach


def _total_effects(kept: np.ndarray) -> np.ndarray:
    """Total effect of each cause (column) on each effect (row) through every directed path."""
    return np.linalg.inv(np.eye(len(kept)) - kept) - np.eye(len(kept))


def _relation(shares: dict[str, float], estimate: str) -> str:
    return max(shares, key=lambda outcome: (shares[outcome], outcome == estimate))


def _relation_sentence(shares: dict[str, float], estimate: str, level: float) -> str:
    supported = _relation(shares, estimate)
    others = ", ".join(f"{outcome} {share:.0%}" for outcome, share in shares.items() if outcome != supported)
    path = "no directed path" if supported == "neither causes the other" else "a directed path"
    sentence = (f"{supported} ({path}) in {shares[supported]:.0%} of resamples, "
                + ("determined" if shares[supported] >= level else "the most supported but not determined")
                + f" at the {level:.0%} level ({others})")
    if supported != estimate:
        sentence += f"; full-sample estimate {estimate}"
    return sentence


def _edge_sentence(shares: dict[str, float], supported: str, level: float, conditioned: bool) -> str:
    others = ", ".join(f"{outcome} {share:.0%}" for outcome, share in shares.items() if outcome != supported)
    return (f"most supported direct edge{' in the joint graph' if conditioned else ''}: {supported} in "
            f"{shares[supported]:.0%} of resamples, "
            + ("determined" if shares[supported] >= level else "not determined")
            + f" at the {level:.0%} level ({others})")


class DiscreteInputs(StatisticalTestContractError):
    """The request is valid but its columns rule out the continuous estimator."""

    def __init__(self, reason, incompatible):
        super().__init__(reason)
        self.incompatible = incompatible

    def refusal(self, columns, focus, categorical, binary, *, discrete_graph=False):
        pair = focus or columns
        groups = [c for c in pair if c in self.incompatible and c in categorical]
        choices = ["test.discrete_causal_graph"] if discrete_graph else []
        if len(pair) == 2 and len(groups) == 2:
            choices.append("test.chi_square")
            if all(c in binary for c in groups):
                choices.append("test.fisher_exact")
        elif len(pair) == 2 and len(groups) == 1 and sum(c in self.incompatible for c in pair) == 1:
            choices.extend(["test.t_tests" if groups[0] in binary else "test.anova", "test.nonparametric"])
        return {"test_type": "causal_direction", "status": "refused", "variables": columns,
                "incompatible_columns": self.incompatible, "reason": str(self),
                "alternatives": choices or ["statistical.explore"],
                "warnings": ["No graph was fitted. Descriptions, associations and group comparisons cannot identify direction"
                             + ("; test.discrete_causal_graph fits a graph over these discrete columns." if discrete_graph
                                else ".")],
                "assumptions": [CAUSAL_DIRECTION_SUMMARY]}


def check_columns(frame: pd.DataFrame, columns: list[str], *, focus: Any = None) -> None:
    """Classify each input once and report incompatible focus variables before other blockers."""
    nonnumeric, empty, constant, binary = [], [], [], []
    for column in columns:
        series = frame[column]
        if (not pd.api.types.is_numeric_dtype(series) or pd.api.types.is_bool_dtype(series)
                or pd.api.types.is_complex_dtype(series)):
            nonnumeric.append(column)
            continue
        distinct = bounded_distinct_count(series)
        if not distinct:
            empty.append(column)
        elif distinct == 1:
            constant.append(column)
        elif distinct < MIN_DISTINCT:
            binary.append(column)

    def names(items):
        limit = MAX_COLUMNS if len(columns) <= MAX_COLUMNS else 8
        suffix = f" and {len(items) - limit} more" if len(items) > limit else ""
        return ", ".join(items[:limit]) + suffix

    problems = []
    if isinstance(focus, list) and len(focus) == 2:
        blocked = [name for name in focus if isinstance(name, str)
                   and (name in nonnumeric or name in empty or name in constant or name in binary)]
        if blocked:
            problems.append("Incompatible focus: " + names(blocked))
    if nonnumeric:
        problems.append("not numeric: " + names(nonnumeric))
    if empty:
        problems.append("no observed values: " + names(empty))
    if constant:
        problems.append("constant (one value in every row): " + names(constant)
                        + ". With no variation in a variable, these data cannot show it causing or being caused by any variable")
    if binary:
        problems.append("binary (two distinct values): " + names(binary))
        if len(binary) > 1:
            problems.append("Two binary variables alone do not identify direction. For a binary pair use "
                            "test.chi_square for association and distinguish the mechanism from the evidence")
    if not MIN_COLUMNS <= len(columns) <= MAX_COLUMNS:
        problems.append(f"causal_direction takes {MIN_COLUMNS} to {MAX_COLUMNS} numeric columns, got {len(columns)}")
    if problems:
        reason = "causal_direction needs continuous variables. " + ". ".join(problems) + ". Keep the requested scope intact."
        if (not empty and not constant and MIN_COLUMNS <= len(columns) <= MAX_COLUMNS
                and all(frame[c].dtype.kind in "bOUS" and bounded_distinct_count(frame[c], limit=2) == 2
                        for c in nonnumeric)):
            if focus is not None:
                _focus(focus, columns)
            raise DiscreteInputs(reason, nonnumeric + binary)
        raise StatisticalTestContractError(reason)


def left_out_candidates(source: pd.DataFrame, columns: list[str]) -> dict[str, Any]:
    """The source's continuous columns that the graph does not hold, and how many more the graph can take.

    A direct edge is relative to the columns in the graph: a measured common cause left out of it can
    put an edge where the full graph has none. Each is listed for the person and the Agent to add or to
    rule out (an identifier, a value recorded after both variables).
    """
    left_out = [str(column) for column in source.columns if column not in columns
                and pd.api.types.is_numeric_dtype(source[column]) and not pd.api.types.is_bool_dtype(source[column])
                and bounded_distinct_count(source[column]) >= MIN_DISTINCT]
    shown = left_out[:MAX_COLUMNS]
    return {"left_out_columns": shown, "left_out_count": len(left_out),
            "graph_room": MAX_COLUMNS - len(columns)}


def check_frame(frame: pd.DataFrame, options: dict[str, Any], *, on_refusal=str) -> str | dict | None:
    """Return a statistical refusal for a valid call. Invalid inputs still raise."""
    try:
        _analysis_sample(frame, [str(column) for column in frame.columns], options.get("focus"))
    except DiscreteInputs as exc:
        return on_refusal(exc)


def _focus(focus: Any, columns: list[str]) -> list[tuple[str, str]]:
    if focus is None:
        return list(combinations(columns, 2))
    if not isinstance(focus, list) or len(focus) != 2 or focus[0] == focus[1] or any(
            column not in columns for column in focus):
        raise StatisticalTestContractError(
            f"causal_direction focus names two different analysis columns; got {focus!r}")
    return [(str(focus[0]), str(focus[1]))]


def _collinear(data: np.ndarray, columns: list[str]) -> None:
    with np.errstate(over="ignore", invalid="ignore", divide="ignore"):
        correlation = np.corrcoef(data, rowvar=False)
    for left, right in combinations(range(len(columns)), 2):
        if not (np.isfinite(correlation[left, left]) and np.isfinite(correlation[right, right])
                and np.isfinite(correlation[left, right])):
            raise StatisticalTestContractError(
                f"causal_direction cannot compute a finite correlation for {columns[left]} and {columns[right]}. "
                "Check the measurement scales.")
        if 1 - abs(correlation[left, right]) < 1e-12:
            raise StatisticalTestContractError(
                f"causal_direction cannot orient {columns[left]} and {columns[right]}: they are an exact linear "
                "function of each other, so neither residual exists")


def _analysis_sample(frame: pd.DataFrame, columns: list[str], focus: Any):
    check_columns(frame, columns, focus=focus)
    pairs = _focus(focus, columns)
    selected = frame if list(frame.columns) == columns else frame.loc[:, columns]
    rows = selected.dropna()
    dropped = int(len(frame) - len(rows))
    count = len(rows)
    if count < MIN_ROWS:
        raise StatisticalTestContractError(
            f"causal_direction needs at least {MIN_ROWS} rows complete on every analysis column; "
            f"{count} remain after {dropped} with a missing value")
    data = rows.to_numpy(dtype=float)
    if not all_finite(data):
        invalid = [column for column, values in zip(columns, data.T) if not all_finite(values)]
        raise StatisticalTestContractError(
            f"causal_direction found non-finite values in {', '.join(invalid)} on {count} complete rows. "
            "Check the source values before fitting.")
    if dropped or any(dtype.kind != "f" or dtype.itemsize > 8 for dtype in rows.dtypes):
        try:
            check_columns(pd.DataFrame(data, columns=columns, copy=False), columns, focus=focus)
        except StatisticalTestContractError as exc:
            raise StatisticalTestContractError(
                f"On {count} complete rows ({dropped} missing rows excluded), {exc}") from exc
    _collinear(data, columns)
    return data, dropped, pairs


def causal_directions(frame: pd.DataFrame, columns: list[str], options: dict[str, Any]) -> list[dict[str, Any]]:
    data, dropped, pairs = _analysis_sample(frame, columns, options.get("focus"))
    count = len(data)
    replications = int(options.get("bootstrap_replications") or DEFAULT_REPLICATIONS)
    seed = int(options["seed"]) if options.get("seed") is not None else DEFAULT_SEED
    level = float(options.get("confidence_level") or 0.95)
    alpha = 1 - level
    order, kept, p_value = _graph(data, alpha)
    coefficient = _edges(data, order)[0]
    size = min(count, MAX_RESAMPLE_ROWS)
    rng = np.random.default_rng(seed)
    recurring = np.zeros((len(columns), len(columns)))
    connected = np.zeros((len(columns), len(columns)))
    completed = 0
    with np.errstate(divide="ignore", invalid="ignore"):
        for _ in range(replications):
            sample = data[rng.integers(0, count, size)]
            if np.any(np.ptp(sample, axis=0) == 0):
                continue
            try:
                resampled = _graph(sample, alpha)[1]
            except np.linalg.LinAlgError:
                continue
            if not np.all(np.isfinite(resampled)):
                continue
            recurring += resampled != 0
            connected += _reach(resampled)
            completed += 1
    if completed < 0.9 * replications:
        raise StatisticalTestContractError(
            f"causal_direction cannot bootstrap the graph: {replications - completed} of {replications} resamples "
            "left a column constant or collinear; a column has too few distinct values")
    share = recurring / completed
    path_share = connected / completed
    reach = _reach(kept)
    total = _total_effects(kept)
    names = [columns[index] for index in order]
    negentropy = _negentropies(_standardized(data))
    position = {index: rank for rank, index in enumerate(order)}
    results = []
    for first, second in pairs:
        a, b = columns.index(first), columns.index(second)
        forward, backward = f"{first} -> {second}", f"{second} -> {first}"
        cause, effect = (a, b) if position[a] < position[b] else (b, a)
        edge = (forward if kept[b, a] else backward) if kept[b, a] or kept[a, b] else None
        shares = {forward: float(share[b, a]), backward: float(share[a, b])}
        shares["no direct edge"] = max(0.0, 1.0 - shares[forward] - shares[backward])
        reported = edge or "no direct edge"
        determined = shares[reported] >= level
        others = [column for column in columns if column not in (first, second)]
        controls = [name for name in names[:position[effect]] if name != columns[cause]]
        given = f" controlling for {', '.join(controls)}" if controls else ""
        causes, caused = f"{first} causes {second}", f"{second} causes {first}"
        relation_shares = {causes: float(path_share[b, a]), caused: float(path_share[a, b]),
                           "neither causes the other": float((completed - connected[b, a] - connected[a, b]) / completed)}
        relation_estimate = causes if reach[b, a] else caused if reach[a, b] else "neither causes the other"
        supported = _relation(relation_shares, relation_estimate)
        if edge and determined:
            conclusion = f"{edge} is a direct effect{given}, in {shares[reported]:.0%} of resamples"
        elif edge:
            conclusion = (f"the estimate is {edge}{given}, but only {shares[reported]:.0%} of resamples agree: "
                          f"not determined at the {level:.0%} level")
        elif determined:
            conclusion = (f"no direct effect between {first} and {second}{given}, in {shares[reported]:.0%} of "
                          "resamples; any dependence between them runs through the other variables"
                          if others else f"no direct effect between {first} and {second}, in "
                          f"{shares[reported]:.0%} of resamples")
        else:
            conclusion = (f"no direct effect estimated between {first} and {second}{given}, but only "
                          f"{shares[reported]:.0%} of resamples agree: not determined at the {level:.0%} level")
        edge_supported = _relation(shares, reported)
        conclusion = (_edge_sentence(shares, edge_supported, level, bool(others)) + "; " + conclusion
                      + "; causal relation: " + _relation_sentence(relation_shares, relation_estimate, level))
        dependence = stats.pearsonr(data[:, a], data[:, b])
        results.append({
            "test_type": "causal_direction",
            "test_id": f"causal_direction:{first}:{second}",
            "source_id": f"statistical_tests.causal_direction.{first}.{second}",
            "variables": [first, second],
            "nobs": count,
            "rows_dropped_missing": dropped,
            "statistic": finite_or_none(coefficient[effect, cause]),
            "p_value": finite_or_none(p_value[effect, cause]),
            "effect": {
                "direct_edge": edge,
                "conclusion": conclusion,
                "direction_determined": determined,
                "most_supported_edge": edge_supported,
                "most_supported_edge_determined": shares[edge_supported] >= level,
                "causal_relation": supported,
                "causal_relation_determined": relation_shares[supported] >= level,
                "causal_relation_estimate": relation_estimate,
                "causal_relation_share": {key: finite_or_none(value) for key, value in relation_shares.items()},
                "total_effect": finite_or_none(total[effect, cause]),
                "coefficient": finite_or_none(kept[effect, cause] if edge else coefficient[effect, cause]),
                "candidate": f"{columns[cause]} -> {columns[effect]} (earlier in the causal order)",
                "p_value_holm": finite_or_none(p_value[effect, cause]),
                "confidence_level": level,
                "bootstrap_share": {key: finite_or_none(value) for key, value in shares.items()},
                "bootstrap": {"replications": completed, "seed": seed, "resample_rows": size,
                              "method": "nonparametric bootstrap" if size == count else
                              f"resamples of {size} of the {count} rows; shares describe samples of that size"},
                "causal_order": names,
                "graph_context": others,
                "conditioned_on": controls,
                "dependence": {"pearson_r": finite_or_none(dependence.statistic),
                               "p_value": finite_or_none(dependence.pvalue)},
                "negentropy": {first: finite_or_none(negentropy[a]), second: finite_or_none(negentropy[b]),
                               "note": "0 for a Gaussian variable; the order is identified only through "
                                       "non-Gaussian disturbances"},
                "method": "DirectLiNGAM (Shimizu et al. 2011) with the pairwise likelihood-ratio measure; edges "
                          "kept by Holm-adjusted OLS t-tests on causal predecessors",
            },
            "assumptions": ASSUMPTIONS,
        })
    return results

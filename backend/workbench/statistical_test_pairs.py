"""Automatic pairwise scan tests (correlations, group comparisons, contingency tables), multiple-testing correction and summary rows."""

from __future__ import annotations

import contextvars
import math
from typing import Any
import numpy as np
import pandas as pd
from scipy import special, stats

from . import native_kendall, native_math
from .data_v2 import all_finite, bounded_distinct_count, complete_cases, group_positions, missing_count, numeric_crosstab
from .statistical_test_values import CATEGORY_MAX_UNIQUE, _safe_float, adjust_test_family, group_labels, incomplete_groups, require_real_values
from .statistical_test_kernels import (
    anova_inference, attach_joint_probability, attach_t_probability, correlation_log_tail, mann_whitney_log_tail,
    welch_inference,
)
from .contracts.model.presentation import tail_fields
from .contracts.model.result_versions import fit_policy
from .econometrics.normalize import store_log_tail
from .econometrics.fit_support import ContrastError, linear_origins, relative_frame, restore_mean


def _is_numeric(series: pd.Series) -> bool:
    return bool(pd.api.types.is_numeric_dtype(series))


def _non_null_unique(series: pd.Series, *, limit: int = 2) -> int:
    """Stop once the constancy or category decision is known."""
    return bounded_distinct_count(series, limit=limit)  # dropna=True already; no copy of the column


def _categorical_cardinality(series: pd.Series) -> int | None:
    unique = _non_null_unique(series, limit=CATEGORY_MAX_UNIQUE + 1)
    if 2 <= unique <= CATEGORY_MAX_UNIQUE and (
        not _is_numeric(series) or unique < len(series) - missing_count(series)
    ):
        return unique
    return None


def _pairwise(frame: pd.DataFrame, columns: list[str]) -> pd.DataFrame:
    deduped = list(dict.fromkeys(columns))
    available = [c for c in deduped if c in frame.columns]
    return complete_cases(frame, available)


def _as_series(df: pd.DataFrame, column: str) -> pd.Series | None:
    result = df[column]
    if isinstance(result, pd.DataFrame):
        if result.shape[1] == 0:
            return None
        return result.iloc[:, 0]
    if isinstance(result, pd.Series):
        return result
    return None


class _PreparedGroups:
    """Preparation for one outcome/group pair; no statistical result is cached.

    Keep the pre-dropna conversion separately: ANOVA/Kruskal effect summaries
    originally used pandas skipna on that Series, not a repacked sample.
    The owning loop releases this object before advancing to its next pair.
    """

    def __init__(self, frame: pd.DataFrame, outcome: str, group: str) -> None:
        self.pair = _pairwise(frame, [outcome, group])
        self.issue = None
        self.origin = 0
        if outcome != group and outcome in self.pair and self.pair.columns.is_unique:
            origins = linear_origins(self.pair, [outcome])
            try:
                self.pair = relative_frame(self.pair, origins)
                self.origin = origins.get(outcome, 0)
            except ContrastError as error:
                self.issue = str(error)
        self.group_series = _as_series(self.pair, group)
        self.labels = ([] if self.group_series is None else
                       sorted(self.group_series.unique().tolist(), key=str))
        self.outcome = outcome
        # Index by label position; raw labels with equal str() forms stay distinct.
        self._positions = None
        self._numeric: dict[int, pd.Series] = {}
        self._samples: dict[int, pd.Series] = {}

    @property
    def display_labels(self):
        return group_labels(self.labels) if fit_policy() >= 7 else self.labels

    def unavailable(self, name):
        return {"test_type": name, "test_id": f"{name}:{self.outcome}:{self.group_series.name}",
                "outcome": self.outcome, "group": self.group_series.name,
                "statistic": None, "p_value": None, "nobs": len(self.pair),
                "effect": {}, "warnings": [self.issue]}

    def numeric(self, index: int) -> pd.Series:
        if index not in self._numeric:
            if not self._numeric:
                self._positions = group_positions(self.group_series, self.labels, False)
            if self._positions is None:
                values = self.pair.loc[self.group_series == self.labels[index], self.outcome]
            else:
                values = self.pair[self.outcome].iloc[self._positions[index]]
            self._numeric[index] = pd.to_numeric(values, errors="coerce")
            if fit_policy() >= 7:
                require_real_values(self._numeric[index], f"{self.outcome} by {self.group_series.name}, group {self.labels[index]}")
            if len(self._numeric) == len(self.labels):
                self._positions = None
        return self._numeric[index]

    def sample(self, index: int) -> pd.Series:
        if index not in self._samples:
            self._samples[index] = self.numeric(index).dropna()
        return self._samples[index]


def _prepare_correlation_pair(
    frame: pd.DataFrame, left: str, right: str, *, complete_constancy: dict[str, bool] | None = None,
) -> tuple[pd.DataFrame, bool]:
    pair = _pairwise(frame, [left, right])
    if len(pair) < 3:
        return pair, False
    if complete_constancy is None or len(pair) != len(frame):
        return pair, _non_null_unique(pair[left]) < 2 or _non_null_unique(pair[right]) < 2
    for column in (left, right):
        if column not in complete_constancy:
            complete_constancy[column] = _non_null_unique(pair[column]) < 2
        if complete_constancy[column]:
            return pair, True
    return pair, False


def _correlation_tail(row):
    r, p = row["statistic"], row["p_value"]
    if fit_policy() >= 7 and p is not None and p < np.finfo(float).tiny and r is not None and 0 < abs(r) < 1:
        store_log_tail(row, correlation_log_tail(r, row["nobs"]))
    return row


def _pearson(
    frame: pd.DataFrame, left: str, right: str, *,
    prepared: tuple[pd.DataFrame, bool] | None = None,
) -> dict[str, Any] | None:
    pair, constant_input = prepared if prepared is not None else _prepare_correlation_pair(frame, left, right)
    if len(pair) < 3:
        return None
    warning = "CORRELATION_CONSTANT_INPUT" if constant_input else None
    if not warning:
        try:
            pair = relative_frame(pair, linear_origins(pair, [left, right]))
        except ContrastError as error:
            warning = str(error)
    if warning:
        return {
            "test_id": f"correlation:{left}:{right}",
            "test_type": "pearson_correlation",
            "variables": [left, right],
            "nobs": int(len(pair)),
            "statistic": None,
            "p_value": None,
            "effect": {"r": None},
            "warnings": [warning],
            "source_id": f"statistical_tests.correlations.{left}.{right}",
        }
    statistic, p_value = stats.pearsonr(pair[left], pair[right])
    if np.isfinite(p_value) and not 0 <= p_value <= 1 and abs(statistic) < 1:
        df = len(pair) - 2
        t = abs(statistic) * np.sqrt(df / ((1 - statistic) * (1 + statistic)))
        p_value = 2 * stats.t.sf(t, df)
        if not 0 <= p_value <= 1:
            raise ValueError("Pearson correlation produced an invalid two-sided probability")
    return _correlation_tail({
        "test_id": f"correlation:{left}:{right}",
        "test_type": "pearson_correlation",
        "variables": [left, right],
        "nobs": int(len(pair)),
        "statistic": _safe_float(statistic),
        "p_value": _safe_float(p_value),
        "effect": {"r": _safe_float(statistic)},
        "warnings": [],
        "source_id": f"statistical_tests.correlations.{left}.{right}",
    })


def _rank_correlations(frame: pd.DataFrame, left: str, right: str, *, check_cancel=None,
                       rank_cache: dict | None = None, kendall_pool=None, rank_kernel=None,
                       prepared: tuple[pd.DataFrame, bool] | None = None) -> list[Any]:
    """Spearman and Kendall rows of a pair.

    With kendall_pool (an executor) the Kendall row is a Future of that row: the native count
    releases the GIL, so it runs while the caller goes on with the next tests.
    """
    if check_cancel is not None:
        check_cancel()
    pair, constant_input = prepared if prepared is not None else _prepare_correlation_pair(frame, left, right)
    if len(pair) < 3:
        return []
    origins = linear_origins(pair, [left, right])
    if origins:
        try:
            pair = relative_frame(pair, origins)
        except ContrastError:
            pair = pair.assign(**{name: pair[name].rank() for name in origins})
    rows: list[dict[str, Any]] = []
    if constant_input:
        warning_codes = ["CORRELATION_CONSTANT_INPUT"]
    else:
        warning_codes = []
    if constant_input:
        statistic, p_value = None, None
        spearman_computation = {"engine": "not-computed", "reason": "constant-input"}
    elif rank_kernel is not None:
        (statistic, p_value), (tau, tau_p) = rank_kernel(pair[left], pair[right])
        spearman_computation = {"engine": "rust-stats-core", "reason": None}
    else:
        whole_columns = len(pair) == len(frame) and frame.columns.is_unique and left != right
        spearman_outcome = native_math.evaluate_spearman(
            pair[left].to_numpy(copy=False), pair[right].to_numpy(copy=False),
            check_cancel=check_cancel,
            rank_keys=(left, right) if whole_columns else None, rank_cache=rank_cache,
        )
        statistic, p_value = spearman_outcome.statistic, spearman_outcome.pvalue
        spearman_computation = {"engine": spearman_outcome.engine, "reason": spearman_outcome.reason}
    rows.append(_correlation_tail({
        "test_id": f"spearman_correlation:{left}:{right}",
        "test_type": "spearman_correlation",
        "variables": [left, right],
        "nobs": int(len(pair)),
        "statistic": _safe_float(statistic),
        "p_value": _safe_float(p_value),
        "effect": {"rho": _safe_float(statistic)},
        "warnings": warning_codes,
        "source_id": f"statistical_tests.rank_correlations.spearman.{left}.{right}",
        "computation": spearman_computation,
    }))
    if check_cancel is not None:
        check_cancel()
    if constant_input:
        rows.append(_kendall_row(left, right, len(pair), warning_codes, None))
    else:
        args = (left, right, len(pair), warning_codes, pair[left].to_numpy(copy=False), pair[right].to_numpy(copy=False))
        if rank_kernel is not None:
            outcome = native_kendall.KendallOutcome(tau, tau_p, "rust-stats-core", None)
            rows.append(_evaluated_kendall_row(*args, outcome))
        elif kendall_pool is None:
            rows.append(_evaluated_kendall_row(*args))
        else:
            rows.append(kendall_pool.submit(contextvars.copy_context().run, _evaluated_kendall_row, *args))
    if check_cancel is not None:
        check_cancel()
    if rank_kernel is not None:
        for row in rows:
            row["numerical_engine_version"] = "v2"
    return rows


def _evaluated_kendall_row(left, right, nobs, warning_codes, x, y, outcome=None) -> dict[str, Any]:
    outcome = outcome if outcome is not None else native_kendall.evaluate(x, y)
    row = _kendall_row(left, right, nobs, warning_codes, outcome)
    if fit_policy() >= 7 and outcome.pvalue < np.finfo(float).tiny and row["statistic"] is not None:
        store_log_tail(row, native_kendall.log_two_sided_auto(x, y, row["statistic"]))
    return row


def _kendall_row(left: str, right: str, nobs: int, warning_codes: list[str], outcome) -> dict[str, Any]:
    """The Kendall row of a pair; outcome None means a constant input, not computed."""
    kendall_warning_codes = list(warning_codes)
    if outcome is None:
        statistic, p_value = None, None
        computation = {"engine": "not-computed", "reason": "constant-input"}
    else:
        statistic, p_value = outcome.statistic, outcome.pvalue
        computation = {"engine": outcome.engine, "reason": outcome.reason}
        if outcome.reason == "public-integer-promotion":
            kendall_warning_codes.append("KENDALL_PUBLIC_INTEGER_PROMOTION")
    return {
        "test_id": f"kendall_correlation:{left}:{right}",
        "test_type": "kendall_correlation",
        "variables": [left, right],
        "nobs": int(nobs),
        "statistic": _safe_float(statistic),
        "p_value": _safe_float(p_value),
        "effect": {"tau": _safe_float(statistic)},
        "warnings": kendall_warning_codes,
        "source_id": f"statistical_tests.rank_correlations.kendall.{left}.{right}",
        "computation": computation,
    }


def _welch_t_test(
    frame: pd.DataFrame, outcome: str, group: str, *, prepared: _PreparedGroups | None = None,
) -> dict[str, Any] | None:
    if prepared is None:
        prepared = _PreparedGroups(frame, outcome, group)
    if prepared.group_series is None:
        return None
    group_values = prepared.display_labels
    if len(group_values) != 2:
        return None
    left, right = prepared.sample(0), prepared.sample(1)
    if len(left) < 2 or len(right) < 2:
        return None
    if prepared.issue:
        return prepared.unavailable("welch_t_test")
    statistic, p_value, warning_codes, df = welch_inference(_welch_input(left), _welch_input(right))
    mean_left = float(left.mean())
    mean_right = float(right.mean())
    return attach_t_probability({
        "test_id": f"t_test:{outcome}:{group}",
        "test_type": "welch_t_test",
        "outcome": outcome,
        "group": group,
        "groups": [str(group_values[0]), str(group_values[1])],
        "nobs": int(len(left) + len(right)),
        "statistic": _safe_float(statistic),
        "p_value": _safe_float(p_value),
        "effect": {
            f"mean_{group_values[0]}": restore_mean(mean_left, prepared.origin),
            f"mean_{group_values[1]}": restore_mean(mean_right, prepared.origin),
            "difference": mean_right - mean_left,
        },
        "warnings": warning_codes,
        "source_id": f"statistical_tests.t_tests.{outcome}.{group}",
    }, df)


def _welch_input(values: pd.Series) -> list[Any] | Any:
    """A numpy-typed group as a float64 array: the floats float(item) of tolist() would give,
    without boxing a million of them (int64 converts to the nearest double either way)."""
    if isinstance(values.dtype, np.dtype) and values.dtype.kind in "iuf" and values.dtype.itemsize == 8:
        return values.to_numpy(dtype=np.float64)
    return values.tolist()


def _mann_whitney_u(
    frame: pd.DataFrame, outcome: str, group: str, *, prepared: _PreparedGroups | None = None, rank_kernel=None,
) -> dict[str, Any] | None:
    if prepared is None:
        prepared = _PreparedGroups(frame, outcome, group)
    if prepared.group_series is None:
        return None
    group_values = prepared.display_labels
    if len(group_values) != 2:
        return None
    left, right = prepared.sample(0), prepared.sample(1)
    if len(left) < 2 or len(right) < 2:
        return None
    if prepared.issue:
        return prepared.unavailable("mann_whitney_u")
    if rank_kernel is None:
        statistic, p_value = stats.mannwhitneyu(left, right, alternative="two-sided")
    else:
        statistic, p_value = rank_kernel([left, right])
    median_left = float(left.median())
    median_right = float(right.median())
    row = {
        "test_id": f"mann_whitney_u:{outcome}:{group}",
        "test_type": "mann_whitney_u",
        "outcome": outcome,
        "group": group,
        "groups": [str(group_values[0]), str(group_values[1])],
        "nobs": int(len(left) + len(right)),
        "statistic": _safe_float(statistic),
        "p_value": _safe_float(p_value),
        "effect": {
            f"median_{group_values[0]}": restore_mean(median_left, prepared.origin),
            f"median_{group_values[1]}": restore_mean(median_right, prepared.origin),
            "median_difference": median_right - median_left,
        },
        "source_id": f"statistical_tests.nonparametric.mann_whitney_u.{outcome}.{group}",
    }
    if fit_policy() >= 7 and p_value < np.finfo(float).tiny:
        store_log_tail(row, mann_whitney_log_tail(left, right, statistic))
    return row


def _anova(
    frame: pd.DataFrame, outcome: str, group: str, *, prepared: _PreparedGroups | None = None,
) -> dict[str, Any] | None:
    if prepared is None:
        prepared = _PreparedGroups(frame, outcome, group)
    if prepared.group_series is None:
        return None
    group_values = prepared.display_labels
    samples = [prepared.sample(index) for index in range(len(group_values))]
    eligible = [sample for sample in samples if len(sample) >= 2]
    if len(eligible) < 2:
        return None
    if fit_policy() >= 7:
        missing = [key for key, values in zip(group_values, samples, strict=True)
                   if len(values) < 2 or not all_finite(values.to_numpy(dtype=float))]
        if missing:
            reason = incomplete_groups(f"{outcome} by {group}", missing)
            return dict(prepared.unavailable("one_way_anova"), test_id=f"anova:{outcome}:{group}",
                        source_id=f"statistical_tests.anova.{outcome}.{group}", groups=group_values,
                        warnings=[reason], inference_unavailable_reason=reason)
    if prepared.issue:
        return prepared.unavailable("one_way_anova")
    samples = eligible
    inference = anova_inference(samples, f"{outcome} by {group}")
    group_means = {
        str(value): restore_mean(float(prepared.numeric(index).mean()), prepared.origin)
        for index, value in enumerate(group_values)
    }
    return {
        "test_id": f"anova:{outcome}:{group}",
        "test_type": "one_way_anova",
        "outcome": outcome,
        "group": group,
        "groups": [str(value) for value in group_values],
        "nobs": int(sum(len(sample) for sample in samples)),
        **inference,
        "effect": {"group_means": group_means},
        "source_id": f"statistical_tests.anova.{outcome}.{group}",
    }


def _kruskal_wallis(
    frame: pd.DataFrame, outcome: str, group: str, *, prepared: _PreparedGroups | None = None, rank_kernel=None,
) -> dict[str, Any] | None:
    if prepared is None:
        prepared = _PreparedGroups(frame, outcome, group)
    if prepared.group_series is None:
        return None
    group_values = prepared.display_labels
    samples = [prepared.sample(index) for index in range(len(group_values))]
    if len(samples) < 2 or any(len(sample) < 2 for sample in samples):
        return None
    if prepared.issue:
        return prepared.unavailable("kruskal_wallis")
    if rank_kernel is None:
        statistic, p_value = stats.kruskal(*samples)
    else:
        statistic, p_value = rank_kernel(samples, kruskal_wallis=True)
    group_medians = {
        str(value): restore_mean(float(prepared.numeric(index).median()), prepared.origin)
        for index, value in enumerate(group_values)
    }
    return attach_joint_probability({
        "test_id": f"kruskal_wallis:{outcome}:{group}",
        "test_type": "kruskal_wallis",
        "outcome": outcome,
        "group": group,
        "groups": [str(value) for value in group_values],
        "nobs": int(sum(len(sample) for sample in samples)),
        "statistic": _safe_float(statistic),
        "p_value": _safe_float(p_value),
        "effect": {"group_medians": group_medians},
        "source_id": f"statistical_tests.nonparametric.kruskal_wallis.{outcome}.{group}",
    }, len(samples)-1)


def _prepare_contingency_table(frame: pd.DataFrame, left: str, right: str) -> pd.DataFrame | None:
    if frame.columns.is_unique and frame.columns.nlevels == 1 and left in frame and right in frame:
        table = numeric_crosstab(frame[left], frame[right], max_levels=CATEGORY_MAX_UNIQUE)
        if table is not None:
            return table if table.to_numpy().sum() >= 2 else None
    pair = _pairwise(frame, [left, right])
    if len(pair) < 2:
        return None
    return pd.crosstab(pair[left], pair[right])


def _chi_square(table: pd.DataFrame | None, left: str, right: str, *, kernel=None) -> dict[str, Any] | None:
    if table is None or table.shape[0] < 2 or table.shape[1] < 2:
        return None
    if kernel is None:
        statistic, p_value, dof, _expected = stats.chi2_contingency(table)
    else:
        statistic, p_value, dof = kernel(table.to_numpy())
    return attach_joint_probability({
        **({"numerical_engine_version": "v2"} if kernel is not None else {}),
        "test_id": f"chi_square:{left}:{right}",
        "test_type": "chi_square",
        "variables": [left, right],
        "nobs": int(table.to_numpy().sum()),
        "statistic": _safe_float(statistic),
        "p_value": _safe_float(p_value),
        "degrees_of_freedom": int(dof),
        "effect": {
            "contingency_table": {
                str(index): {str(column): int(value) for column, value in row.items()}
                for index, row in table.to_dict(orient="index").items()
            }
        },
        "source_id": f"statistical_tests.chi_square.{left}.{right}",
    }, int(dof))


def _fisher_exact(table: pd.DataFrame | None, left: str, right: str) -> dict[str, Any] | None:
    if table is None or table.shape != (2, 2):
        return None
    statistic, p_value = stats.fisher_exact(table)
    row = {
        "test_id": f"fisher_exact:{left}:{right}",
        "test_type": "fisher_exact",
        "variables": [left, right],
        "nobs": int(table.to_numpy().sum()),
        "statistic": _safe_float(statistic),
        "p_value": _safe_float(p_value),
        "effect": {
            "odds_ratio": _safe_float(statistic),
            "contingency_table": {
                str(index): {str(column): int(value) for column, value in row.items()}
                for index, row in table.to_dict(orient="index").items()
            },
        },
        "source_id": f"statistical_tests.fisher_exact.{left}.{right}",
    }
    if fit_policy() >= 7:
        a, b, c, d = map(int, table.to_numpy().ravel())
        low, high = max(0, a-d), min(a+b, a+c)
        if p_value < np.finfo(float).tiny * (high-low+1):
            logged = _fisher_log_tail(a, b, c, d, low, high)
            store_log_tail(row, logged)
            row["log_p_value"] = logged
    return row


def _fisher_log_tail(a, b, c, d, low, high):
    """Compare table probabilities at fixed margins in bounded blocks on the log scale."""
    def weight(k):
        cells = np.sort(np.stack([k, a+b-k, a+c-k, d-a+k]), axis=0)
        return -special.gammaln(cells + 1).sum(axis=0)

    observed = weight(np.array([a]))[0]
    selected = total = -math.inf
    for start in range(low, high+1, 8192):
        block = weight(np.arange(start, min(start+8192, high+1)))
        selected = np.logaddexp(selected, special.logsumexp(block[block <= observed]))
        total = np.logaddexp(total, special.logsumexp(block))
    return float(selected-total)


def _apply_multiple_testing_correction(results: dict[str, dict[str, Any]]) -> bool:
    rows = (row for family in results.values() for row in family.get("results", []))
    return bool(adjust_test_family(rows))


def _involves_variable(row: dict[str, Any], var: str) -> bool:
    variables = row.get("variables", [])
    if isinstance(variables, list) and var in variables:
        return True
    outcome = row.get("outcome")
    if outcome == var:
        return True
    group = row.get("group")
    if group == var:
        return True
    return False


def _p_value_sort_key(summary: dict[str, Any]) -> float:
    p = summary.get("p_value")
    if p == 0:
        return -np.inf
    if "log_p_value" in summary and tail_fields(summary):
        return summary["log_p_value"]
    if p is None:
        return 2.0
    return float(p)


def _p_value_text(p_value: float | None) -> str:
    if p_value is None:
        return "p-value unavailable"
    if p_value < 0.001:
        return "p < 0.001"
    return f"p = {p_value:.3f}"


def _summary_row(row: dict[str, Any]) -> dict[str, Any]:
    p_value = row.get("p_value")
    tail = tail_fields(row)
    display = tail.get("p_value_display", "")
    text = ("p " if display.startswith("<") else "p = ") + display if tail else _p_value_text(p_value)
    statistic = row.get("statistic")
    test_type = row.get("test_type")
    if test_type == "pearson_correlation":
        label = f"Pearson correlation: {row['variables'][0]} vs {row['variables'][1]}"
    elif test_type == "spearman_correlation":
        label = f"Spearman correlation: {row['variables'][0]} vs {row['variables'][1]}"
    elif test_type == "kendall_correlation":
        label = f"Kendall correlation: {row['variables'][0]} vs {row['variables'][1]}"
    elif test_type == "welch_t_test":
        label = f"Welch t-test: {row['outcome']} by {row['group']}"
    elif test_type == "one_way_anova":
        label = f"ANOVA: {row['outcome']} by {row['group']}"
    elif test_type == "mann_whitney_u":
        label = f"Mann-Whitney U: {row['outcome']} by {row['group']}"
    elif test_type == "kruskal_wallis":
        label = f"Kruskal-Wallis: {row['outcome']} by {row['group']}"
    elif test_type == "fisher_exact":
        label = f"Fisher exact: {row['variables'][0]} vs {row['variables'][1]}"
    elif test_type == "two_proportions":
        label = f"Two proportions: {row['outcome']} by {row['group']}"
    else:
        label = f"Chi-square: {row['variables'][0]} vs {row['variables'][1]}"
    return {
        "label": label,
        "statistic": statistic,
        "p_value": p_value,
        **tail,
        "interpretation": f"Statistic {statistic:.4f}; {text}." if statistic is not None else text,
        "source_id": row["source_id"],
    }

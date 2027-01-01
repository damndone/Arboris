from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor, TimeoutError as FutureTimeoutError
import contextvars
from dataclasses import dataclass, field
from itertools import combinations
import logging
from pathlib import Path
import threading
from collections.abc import Callable, Mapping, Sequence
from typing import Any

import pandas as pd

from .artifacts import register_artifact, write_json
from .statistical_test_requests import DEFAULT_TEST_PARAMETERS, PROPORTION_PARAMETERS, StatisticalTestRequest, TestParameter
# Kernels, scan tests and evidence builders live in statistical_test_*; the names
# callers import from this module are re-exported here.
from .statistical_test_values import StatisticalTestContractError
from .statistical_test_kernels import (
    cohens_d,
    _GroupSummary,
    eta_squared,
    omega_squared,
    posthoc_anova,
    one_sample_t_test,
    paired_t_test,
    wilcoxon_signed_rank,
    variance_and_normality_tests,
)
from .statistical_test_pairs import (
    _PreparedGroups,
    _is_numeric,
    _categorical_cardinality,
    _prepare_correlation_pair,
    _pearson,
    _rank_correlations,
    _welch_t_test,
    _mann_whitney_u,
    _anova,
    _kruskal_wallis,
    _prepare_contingency_table,
    _chi_square,
    _fisher_exact,
    _apply_multiple_testing_correction,
    _involves_variable,
    _p_value_sort_key,
    _summary_row,
)
from .statistical_test_proportions import check_groups, check_roles, proportion_columns, two_proportions
from .statistical_test_causal_direction import (CAUSAL_DIRECTION_PARAMETERS, CAUSAL_DIRECTION_SUMMARY,
                                                METHOD_VERSIONS, MIN_COLUMNS, MIN_DISTINCT, MIN_ROWS, DiscreteInputs,
                                                causal_directions, check_frame, left_out_candidates)
from . import statistical_test_discrete_causal_graph as discrete_causal_graph
from .statistical_test_evidence import (
    _statistics_evidence_payload,
    _build_advanced_evidence_results,
    _cohens_d_evidence,
    build_statistics_evidence_packet,
)


@dataclass(frozen=True)
class TestFamilyContract:
    """One statistical test family's artifact name and what it actually runs.

    The summary is here rather than beside the capability inventory on purpose:
    a description kept next to the consumer is a second copy that drifts the
    first time a family changes what it computes. This is the declaration, and
    the inventory reads it.

    effect_from_source, when declared, states what the source table holds beyond
    the analysis columns that the family's result depends on; its fields join
    every result row's effect.
    """

    artifact_filename: str
    summary: str
    parameters: Mapping[str, TestParameter] = field(default_factory=lambda: dict(DEFAULT_TEST_PARAMETERS))
    # The family's own data checks, run on the source frame before the person approves a plan;
    # None for a family whose checks only the run itself can make.
    preflight: Callable[[pd.DataFrame, dict[str, Any]], str | dict | None] | None = None
    effect_from_source: Callable[[pd.DataFrame, list[str]], dict[str, Any]] | None = None
    source_check: Callable[[pd.DataFrame, Mapping[str, Any]], str | None] | None = None
    input_limits: Mapping[str, int] = field(default_factory=dict)
    explicit_runner: Callable[[pd.DataFrame, list[str], dict[str, Any]], list[dict[str, Any]]] | None = None

    # False for a family that needs declared roles (which column is the group, which value an event):
    # the automatic matrix cannot infer them, so it runs only when named.
    @property
    def automatic(self) -> bool:
        return self.runner_for({}) is None

    def runner_for(self, options: Mapping[str, Any]):
        if self.explicit_runner is None:
            return None
        triggers = {key for key, parameter in self.parameters.items() if parameter.named_only}
        return self.explicit_runner if not triggers or not triggers.isdisjoint(options) else None

    @property
    def request(self) -> StatisticalTestRequest:
        return StatisticalTestRequest(self.parameters)


def _direction_refusal(frame, columns, focus, error):
    _, categorical, binary, _ = _statistical_columns(frame, columns)
    try:
        discrete_causal_graph.check_columns(frame, columns, focus)
        graph = True
    except StatisticalTestContractError:
        graph = False
    return error.refusal(columns, focus, categorical, binary, discrete_graph=graph)


def _direction_preflight(frame, options):
    return check_frame(frame, options, on_refusal=lambda error: _direction_refusal(
        frame, list(frame.columns), options.get("focus"), error))


def _run_direction(frame, columns, options):
    try:
        return causal_directions(frame, columns, options, method_version=METHOD_VERSIONS[-1])
    except DiscreteInputs as error:
        return [_direction_refusal(frame, columns, options.get("focus"), error)]


def _run_proportions(frame, columns, options):
    check_roles(options)
    declared = proportion_columns(options)
    if sorted(declared) != sorted(columns):
        raise StatisticalTestContractError(
            "named proportions analysis_columns must be exactly the role columns "
            f"({', '.join(declared) or 'none declared'}); got {', '.join(columns)}"
        )
    return [two_proportions(frame, options)]


def _welch_outcome(columns, group):
    if len(columns) != 2 or group not in columns or columns[0] == columns[1]:
        raise StatisticalTestContractError("Select one declared group_column and one numeric outcome.")
    return next(name for name in columns if name != group)


def _bound_welch(frame, columns, options):
    from .data_v2 import bounded_distinct_count

    group = options["group_column"]
    outcome = _welch_outcome(columns, group)
    _require_two_groups(bounded_distinct_count(_welch_groups(frame, outcome, group)))
    prepared = _PreparedGroups(frame, outcome, group)
    if len(prepared.labels) != 2 or str(prepared.labels[0]) == str(prepared.labels[1]):
        raise StatisticalTestContractError("Select two distinct group labels among complete observations.")
    row = _welch_t_test(frame, outcome, group, prepared=prepared)
    if row is None:
        raise StatisticalTestContractError("Welch's test needs two or more complete observations in each group.")
    row["group_sizes"] = [len(prepared.sample(i)) for i in (0, 1)]
    return [row]


def _preflight_welch(frame, spec):
    options = spec.get("options") or {}
    if "group_column" in options:
        if options.get("reference_means") or options.get("paired_columns"):
            raise StatisticalTestContractError("Use test.evidence for reference means or paired measurements.")
        group = options["group_column"]
        columns = spec["column_bindings"]["columns"]
        check_welch_columns(frame, _welch_outcome(columns, group), group)
        return "Two distinct groups each have at least two complete observations."


TEST_FAMILIES: dict[str, TestFamilyContract] = {
    "correlations": TestFamilyContract(
        "correlations.json",
        "Pearson correlation for every pair of numeric analysis columns.",
    ),
    "rank_correlations": TestFamilyContract(
        "rank_correlations.json",
        "Spearman and Kendall rank correlation, for monotonic association that "
        "is not linear.",
        {**DEFAULT_TEST_PARAMETERS, "numerical_engine_version": TestParameter(
            "Numerical engine for the Spearman and Kendall rows. Omitted selects v1.",
            "string", {"type": "string", "enum": ["v1", "v2"]},
            automatic_argument="rank_correlation_engine_version",
        )},
    ),
    "t_tests": TestFamilyContract(
        "t_tests.json",
        "Welch two-sample t-test of a numeric outcome across a binary group. "
        "Two paired measurements are test.evidence with options.paired_columns.",
        {**DEFAULT_TEST_PARAMETERS, "group_column": TestParameter(
            "For one named Welch test, bind the grouping column. The other column is the outcome. "
            "Multiple testing correction covers this comparison only.",
            "string", {"type": "string", "minLength": 1}, column_role="column", named_only=True,
        )},
        source_check=_preflight_welch,
        explicit_runner=_bound_welch,
    ),
    "anova": TestFamilyContract(
        "anova.json",
        "One-way ANOVA of a numeric outcome across a categorical group with "
        "three or more levels.",
    ),
    "nonparametric": TestFamilyContract(
        "nonparametric.json",
        "Mann-Whitney U and Kruskal-Wallis rank tests, for group differences "
        "without a normality assumption. Wilcoxon signed-rank for pairs is test.evidence.",
    ),
    "chi_square": TestFamilyContract(
        "chi_square.json",
        "Chi-square test of independence between two categorical columns.",
        {**DEFAULT_TEST_PARAMETERS, "numerical_engine_version": TestParameter(
            "Numerical engine for the chi-square row. Omitted selects v1.",
            "string", {"type": "string", "enum": ["v1", "v2"]},
            automatic_argument="chi_square_engine_version",
        )},
    ),
    "fisher_exact": TestFamilyContract(
        "fisher_exact.json",
        "Fisher exact test of independence, for tables too sparse for the "
        "chi-square approximation.",
    ),
    "proportions": TestFamilyContract(
        "proportions.json",
        "Two independent proportions (Stata prtest, csi): rate difference with its Wald interval and the z test, "
        "risk ratio and odds ratio with log-scale intervals. Takes one binary outcome per row, or counted rows "
        "(events with trials or non-events).",
        PROPORTION_PARAMETERS,
        explicit_runner=_run_proportions,
        preflight=check_groups,
    ),
    "causal_direction": TestFamilyContract(
        "causal_direction.json",
        CAUSAL_DIRECTION_SUMMARY,
        CAUSAL_DIRECTION_PARAMETERS,
        explicit_runner=_run_direction,
        preflight=_direction_preflight,
        effect_from_source=left_out_candidates,
        input_limits=dict(min_complete_rows=MIN_ROWS, min_columns=MIN_COLUMNS, min_distinct=MIN_DISTINCT),
    ),
    "discrete_causal_graph": TestFamilyContract(
        "discrete_causal_graph.json",
        discrete_causal_graph.DISCRETE_CAUSAL_GRAPH_SUMMARY,
        discrete_causal_graph.DISCRETE_CAUSAL_GRAPH_PARAMETERS,
        explicit_runner=discrete_causal_graph.discrete_causal_graphs,
        preflight=discrete_causal_graph.check_frame,
        effect_from_source=discrete_causal_graph.left_out_candidates,
        input_limits=dict(min_complete_rows=discrete_causal_graph.MIN_ROWS,
                          min_columns=discrete_causal_graph.MIN_COLUMNS),
    ),
    "evidence": TestFamilyContract(
        "evidence.json",
        "Advanced evidence packet: effect sizes, ANOVA post-hoc comparisons, "
        "variance tests, and paired or one-sample tests for declared targets.",
    ),
}


# Candidate cutover: 100k has functional coverage, not performance acceptance.
# Full workflow resource gates must accept this scheduling candidate separately.
_STATISTICS_PARALLEL_MIN_ROWS = 100_000


def assess_test_inputs(frame: pd.DataFrame, request: Mapping[str, Any]) -> dict[str, Any] | None:
    """Assess a normalized request. Invalid arguments raise, valid method refusals remain reportable."""
    family = TEST_FAMILIES.get(request["operation_id"].removeprefix("test."))
    if not family or not family.preflight:
        return None
    columns = list(request["column_bindings"]["columns"])
    if any(column not in frame.columns for column in columns):
        return None
    refusal = family.preflight(frame.loc[:, columns], family.request.kernel_arguments(request["options"], named=True))
    return {"reason": refusal} if isinstance(refusal, str) else refusal


def _statistical_columns(frame, analysis_columns):
    columns = [column for column in analysis_columns if column in frame.columns]
    numeric = [column for column in columns if _is_numeric(frame[column])]
    categorical, binary, multi = [], [], []
    for column in columns:
        size = _categorical_cardinality(frame[column])
        if size is not None:
            categorical.append(column)
            (binary if size == 2 else multi).append(column)
    return numeric, categorical, binary, multi


@dataclass(frozen=True)
class _CoreKernels:
    rank_correlations: Callable | None = None
    chi_square: Callable | None = None


def _serial_statistics_for_columns(frame, numeric, categorical, binary, multi,
                                   dataset_sha256, lineage_parent, reference_means,
                                   paired_columns, check_cancel, kernels=_CoreKernels()):
    results = _build_core_results(frame, numeric, categorical, binary, multi, check_cancel, kernels)
    if check_cancel is not None:
        check_cancel()
    _apply_multiple_testing_correction(results)
    advanced = _build_advanced_evidence_results(
        frame, numeric=numeric, categorical=binary + [c for c in multi if c not in binary],
        reference_means=reference_means, paired_columns=paired_columns, check_cancel=check_cancel)
    return _finish_statistical_results(results, advanced, dataset_sha256, lineage_parent, check_cancel)


def _run_statistical_tests_serial(
    frame: pd.DataFrame, *, analysis_columns: list[str],
    dataset_sha256: str | None = None, lineage_parent: str | None = None,
    reference_means: Mapping[str, float] | None = None,
    paired_columns: Sequence[tuple[str, str]] | None = None,
    check_cancel: Callable[[], None] | None = None,
    kernels=_CoreKernels(),
) -> dict[str, dict[str, Any]]:
    """Direct serial reference, also used by ordinary small default workloads."""
    if check_cancel is not None:
        check_cancel()
    return _serial_statistics_for_columns(
        frame, *_statistical_columns(frame, analysis_columns), dataset_sha256, lineage_parent,
        reference_means, paired_columns, check_cancel, kernels)


def _log_statistics_secondary(primary, name, secondary):
    # Lifecycle serializes type/message; retain the secondary full traceback in
    # the existing logger without mutating a possibly frozen primary exception.
    logging.getLogger(__name__).error(
        "Concurrent statistics %s failed; preserving original %s failure",
        name, type(primary).__name__,
        exc_info=(type(secondary), secondary, secondary.__traceback__))


def _run_statistics_lanes(frame, numeric, categorical, binary, multi,
                          reference_means, paired_columns, check_cancel, kernels=_CoreKernels()):
    """Own exactly the core and advanced pure computations until both exit.

    Each lane has its own shallow manager/cache and copied Context. Observation
    buffers are shared read-only. No warning filters, thread environment or
    persistence occur here; raw stderr warning order may interleave.
    """
    core_frame, advanced_frame = frame.copy(deep=False), frame.copy(deep=False)
    values, errors = [None, None], [None, None]
    completed = [threading.Event(), threading.Event()]

    def work(index):
        try:
            if index == 0:
                values[0] = _build_core_results(
                    core_frame, numeric, categorical, binary, multi, check_cancel, kernels)
            else:
                values[1] = _build_advanced_evidence_results(
                    advanced_frame, numeric=numeric,
                    categorical=binary + [c for c in multi if c not in binary],
                    reference_means=reference_means, paired_columns=paired_columns,
                    check_cancel=check_cancel)
        except BaseException as error:
            errors[index] = error
        finally:
            completed[index].set()

    workers = [threading.Thread(target=contextvars.copy_context().run, args=(work, index),
                                name=f"workbench-statistics-{name}", daemon=False)
               for index, name in enumerate(("core", "advanced"))]
    started, owner_failure = [], None
    try:
        for worker in workers:
            worker.start()
            started.append(worker)
        while not all(done.is_set() for done in completed):
            if check_cancel is not None:
                check_cancel()
            for done in completed:
                if not done.is_set():
                    done.wait(.05)
                    break
        if check_cancel is not None:
            check_cancel()
    except BaseException as error:
        owner_failure = error
    finally:
        # Existing individual SciPy/native calls are not bounded internally.
        # Returning cancellation cannot leave either actual computation alive.
        for worker in started:
            worker.join()
    if owner_failure is not None:
        from .engine.context import RunInterruptionRequested

        for name, error in zip(("core", "advanced"), errors, strict=True):
            expected_cancel = (isinstance(owner_failure, RunInterruptionRequested)
                               and isinstance(error, RunInterruptionRequested)
                               and owner_failure.reason == error.reason)
            if error is not None and not expected_cancel:
                _log_statistics_secondary(owner_failure, name, error)
        raise owner_failure
    if errors[0] is not None:
        if errors[1] is not None:
            _log_statistics_secondary(errors[0], "advanced", errors[1])
        raise errors[0]
    # Caller must run core BH before exposing advanced failure, matching serial.
    return values[0], values[1], errors[1]


def run_statistical_tests(
    frame: pd.DataFrame, *, analysis_columns: list[str],
    dataset_sha256: str | None = None, lineage_parent: str | None = None,
    reference_means: Mapping[str, float] | None = None,
    paired_columns: Sequence[tuple[str, str]] | None = None,
    check_cancel: Callable[[], None] | None = None,
    rank_correlation_engine_version: str = "v1",
    chi_square_engine_version: str = "v1",
) -> dict[str, dict[str, Any]]:
    rank_kernel = None
    chi_kernel = None
    if rank_correlation_engine_version == "v2":
        from .stats_v2 import rank_correlations
        rank_kernel = rank_correlations
    elif rank_correlation_engine_version != "v1":
        raise StatisticalTestContractError("unknown rank correlation engine version")
    if chi_square_engine_version == "v2":
        from .stats_v2 import chi_square
        chi_kernel = chi_square
    elif chi_square_engine_version != "v1":
        raise StatisticalTestContractError("unknown chi-square engine version")
    kernels = _CoreKernels(rank_kernel, chi_kernel)
    if len(frame) < _STATISTICS_PARALLEL_MIN_ROWS:
        return _run_statistical_tests_serial(
            frame, analysis_columns=analysis_columns, dataset_sha256=dataset_sha256,
            lineage_parent=lineage_parent, reference_means=reference_means,
            paired_columns=paired_columns, check_cancel=check_cancel, kernels=kernels)
    if check_cancel is not None:
        check_cancel()
    numeric, categorical, binary, multi = _statistical_columns(frame, analysis_columns)
    distinct_groups = any(outcome != group for outcome in numeric for group in binary + multi)
    core_work = len(numeric) >= 2 or distinct_groups or len(categorical) >= 2
    advanced_work = (
        distinct_groups or any(column in numeric for column in (reference_means or {}))
        or any(isinstance(pair, (tuple, list)) and len(pair) == 2
               and all(isinstance(column, str) and column in numeric for column in pair)
               and pair[0] != pair[1] for pair in (paired_columns or ())))
    if not core_work or not advanced_work:
        return _serial_statistics_for_columns(
            frame, numeric, categorical, binary, multi, dataset_sha256, lineage_parent,
            reference_means, paired_columns, check_cancel, kernels)
    results, advanced, advanced_failure = _run_statistics_lanes(
        frame, numeric, categorical, binary, multi, reference_means, paired_columns, check_cancel, kernels)
    try:
        if check_cancel is not None:
            check_cancel()
        _apply_multiple_testing_correction(results)
    except BaseException as core_bh_failure:
        if advanced_failure is not None:
            _log_statistics_secondary(core_bh_failure, "advanced", advanced_failure)
        raise
    if advanced_failure is not None:
        raise advanced_failure
    return _finish_statistical_results(results, advanced, dataset_sha256, lineage_parent, check_cancel)


def _build_core_results(
    frame: pd.DataFrame,
    numeric: Sequence[str],
    categorical: Sequence[str],
    binary: Sequence[str],
    multi: Sequence[str],
    check_cancel: Callable[[], None] | None = None,
    kernels=_CoreKernels(),
) -> dict[str, dict[str, Any]]:
    if check_cancel is not None:
        check_cancel()
    results: dict[str, dict[str, Any]] = {
        name: {
            "schema_version": 1,
            "test_type": name,
            "results": [],
            "execution_mode": "automatic_pipeline",
            "correction_scope": "automatic_core",
            "multiple_comparison_policy": (
                "Benjamini-Hochberg across the automatic eight-family core matrix."
            ),
        }
        for name, contract in TEST_FAMILIES.items() if contract.automatic
    }
    # Kendall's native count releases the GIL: on frames as large as the two-lane threshold one
    # thread runs the pairs' counts while this one goes on, and the rows are put back in pair
    # order at the end. On small frames each count is mostly Python, so a thread only adds GIL
    # handoffs (750-row survey table: 8.18 s -> 8.54 s, 2026-11-03), and they stay inline.
    if len(frame) < _STATISTICS_PARALLEL_MIN_ROWS:
        return _build_core_rows(results, frame, numeric, categorical, binary, multi, check_cancel, None, kernels)
    kendall_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="workbench-statistics-kendall")
    try:
        _build_core_rows(results, frame, numeric, categorical, binary, multi, check_cancel, kendall_pool, kernels)
        rank_rows = results["rank_correlations"]["results"]
        rank_rows[:] = [_resolved(row, check_cancel) for row in rank_rows]
    finally:
        kendall_pool.shutdown(wait=True, cancel_futures=True)
    return results


def _resolved(row, check_cancel):
    """A row, waiting for it if it is a Future and checking for cancellation while waiting."""
    while isinstance(row, Future):
        try:
            return row.result(timeout=.05)
        except FutureTimeoutError:
            if check_cancel is not None:
                check_cancel()
    return row


def _build_core_rows(results, frame, numeric, categorical, binary, multi, check_cancel, kendall_pool, kernels=_CoreKernels()):
    rank_cache: dict[str, Any] = {}
    complete_constancy: dict[str, bool] = {}
    for left, right in combinations(numeric, 2):
        if check_cancel is not None:
            check_cancel()
        prepared = _prepare_correlation_pair(frame, left, right, complete_constancy=complete_constancy)
        row = _pearson(frame, left, right, prepared=prepared)
        if row is not None:
            results["correlations"]["results"].append(row)
        rank_rows = _rank_correlations(frame, left, right, check_cancel=check_cancel,
                                       rank_cache=rank_cache, kendall_pool=kendall_pool, prepared=prepared, rank_kernel=kernels.rank_correlations)
        results["rank_correlations"]["results"].extend(rank_rows)
        del prepared

    del rank_cache
    for outcome in numeric:
        for group in binary:
            if outcome == group:
                continue
            if check_cancel is not None:
                check_cancel()
            prepared = _PreparedGroups(frame, outcome, group)
            row = _welch_t_test(frame, outcome, group, prepared=prepared)
            if row is not None:
                results["t_tests"]["results"].append(row)
            if check_cancel is not None:
                check_cancel()
            row = _mann_whitney_u(frame, outcome, group, prepared=prepared)
            if row is not None:
                results["nonparametric"]["results"].append(row)
            del prepared

    for outcome in numeric:
        for group in multi:
            if outcome == group:
                continue
            if check_cancel is not None:
                check_cancel()
            prepared = _PreparedGroups(frame, outcome, group)
            row = _anova(frame, outcome, group, prepared=prepared)
            if row is not None:
                results["anova"]["results"].append(row)
            if check_cancel is not None:
                check_cancel()
            row = _kruskal_wallis(frame, outcome, group, prepared=prepared)
            if row is not None:
                results["nonparametric"]["results"].append(row)
            del prepared

    for left, right in combinations(categorical, 2):
        if check_cancel is not None:
            check_cancel()
        table = _prepare_contingency_table(frame, left, right)
        row = _chi_square(table, left, right, kernel=kernels.chi_square)
        if row is not None:
            results["chi_square"]["results"].append(row)
        if check_cancel is not None:
            check_cancel()
        row = _fisher_exact(table, left, right)
        if row is not None:
            results["fisher_exact"]["results"].append(row)
        del table
    return results


def _finish_statistical_results(results, advanced, dataset_sha256, lineage_parent, check_cancel):
    if check_cancel is not None:
        check_cancel()
    evidence_payload = _statistics_evidence_payload(
        advanced,
        dataset_sha256=dataset_sha256,
        lineage_parent=lineage_parent,
    )
    if advanced:
        _apply_multiple_testing_correction({"evidence": evidence_payload})
    evidence_payload["correction_scope"] = "advanced_evidence_family"
    evidence_payload["execution_mode"] = "automatic_pipeline"
    evidence_payload["multiple_comparison_policy"] = (
        "Benjamini-Hochberg within the independent advanced evidence family."
    )
    if not advanced:
        evidence_payload["correction_method"] = "not_applicable"
    results["evidence"] = evidence_payload
    if check_cancel is not None:
        check_cancel()
    return results


def _welch_groups(frame, outcome, group):
    from .data_v2 import missing_count

    if not _is_numeric(frame[outcome]) or pd.api.types.is_bool_dtype(frame[outcome]):
        raise StatisticalTestContractError("Select a numeric outcome for the mean comparison.")
    return frame[group][frame[outcome].notna()] if missing_count(frame[outcome]) else frame[group]


def _require_two_groups(levels):
    if levels != 2:
        raise StatisticalTestContractError("Select two groups among complete observations. " + (
            "More than two remain. Use an explicit subset only for a requested pair, otherwise clarify the comparison."
            if levels > 2 else "Fewer than two remain. Check missing values and the grouping column."))


def check_welch_columns(frame, outcome, group):
    from .data_v2 import bounded_distinct_count, numeric_group_sizes

    groups = _welch_groups(frame, outcome, group)
    sizes = numeric_group_sizes(groups, max_groups=2)
    if sizes is None:
        _require_two_groups(bounded_distinct_count(groups))
        counts = groups.value_counts(sort=False)
        counts = counts[counts > 0]
        if len(counts) != 2 or str(counts.index[0]) == str(counts.index[1]):
            raise StatisticalTestContractError("Select two distinct group labels among complete observations.")
        minimum = counts.min()
    else:
        _require_two_groups(sizes[0] if sizes else 3)
        minimum = sizes[1]
    if minimum < 2:
        raise StatisticalTestContractError("Welch's test needs two or more complete observations in each group.")


def run_named_statistical_test(
    frame: pd.DataFrame,
    *,
    family: str,
    analysis_columns: list[str],
    dataset_sha256: str | None = None,
    lineage_parent: str | None = None,
    reference_means: Mapping[str, float] | None = None,
    paired_columns: Sequence[tuple[str, str]] | None = None,
    numerical_engine_version: str = "v1",
    source_frame: pd.DataFrame | None = None,
    **family_options: Any,
) -> dict[str, Any]:
    """Run exactly one explicitly named statistical family.

    source_frame is the whole table the step reads when frame holds only the analysis columns;
    a family that declares effect_from_source states from it what the analysis left out.

    The automatic stage remains dtype-driven and broad. This entry point is a
    separate evidence mode: its source columns are explicit, its family is
    fixed by the typed operation id, and its multiplicity correction cannot
    borrow p-values from unrelated automatic families.
    """

    rank_kernel = None
    chi_kernel = None
    if numerical_engine_version == "v2" and family == "nonparametric":
        from .stats_v2 import rank_test
        rank_kernel = rank_test
    elif numerical_engine_version == "v2" and family == "rank_correlations":
        from .stats_v2 import rank_correlations
        rank_kernel = rank_correlations
    elif numerical_engine_version == "v2" and family == "chi_square":
        from .stats_v2 import chi_square
        chi_kernel = chi_square
    elif numerical_engine_version != "v1":
        raise StatisticalTestContractError(f"unsupported numerical engine {numerical_engine_version!r} for {family}")

    if family not in TEST_FAMILIES:
        raise StatisticalTestContractError(
            f"unknown named statistical family: {family!r}; "
            "use a family published by TEST_FAMILIES"
        )
    columns = _named_analysis_columns(frame, analysis_columns)
    contract = TEST_FAMILIES[family]
    runner = contract.runner_for(family_options)
    if runner is None:
        numeric, categorical, binary, multi = _statistical_columns(frame, columns)
        classified = set(numeric).union(categorical)
        unclassified = [column for column in columns if column not in classified]
        # A family run by declared roles checks its own columns (a one-valued group column says so there);
        # the dtype classification would call it an "unsupported semantic type" (QRData 070, 3724e8b2 round).
        if unclassified:
            raise StatisticalTestContractError(
                f"named {family} analysis columns have unsupported semantic type(s): "
                + ", ".join(unclassified)
            )

    payload: dict[str, Any] = {
        "schema_version": 1,
        "test_type": family,
        "results": [],
        "execution_mode": "named",
        "correction_scope": f"named:{family}",
        "multiple_comparison_policy": (
            f"Benjamini-Hochberg only across p-values returned by named:{family}."
        ),
    }
    if runner is not None:
        if reference_means or paired_columns:
            raise StatisticalTestContractError("Use test.evidence for reference means or paired measurements.")
        payload["results"].extend(runner(frame, columns, family_options))
    elif family in {"correlations", "rank_correlations"}:
        if len(numeric) < 2 or any(column not in numeric for column in columns):
            raise StatisticalTestContractError(
                f"named {family} requires at least two numeric analysis columns "
                "and no categorical columns"
            )
        for left, right in combinations(numeric, 2):
            if family == "correlations":
                row = _pearson(frame, left, right)
                if row is not None:
                    payload["results"].append(row)
            else:
                rows = _rank_correlations(frame, left, right, rank_kernel=rank_kernel)
                payload["results"].extend(rows)
    elif family == "t_tests":
        _require_named_group_shape(family, numeric, categorical)
        for outcome in numeric:
            for group in binary:
                row = _welch_t_test(frame, outcome, group)
                if row is not None:
                    payload["results"].append(row)
    elif family == "anova":
        _require_named_group_shape(family, numeric, categorical)
        for outcome in numeric:
            for group in multi:
                row = _anova(frame, outcome, group)
                if row is not None:
                    payload["results"].append(row)
    elif family == "nonparametric":
        _require_named_group_shape(family, numeric, categorical)
        binary_groups = set(binary)
        for outcome in numeric:
            for group in categorical:
                if numerical_engine_version == "v2" and outcome == group:
                    continue
                test = _mann_whitney_u if group in binary_groups else _kruskal_wallis
                row = test(frame, outcome, group, rank_kernel=rank_kernel)
                if row is not None:
                    if rank_kernel is not None:
                        row["numerical_engine_version"] = numerical_engine_version
                    payload["results"].append(row)
    elif family in {"chi_square", "fisher_exact"}:
        if len(categorical) < 2 or any(column not in categorical for column in columns):
            raise StatisticalTestContractError(
                f"named {family} requires at least two categorical analysis columns "
                "and no numeric columns"
            )
        for left, right in combinations(categorical, 2):
            table = _prepare_contingency_table(frame, left, right)
            row = (_chi_square(table, left, right, kernel=chi_kernel) if family == "chi_square"
                   else _fisher_exact(table, left, right))
            if row is not None:
                payload["results"].append(row)
    elif family == "evidence":
        if not numeric and not reference_means and not paired_columns:
            raise StatisticalTestContractError(
                "named evidence requires numeric analysis columns, explicit "
                "reference_means, or explicit paired_columns"
            )
        if reference_means:
            missing = sorted(set(reference_means) - set(numeric))
            if missing:
                raise StatisticalTestContractError(
                    "reference_means must name numeric analysis columns: "
                    + ", ".join(missing)
                )
        advanced = _build_advanced_evidence_results(
            frame,
            numeric=numeric,
            categorical=categorical,
            reference_means=reference_means,
            paired_columns=paired_columns,
        )
        evidence_payload = _statistics_evidence_payload(
            advanced,
            dataset_sha256=dataset_sha256,
            lineage_parent=lineage_parent,
        )
        payload.update(evidence_payload)
        payload["test_type"] = family
        payload["execution_mode"] = "named"
        payload["correction_scope"] = f"named:{family}"
        payload["multiple_comparison_policy"] = (
            f"Benjamini-Hochberg only across p-values returned by named:{family}."
        )

    source_effect = contract.effect_from_source
    if source_effect is not None and any(isinstance(row.get("effect"), dict) for row in payload["results"]):
        stated = source_effect(frame if source_frame is None else source_frame, columns)
        for row in payload["results"]:
            if isinstance(row.get("effect"), dict):
                row["effect"].update(stated)
    corrected = _apply_multiple_testing_correction({family: payload})
    payload["correction_method"] = "fdr_bh" if corrected else "not_applicable"
    return payload


def _named_analysis_columns(frame: pd.DataFrame, analysis_columns: list[str]) -> list[str]:
    if not isinstance(analysis_columns, list) or not analysis_columns:
        raise StatisticalTestContractError(
            "named statistical tests require a non-empty analysis_columns list"
        )
    if any(not isinstance(column, str) or not column for column in analysis_columns):
        raise StatisticalTestContractError(
            "named statistical analysis_columns must contain non-empty strings"
        )
    if len(set(analysis_columns)) != len(analysis_columns):
        raise StatisticalTestContractError(
            "named statistical analysis_columns must not contain duplicates"
        )
    missing = [column for column in analysis_columns if column not in frame.columns]
    if missing:
        raise StatisticalTestContractError(
            "named statistical analysis column(s) are missing from the verified frame: "
            + ", ".join(missing)
        )
    return list(analysis_columns)


def _require_named_group_shape(
    family: str,
    numeric: Sequence[str],
    categorical: Sequence[str],
) -> None:
    if not numeric or not categorical:
        raise StatisticalTestContractError(
            f"named {family} requires at least one numeric outcome and one "
            "categorical grouping column"
        )


def write_statistical_test_artifacts(
    run_root: Path,
    results: dict[str, dict[str, Any]],
) -> None:
    tests_dir = run_root / "statistical_tests"
    tests_dir.mkdir(parents=True, exist_ok=True)
    for family, contract in TEST_FAMILIES.items():
        payload = results.get(family)
        if not isinstance(payload, dict):
            continue
        if family == "evidence" and not payload.get("results"):
            continue
        path = tests_dir / contract.artifact_filename
        write_json(path, payload)
        register_artifact(
            run_root,
            f"statistical_tests_{family}",
            path,
            "statistical_test",
            "statistical_tests",
            ["cleaned_dataset"],
        )


_MAX_TEST_SUMMARIES_PER_FAMILY = 15


def summarize_statistical_tests(
    results: dict[str, dict[str, Any]],
    y: str | None = None,
) -> dict[str, list[dict[str, Any]]]:
    y_related: list[dict[str, Any]] = []
    other: list[dict[str, Any]] = []
    for family in TEST_FAMILIES:
        if family == "evidence":
            continue
        for row in results.get(family, {}).get("results", []):
            summary = _summary_row(row)
            if y and _involves_variable(row, y):
                y_related.append(summary)
            else:
                other.append(summary)
    y_related.sort(key=_p_value_sort_key)
    other.sort(key=_p_value_sort_key)
    total_other = len(other)
    return {
        "y_related": y_related,
        "other": other[:_MAX_TEST_SUMMARIES_PER_FAMILY],
        "other_truncated": total_other - len(other[:_MAX_TEST_SUMMARIES_PER_FAMILY]),
    }




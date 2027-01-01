"""Multiple comparisons, nonparametric, repeated-measures, resampling and ROC pack adapters."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from functools import partial
from types import MappingProxyType

import numpy as np
import pandas as pd

from ...contracts.model.result_versions import recorded_fit_policy
from ...econometrics.fit_support import linear_origins, relative_frame, relative_groups
from ...statistical_test_values import group_labels, normalized_groups, require_real_values
from .base import (
    FrameRequestValidator, P7PackAdapterError, Request, Result, _binding, _binding_columns,
    _columns_for_request, _finite_series,
    _frame, _option, _request_parts, _require_columns, _values, validate_finite_roles,
)


_GROUP_VALUE_CHECK = partial(validate_finite_roles, roles=("value",))


def _groups(source: pd.DataFrame, bindings: Mapping[str, object], *, typed=False) -> dict[str, np.ndarray]:
    group_column = _binding(bindings, "group")
    value_column = _binding(bindings, "value")
    keys, samples = [], []
    for label, series in source.groupby(group_column, sort=True, dropna=False)[value_column]:
        keys.append(label)
        message = "P7 group values contain non-finite values"
        if typed:
            message += f" for {value_column} by {group_column}. Check missing measurements."
        samples.append(_finite_series(series, message))
    return dict(zip(group_labels(keys) if typed else map(str, keys), samples, strict=True))


def execute_multiple_comparisons(frame: pd.DataFrame | None, request: Request) -> Result:
    source = _frame(frame)
    operation_id, bindings, options = _request_parts(request)
    _require_columns(source, bindings)
    policy = recorded_fit_policy(options)
    if policy >= 7:
        value = _binding(bindings, "value")
        require_real_values(source[value], value, P7PackAdapterError)
        source = relative_frame(source, linear_origins(source, [value]))
    groups = _groups(source, bindings, typed=policy >= 7)
    alpha = float(_option(options, "alpha", 0.05))
    try:
        return _MULTIPLE_COMPARISON_EXECUTORS[operation_id](groups, alpha, policy)
    except KeyError as exc:
        raise P7PackAdapterError(
            f"multiple-comparisons adapter received unsupported operation: {operation_id}"
        ) from exc


def _execute_games_howell(
    groups: dict[str, np.ndarray], alpha: float, policy: int
) -> Result:
    from workbench.engine.packs.multiple_comparisons import run_games_howell

    return run_games_howell(groups, alpha=alpha, fit_policy_version=policy)


def _execute_scheffe(groups: dict[str, np.ndarray], alpha: float, policy: int) -> Result:
    from workbench.engine.packs.multiple_comparisons import run_scheffe

    return run_scheffe(groups, alpha=alpha, fit_policy_version=policy)


_MULTIPLE_COMPARISON_EXECUTORS: Mapping[
    str, Callable[[dict[str, np.ndarray], float, int], Result]
] = MappingProxyType(
    {
        "multiple_comparisons.games_howell": _execute_games_howell,
        "multiple_comparisons.scheffe": _execute_scheffe,
    }
)


def check_nonparametric(operation_id, bindings, options):
    if operation_id not in _NONPARAMETRIC_EXECUTORS:
        raise P7PackAdapterError(f"nonparametric adapter received unsupported operation: {operation_id}")


def execute_nonparametric(frame: pd.DataFrame | None, request: Request) -> Result:
    from workbench.engine.packs.nonparametric.common import NonparametricPackError

    source = _frame(frame)
    operation_id, bindings, options = _request_parts(request)
    _require_columns(source, bindings)
    try:
        return _NONPARAMETRIC_EXECUTORS[operation_id](source, bindings, options)
    except NonparametricPackError as exc:
        if recorded_fit_policy(options) < 7:
            raise
        names = ", ".join(_columns_for_request(request))
        detail = str(exc).removeprefix(exc.reason_code + ": ")
        raise NonparametricPackError(exc.reason_code, f"{operation_id} on {names}. {detail}") from exc
    except KeyError as exc:
        raise P7PackAdapterError(
            f"nonparametric adapter received unsupported operation: {operation_id}"
        ) from exc


def _rank_inputs(source, names, *, independent=False):
    if not len(source):
        raise P7PackAdapterError(f"No observations for {', '.join(names)}. Check the sample and filters.")
    inputs = {}
    for name in names:
        require_real_values(source[name], name, P7PackAdapterError)
        inputs[name] = source[name].to_numpy(copy=False)
    if independent:
        return {k: relative_groups({k: v})[k] for k, v in inputs.items()}
    return normalized_groups(relative_groups(inputs))[0]


def _friedman_values(source, bindings, options):
    _require_columns(source, bindings)
    names = list(_binding_columns(bindings, "columns"))
    if recorded_fit_policy(options) < 7:
        return source.loc[:, names].to_numpy(dtype=float).T
    inputs = _rank_inputs(source, names)
    values = np.column_stack([inputs[name] for name in names])
    if len(names) < 3 or len(values) < 2:
        raise P7PackAdapterError(f"Friedman on {', '.join(names)} needs at least two rows and three distinct conditions.")
    if not np.isfinite(values).all():
        raise P7PackAdapterError(f"Friedman on {', '.join(names)} needs finite values. Resolve missing measurements.")
    if np.all(values == values[:, :1]):
        raise P7PackAdapterError(f"Friedman on {', '.join(names)} needs variation within a row. Check the condition columns.")
    return values


def validate_friedman_inputs(frame, request):
    from workbench.engine.packs.nonparametric.common import matrix_clean

    _, bindings, options = _request_parts(request)
    values = matrix_clean(_friedman_values(frame, bindings, options), "values")
    if values.shape[1] < 3:
        raise P7PackAdapterError("Friedman requires at least three conditions in the bound matrix.")


def _execute_nonparametric_friedman(
    source: pd.DataFrame, bindings: Mapping[str, object], options: Mapping[str, object]
) -> Result:
    from workbench.engine.packs.nonparametric import run_friedman

    values = _friedman_values(source, bindings, options)
    return run_friedman(values, **dict(options))


def _execute_nonparametric_kruskal(
    source: pd.DataFrame, bindings: Mapping[str, object], options: Mapping[str, object]
) -> Result:
    from workbench.engine.packs.nonparametric import run_kruskal_wallis

    current = recorded_fit_policy(options) >= 7
    if current:
        value = _binding(bindings, "value")
        require_real_values(source[value], value, P7PackAdapterError)
        source = relative_frame(source, linear_origins(source, [value]))
    return run_kruskal_wallis(_groups(source, bindings, typed=current), **dict(options))


def _execute_nonparametric_robust(
    source: pd.DataFrame, bindings: Mapping[str, object], options: Mapping[str, object]
) -> Result:
    from workbench.engine.packs.nonparametric import run_robust_summary

    return run_robust_summary(_values(source, _binding(bindings, "values")), **dict(options))


def _execute_nonparametric_pair(
    source: pd.DataFrame,
    bindings: Mapping[str, object],
    options: Mapping[str, object],
    function: Callable[[np.ndarray, np.ndarray], Result],
    *,
    independent=False,
) -> Result:
    left, right = _binding(bindings, "x"), _binding(bindings, "y")
    if recorded_fit_policy(options) >= 7:
        inputs = _rank_inputs(source, (left, right), independent=independent)
        x, y = inputs[left], inputs[right]
    else:
        x, y = _values(source, left), _values(source, right)
    return function(x, y, **dict(options))


def _execute_nonparametric_mann_whitney(
    source: pd.DataFrame, bindings: Mapping[str, object], options: Mapping[str, object]
) -> Result:
    from workbench.engine.packs.nonparametric import run_mann_whitney

    return _execute_nonparametric_pair(source, bindings, options, run_mann_whitney)


def _execute_nonparametric_wilcoxon(
    source: pd.DataFrame, bindings: Mapping[str, object], options: Mapping[str, object]
) -> Result:
    from workbench.engine.packs.nonparametric import run_wilcoxon_signed_rank

    return _execute_nonparametric_pair(source, bindings, options, run_wilcoxon_signed_rank)


def _execute_nonparametric_spearman(
    source: pd.DataFrame, bindings: Mapping[str, object], options: Mapping[str, object]
) -> Result:
    from workbench.engine.packs.nonparametric import run_spearman

    return _execute_nonparametric_pair(source, bindings, options, run_spearman, independent=True)


def _execute_nonparametric_kendall(
    source: pd.DataFrame, bindings: Mapping[str, object], options: Mapping[str, object]
) -> Result:
    from workbench.engine.packs.nonparametric import run_kendall

    return _execute_nonparametric_pair(source, bindings, options, run_kendall, independent=True)


_SampleExecutor = Callable[[pd.DataFrame, Mapping[str, object], Mapping[str, object]], Result]
_NONPARAMETRIC_HANDLERS: Mapping[str, tuple[_SampleExecutor, FrameRequestValidator]] = MappingProxyType({
    "nonparametric.friedman": (_execute_nonparametric_friedman, validate_friedman_inputs),
    "nonparametric.kruskal_wallis": (_execute_nonparametric_kruskal, _GROUP_VALUE_CHECK),
    "nonparametric.robust_summary": (_execute_nonparametric_robust, validate_finite_roles),
    "nonparametric.mann_whitney": (_execute_nonparametric_mann_whitney, validate_finite_roles),
    "nonparametric.wilcoxon_signed_rank": (_execute_nonparametric_wilcoxon, validate_finite_roles),
    "nonparametric.spearman": (_execute_nonparametric_spearman, validate_finite_roles),
    "nonparametric.kendall": (_execute_nonparametric_kendall, validate_finite_roles),
})
_NONPARAMETRIC_EXECUTORS = MappingProxyType({
    name: execute for name, (execute, _) in _NONPARAMETRIC_HANDLERS.items()
})
_NONPARAMETRIC_INPUT_CHECKS = MappingProxyType({
    name: check for name, (_, check) in _NONPARAMETRIC_HANDLERS.items()
})


def _repeated_input(frame, request):
    operation_id, bindings, options = _request_parts(request)
    _require_columns(frame, bindings)
    between = bindings.get("between")
    return dict(
        operation_id=operation_id,
        response_column=_binding(bindings, "response"),
        subject_column=_binding(bindings, "subject"),
        within_factor_columns=_binding_columns(bindings, "within"),
        between_factor_column=(
            _binding(bindings, "between") if between is not None else None
        ),
        correction=str(_option(options, "correction", "none")),
    )


def validate_repeated_inputs(frame, request):
    from workbench.engine.packs.repeated_measures_anova import prepare_repeated_design

    prepare_repeated_design(frame, **_repeated_input(frame, request))


def execute_repeated_measures(frame: pd.DataFrame | None, request: Request) -> Result:
    from workbench.engine.packs.repeated_measures_anova import fit_repeated_measures_anova

    source = _frame(frame)
    return fit_repeated_measures_anova(source, **_repeated_input(source, request))


def check_resampling(operation_id, bindings, options):
    if operation_id not in _RESAMPLING_EXECUTORS:
        raise P7PackAdapterError(f"resampling adapter received unsupported operation: {operation_id}")


def execute_resampling(frame: pd.DataFrame | None, request: Request) -> Result:
    source = _frame(frame)
    operation_id, bindings, options = _request_parts(request)
    _require_columns(source, bindings)
    try:
        return _RESAMPLING_EXECUTORS[operation_id](source, bindings, options)
    except KeyError as exc:
        raise P7PackAdapterError(
            f"resampling adapter received unsupported operation: {operation_id}"
        ) from exc


def _execute_resampling_bootstrap(
    source: pd.DataFrame, bindings: Mapping[str, object], options: Mapping[str, object]
) -> Result:
    from workbench.engine.packs.resampling import run_bootstrap

    return run_bootstrap(_values(source, _binding(bindings, "values")), **dict(options))


def _execute_resampling_permutation(
    source: pd.DataFrame, bindings: Mapping[str, object], options: Mapping[str, object]
) -> Result:
    from workbench.engine.packs.resampling import run_permutation

    return run_permutation(
        _values(source, _binding(bindings, "left")),
        _values(source, _binding(bindings, "right")),
        **dict(options),
    )


_RESAMPLING_EXECUTORS: Mapping[
    str,
    Callable[[pd.DataFrame, Mapping[str, object], Mapping[str, object]], Result],
] = MappingProxyType(
    {
        "resampling.bootstrap": _execute_resampling_bootstrap,
        "resampling.permutation": _execute_resampling_permutation,
    }
)


def execute_roc(frame: pd.DataFrame | None, request: Request) -> Result:
    source = _frame(frame)
    operation_id, bindings, options = _request_parts(request)
    _require_columns(source, bindings)
    from workbench.engine.packs.roc_diagnostics import run_roc_diagnostics

    positive_label = _option(options, "positive_label")
    kwargs = {
        key: options[key]
        for key in (
            "score_semantics",
            "threshold_policy",
            "quantile_grid_size",
            "max_thresholds",
            "missing_policy",
            "constraint_policy",
            "cost_policy",
            "calibration_method",
            "n_bins",
            "max_bins",
        )
        if key in options
    }
    return run_roc_diagnostics(
        operation_id,
        source[_binding(bindings, "truth")].to_numpy(),
        _values(source, _binding(bindings, "scores")),
        positive_label=positive_label,
        **kwargs,
    )

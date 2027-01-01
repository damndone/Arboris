"""Statistical test kernels: Welch statistics, effect sizes, group summaries, named one/two-sample, ANOVA post-hoc and variance/normality tests."""

from __future__ import annotations

import math
from statistics import StatisticsError
from itertools import combinations
from collections.abc import Mapping, Sequence
from typing import Any
import numpy as np
import pandas as pd
from scipy import special, stats

from . import native_kernels
from .data_v2 import all_finite
from .contracts.model.result_versions import fit_policy
from .econometrics.fit_support import relative_groups
from .econometrics.normalize import log_joint_tail, log_tail, store_log_tail
from .native_studentized_range import accelerate_statsmodels_tukey, exact_tukey_tails, range_critical
from .statistical_test_values import _safe_float, group_labels, measurement_unit, normalized_groups, require_real_values


def mann_whitney_log_tail(left, right, statistic, alternative="two-sided"):
    n, m = len(left), len(right)
    ranks = stats.rankdata(np.concatenate([left, right]))
    variance = n*m*(n+m+1)*stats.tiecorrect(ranks)/12
    distance = statistic - n*m/2
    if alternative == "two-sided":
        distance = abs(distance)
    elif alternative == "less":
        distance = -distance
    z = (distance - .5)/math.sqrt(variance)
    return log_tail(z, None) if alternative == "two-sided" else float(special.log_ndtr(-z))


def correlation_log_tail(r, n):
    df = n-2
    return log_tail(abs(r)*math.sqrt(df/((1-r)*(1+r))), df)


def _welch_t_statistics(
    left: Sequence[float], right: Sequence[float]
) -> tuple[float | None, float | None, list[str]]:
    """Compute Welch's statistic without asking SciPy to divide by zero.

    SciPy's t-test is still the reference for ordinary inputs, but its
    warning-producing moment path is not useful for a declared zero-variance
    boundary. Returning a typed warning keeps that boundary visible to the
    result contract while preserving the finite Welch calculation when only
    one group is constant.
    """
    return welch_inference(left, right)[:3]


def _float_values(values: Sequence[float]) -> list[float] | np.ndarray:
    """The values as floats. A 1-D float64 array stays one, contiguous: the same values in the
    same order, so the Python sum and the numpy variance of it are the same bits."""
    if type(values) is np.ndarray and values.dtype == np.float64 and values.ndim == 1:
        return np.ascontiguousarray(values)
    return [float(value) for value in values]


def welch_inference(left, right):
    if not isinstance(left, _GroupSummary):
        left = _GroupSummary(_float_values(left))
        right = _GroupSummary(_float_values(right))
    left, right, _ = _comparable_pair(left, right)
    left_variance = left.variance
    right_variance = right.variance
    standard_error_squared = (
        left_variance / left.n + right_variance / right.n
    )
    warning_codes = (
        ["T_TEST_ZERO_VARIANCE"]
        if left_variance == 0 or right_variance == 0
        else []
    )
    if standard_error_squared <= 0:
        return None, None, warning_codes or ["T_TEST_ZERO_VARIANCE"], None
    statistic = (
        left.total / left.n - right.total / right.n
    ) / math.sqrt(standard_error_squared)
    denominator = (
        (left_variance / left.n) ** 2 / (left.n - 1)
        + (right_variance / right.n) ** 2 / (right.n - 1)
    )
    if denominator <= 0:
        return None, None, warning_codes or ["T_TEST_ZERO_VARIANCE"], None
    degrees_of_freedom = standard_error_squared**2 / denominator
    p_value = 2.0 * float(stats.t.sf(abs(statistic), degrees_of_freedom))
    return statistic, p_value, warning_codes, degrees_of_freedom


def sample_variance(values: Sequence[float]) -> float:
    """Sample variance (ddof=1), as ``statistics.variance`` computes it.

    ``statistics.variance`` works in exact fractions: correct, and minutes long
    on a million observations. This is the compensated two-pass algorithm in
    numpy; a constant sequence is exactly 0.0, so the zero-variance
    rejections that depend on it still fire.
    """

    array = np.asarray(values, dtype=float)
    if array.size < 2:
        raise StatisticsError("variance requires at least two data points")
    if array.max() == array.min():
        return 0.0
    return float(_centered_sum_of_squares(array, array.mean()) / (array.size - 1))


def _centered_sum_of_squares(array, mean):
    deviations = array - mean
    return np.dot(deviations, deviations) - deviations.sum() ** 2 / array.size


def _finite_array(values: Sequence[float], *, label: str, minimum: int = 2) -> np.ndarray:
    if fit_policy() >= 7:
        require_real_values(values, label)
    array = np.asarray(values, dtype=float)
    if array.size < minimum:
        raise ValueError(f"{label} requires at least two observations")
    if not all_finite(array):
        raise ValueError(f"{label} requires finite observations")
    return array


def _finite_values(values: Sequence[float], *, label: str, minimum: int = 2) -> np.ndarray:
    """Preserve the contiguous reduction order of the original list round-trip."""
    return np.require(_finite_array(values, label=label, minimum=minimum), requirements=["C", "A"])


def _evidence_result(
    *,
    test_id: str,
    test_type: str,
    nobs: int,
    statistic: float | None,
    p_value: float | None,
    effect_size: dict[str, Any] | None,
    assumptions: list[str],
    warnings: list[str] | None = None,
) -> dict[str, Any]:
    return {
        "test_id": test_id,
        "test_version": 1,
        "test_type": test_type,
        "nobs": nobs,
        "statistic": _safe_float(statistic),
        "p_value": _safe_float(p_value),
        "effect_size": effect_size,
        "assumptions": assumptions,
        "warnings": warnings or [],
    }


def cohens_d(left: Sequence[float], right: Sequence[float]) -> dict[str, Any]:
    left_values = _finite_values(left, label="left", minimum=2)
    right_values = _finite_values(right, label="right", minimum=2)
    # scipy.stats.tvar emits a RuntimeWarning for the constant/near-constant
    # groups that this function is required to reject. The standard-library
    # implementation preserves sample-variance semantics without turning a
    # predictable typed rejection into numerical warning noise.
    return _cohens_d_from(_GroupSummary(left_values), _GroupSummary(right_values))


class _GroupSummary:
    """A group's count, sum and sample variance, each computed once.

    The pairwise effect sizes of a grouping reuse each group many times; on a
    1,000,000-row import every comparison re-copied and re-converted both
    groups (268 Cohen's d and 272 Welch tests). The same Python sum and the
    same numpy variance of the same values are used, so results are
    bit-identical to computing them per comparison.
    """

    __slots__ = ("values", "n", "total", "_variance", "peak")

    def __init__(self, values: list[float] | np.ndarray) -> None:
        self.values = values
        self.n = len(values)
        self.peak = None
        # Stream Python floats in the original order, preserving builtin sum's
        # compensated reduction without retaining a boxed observation list.
        # native_kernels.python_sum repeats that reduction for float64 arrays, without the loop.
        native = native_kernels.python_sum(values) if isinstance(values, np.ndarray) else None
        if native is not None:
            self.total = native
        else:
            self.total = sum(map(float, values)) if isinstance(values, np.ndarray) else sum(values)
        self._variance: float | None = None

    @property
    def variance(self) -> float:
        if self._variance is None:
            self._variance = sample_variance(self.values)
        return self._variance


def _comparable_pair(left, right):
    if fit_policy() < 7:
        return left, right, 1.
    for group in (left, right):
        if group.peak is None:
            data = np.asarray(group.values, dtype=float)
            group.peak = max(abs(float(data.min())), abs(float(data.max())))
    if measurement_unit(max(left.peak, right.peak)) == 1:
        return left, right, 1.
    groups, unit = normalized_groups({0: np.asarray(left.values), 1: np.asarray(right.values)})
    return _GroupSummary(groups[0]), _GroupSummary(groups[1]), unit


def _cohens_d_from(left: _GroupSummary, right: _GroupSummary) -> dict[str, Any]:
    left, right, unit = _comparable_pair(left, right)
    pooled_variance = (
        (left.n - 1) * left.variance + (right.n - 1) * right.variance
    ) / (left.n + right.n - 2)
    pooled_sd = math.sqrt(pooled_variance)
    if pooled_sd == 0:
        raise ValueError("cohens_d requires non-constant groups")
    return {
        "effect_size_name": "cohens_d",
        "value": (left.total / left.n - right.total / right.n) / pooled_sd,
        "pooled_sd": pooled_sd * unit,
        "nobs": left.n + right.n,
    }


def _group_arrays(groups):
    if fit_policy() >= 7:
        groups = dict(zip(group_labels(groups), relative_groups(groups).values(), strict=True))
    arrays = {str(k): np.ascontiguousarray(_finite_array(v, label=f"group {k}")) for k, v in groups.items()}
    return normalized_groups(arrays) if fit_policy() >= 7 and arrays else (arrays, 1.)


def _group_sums_of_squares(groups: Mapping[str, Sequence[float]], name: str) -> tuple[float, float, int, int]:
    """Between- and within-group sums of squares, each group's mean computed once."""

    # The previous list round-trip made C-contiguous arrays. Keep that reduction
    # order for strided/Fortran inputs while reusing already contiguous buffers.
    arrays, _ = _group_arrays(groups)
    if len(arrays) < 2:
        raise ValueError(f"{name} requires at least two groups")
    total_n = sum(array.size for array in arrays.values())
    grand_mean = sum(float(array.sum()) for array in arrays.values()) / total_n
    between = 0.0
    within = 0.0
    for array in arrays.values():
        mean = float(array.mean())
        between += array.size * (mean - grand_mean) ** 2
        if fit_policy() >= 7:
            if array.min() != array.max():
                within += float(_centered_sum_of_squares(array, mean))
        else:
            deviations = array - mean
            within += float(np.dot(deviations, deviations))
    return between, within, len(arrays), total_n


def eta_squared(groups: Mapping[str, Sequence[float]]) -> dict[str, Any]:
    between, within, _groups, total_n = _group_sums_of_squares(groups, "eta_squared")
    total = between + within
    if total == 0:
        raise ValueError("eta_squared requires non-constant observations")
    return {"effect_size_name": "eta_squared", "value": between / total, "nobs": total_n}


def omega_squared(groups: Mapping[str, Sequence[float]]) -> dict[str, Any]:
    between, within, group_count, total_n = _group_sums_of_squares(groups, "omega_squared")
    degrees_between = group_count - 1
    degrees_within = total_n - group_count
    mean_within = within / degrees_within if degrees_within else 0.0
    denominator = between + within + mean_within
    value = (between - degrees_between * mean_within) / denominator if denominator else 0.0
    return {"effect_size_name": "omega_squared", "value": value, "nobs": total_n}


def attach_t_probability(row, df, *, multiplicity=1):
    p = row["p_value"]
    t = row["statistic"]
    if fit_policy() >= 7 and p is not None and t is not None and p < np.finfo(float).tiny*multiplicity:
        store_log_tail(row, log_tail(abs(t), df)+math.log(multiplicity))
    return row


def attach_joint_probability(row, df, residual_df=None):
    p = row["p_value"]
    if fit_policy() >= 7 and p is not None and p < np.finfo(float).tiny and row["statistic"] is not None:
        store_log_tail(row, log_joint_tail(row["statistic"], df, residual_df))
    return row


def _group_unavailable(label):
    reason = (f"No usable within-group variation for {label}. Check the outcome and group sizes, "
              "or compare the observed means descriptively.")
    return dict(statistic=None, p_value=None, warnings=[reason], inference_unavailable_reason=reason)


def anova_inference(samples, label):
    current = fit_policy() >= 7
    if current:
        between, within, count, total = _group_sums_of_squares(dict(enumerate(samples)), label)
        if not within:
            return _group_unavailable(label)
        statistic = (between / (count-1)) / (within / (total-count))
        probability = stats.f.sf(statistic, count-1, total-count)
    else:
        statistic, probability = stats.f_oneway(*samples)
    row = dict(statistic=_safe_float(statistic), p_value=_safe_float(probability))
    if current:
        if row["statistic"] is None or row["p_value"] is None:
            return _group_unavailable(label)
        attach_joint_probability(row, count-1, total-count)
    return row


def posthoc_anova(groups: Mapping[str, Sequence[float]], *, correction: str, label=None) -> dict[str, Any]:
    # The old list round-trip made contiguous float64 groups. Keep that
    # reduction order for strided inputs without boxing each observation.
    arrays, unit = _group_arrays(groups)
    if len(arrays) < 2:
        raise ValueError("posthoc_anova requires at least two groups")
    if correction not in {"tukey", "bonferroni"}:
        raise ValueError("correction must be tukey or bonferroni")
    sizes = tuple(map(len, arrays.values()))
    inference = anova_inference(tuple(arrays.values()), label or ", ".join(arrays))
    comparisons: list[dict[str, Any]] = []
    if "inference_unavailable_reason" in inference:
        return dict(_evidence_result(test_id="anova_posthoc", test_type="anova_posthoc", nobs=sum(sizes),
                                     statistic=None, p_value=None, effect_size=None,
                                     assumptions=["within-group variation"]),
                    **inference, correction=correction, family="all_group_pairs", comparisons=[])
    if correction == "tukey":
        values = np.concatenate(tuple(arrays.values()))
        labels = np.repeat(np.asarray(tuple(arrays)), sizes)
        comparisons = statsmodels_pairwise_tukey(values, labels)
    else:
        pairs = list(combinations(arrays, 2))
        summaries = {key: _GroupSummary(values) for key, values in arrays.items()} if fit_policy() >= 7 else {}
        for left_name, right_name in pairs:
            df = None
            if summaries:
                left, right = summaries[left_name], summaries[right_name]
                pair_stat, pair_p, _, df = welch_inference(left, right)
                if df is None:
                    comparisons.append(dict(group1=left_name, group2=right_name, correction=correction,
                                            effect_size=None, **_group_unavailable(f"{left_name} vs {right_name}")))
                    continue
                effect = _cohens_d_from(left, right)
            else:
                pair_stat, pair_p = stats.ttest_ind(arrays[left_name], arrays[right_name], equal_var=False)
                effect = cohens_d(arrays[left_name], arrays[right_name])
            comparisons.append(
                {
                    "group1": left_name,
                    "group2": right_name,
                    "statistic": _safe_float(pair_stat),
                    "p_value": min(1.0, float(pair_p) * len(pairs)),
                    "correction": "bonferroni",
                    "effect_size": effect,
                }
            )
            attach_t_probability(comparisons[-1], df, multiplicity=len(pairs))
    if unit != 1:
        for pair in comparisons:
            for field in ("mean_difference", "ci_low", "ci_high"):
                if field in pair:
                    pair[field] *= unit
            if pair.get("effect_size"):
                pair["effect_size"]["pooled_sd"] *= unit
    result = _evidence_result(
        test_id="anova_posthoc",
        test_type="anova_posthoc",
        nobs=sum(sizes),
        statistic=inference["statistic"],
        p_value=inference["p_value"],
        effect_size=eta_squared(arrays),
        assumptions=["independent observations", "approximately normal residuals", "homogeneous variance"],
    )
    result.update(inference, correction=correction, family="all_group_pairs", comparisons=comparisons)
    return result


def statsmodels_pairwise_tukey(values: Sequence[float], labels: Sequence[str]) -> list[dict[str, Any]]:
    from statsmodels.stats.multicomp import pairwise_tukeyhsd

    accelerate_statsmodels_tukey()
    if fit_policy() >= 7:
        with exact_tukey_tails() as tail:
            fit = pairwise_tukeyhsd(values, labels)
        names = fit.groupsunique
        critical = range_critical(len(names), fit.df_total, .05)
        pairs = []
        for (left, right), difference, se in zip(combinations(names, 2), fit.meandiffs, fit.std_pairs, strict=True):
            if not math.isfinite(se) or se <= 0:
                raise ValueError(f"Cannot estimate the range for {left} and {right}. Check within-group variation.")
            q = abs(difference)/se
            logged = tail(q, len(names), fit.df_total)
            row = dict(group1=str(left), group2=str(right), mean_difference=float(difference),
                       ci_low=float(difference-critical*se), ci_high=float(difference+critical*se),
                       reject=logged < math.log(.05), correction="tukey")
            store_log_tail(row, logged)
            pairs.append(row)
        return pairs
    table = pairwise_tukeyhsd(values, labels).summary().data
    headers = [str(header) for header in table[0]]
    comparisons: list[dict[str, Any]] = []
    for row in table[1:]:
        raw = dict(zip(headers, row, strict=True))
        comparisons.append(
            {
                "group1": str(raw["group1"]),
                "group2": str(raw["group2"]),
                "mean_difference": _safe_float(raw["meandiff"]),
                "p_value": _safe_float(raw["p-adj"]),
                "ci_low": _safe_float(raw["lower"]),
                "ci_high": _safe_float(raw["upper"]),
                "reject": bool(raw["reject"]),
                "correction": "tukey",
            }
        )
    return comparisons


def _mean_interval(mean: float, variance: float, n: int, level: float = 0.95, *, unit=1.) -> dict[str, Any] | None:
    """Student t interval for a mean, n - 1 df, as Stata's ttest and R's t.test print it.

    QRData 106 (3f281a47 round) asked for the interval of a paired difference; the results had none,
    so the model worked it out by hand and the numeric check could not tie it to a result.
    """

    standard_error = math.sqrt(variance / n) * unit
    if standard_error == 0:
        return None
    half_width = float(stats.t.ppf(0.5 + level / 2, n - 1)) * standard_error
    return {"level": level, "estimate": _safe_float(mean), "std_error": _safe_float(standard_error),
            "lower": _safe_float(mean - half_width), "upper": _safe_float(mean + half_width),
            "method": "Student t, n - 1 degrees of freedom"}


def one_sample_t_test(values: Sequence[float], *, population_mean: float) -> dict[str, Any]:
    observations = _finite_values(values, label="one_sample_t_test")
    unit = 1.
    if fit_policy() >= 7:
        samples, unit = normalized_groups({"sample": observations})
        observations = samples["sample"]
    summary = _GroupSummary(observations)
    constant = fit_policy() >= 7 and not summary.variance
    statistic, p_value = (None, None) if constant else stats.ttest_1samp(observations, population_mean / unit)
    result = _evidence_result(
        test_id="one_sample_t_test",
        test_type="one_sample_t_test",
        nobs=len(observations),
        statistic=statistic,
        p_value=p_value,
        effect_size={"effect_size_name": "mean_difference", "value": summary.total / summary.n * unit - population_mean},
        assumptions=["independent observations", "approximately normal observations"],
    )
    if constant:
        result.update(_group_unavailable("the one-sample test"))
        return result
    attach_t_probability(result, summary.n-1)
    interval = _mean_interval(math.fsum(observations) / summary.n * unit, summary.variance, summary.n, unit=unit)
    if interval is not None:
        result["confidence_interval"] = {**interval, "of": "mean"}
    return result


def paired_t_test(left: Sequence[float], right: Sequence[float]) -> dict[str, Any]:
    left_values = _finite_values(left, label="paired_t_test")
    right_values = _finite_values(right, label="paired_t_test")
    if len(left_values) != len(right_values):
        raise ValueError("paired_t_test requires equal-length pairs")
    # First minus second, as Stata's `ttest a == b`, R's t.test(a, b, paired=TRUE) and SciPy's ttest_rel.
    try:
        with np.errstate(over="raise"):
            differences = left_values - right_values
    except FloatingPointError as exc:
        raise ValueError("paired_t_test requires finite paired differences") from exc
    current = fit_policy() >= 7
    unit = 1.
    if current:
        samples, unit = normalized_groups({"paired differences": differences})
        differences = samples["paired differences"]
    mean_difference = math.fsum(differences) / len(differences)
    difference_variance = sample_variance(differences)
    constant = (math.sqrt(difference_variance) <= 10*np.finfo(float).eps*abs(mean_difference) if current
                else math.isclose(difference_variance, 0.0, abs_tol=1e-24))
    if constant:
        statistic = None
        p_value = 0.0 if not current and mean_difference != 0 else None
        warning_codes = ["PAIRED_T_ZERO_VARIANCE"]
    else:
        statistic = mean_difference / math.sqrt(difference_variance / len(differences))
        p_value = 2.0 * float(stats.t.sf(abs(statistic), len(differences) - 1))
        warning_codes = []
    mean_difference *= unit
    result = _evidence_result(
        test_id="paired_t_test",
        test_type="paired_t_test",
        nobs=len(left_values),
        statistic=statistic,
        p_value=p_value,
        effect_size={"effect_size_name": "mean_paired_difference", "value": mean_difference},
        assumptions=["valid one-to-one pairing", "approximately normal paired differences"],
        warnings=warning_codes,
    )
    if current and constant:
        result["inference_unavailable_reason"] = _group_unavailable("the paired differences")["inference_unavailable_reason"]
        return result
    attach_t_probability(result, len(differences)-1)
    interval = _mean_interval(mean_difference, difference_variance, len(differences), unit=unit)
    if interval is not None:
        result["confidence_interval"] = {**interval, "of": "mean paired difference (first minus second)"}
    return result


def wilcoxon_signed_rank(left: Sequence[float], right: Sequence[float]) -> dict[str, Any]:
    left_values = _finite_values(left, label="wilcoxon_signed_rank")
    right_values = _finite_values(right, label="wilcoxon_signed_rank")
    if len(left_values) != len(right_values):
        raise ValueError("wilcoxon_signed_rank requires equal-length pairs")
    statistic, p_value = stats.wilcoxon(left_values, right_values)
    row = _evidence_result(
        test_id="wilcoxon_signed_rank",
        test_type="wilcoxon_signed_rank",
        nobs=len(left_values),
        statistic=statistic,
        p_value=p_value,
        effect_size={"effect_size_name": "median_paired_difference", "value": float(pd.Series(left_values).subtract(right_values).median())},
        assumptions=["valid one-to-one pairing", "symmetric paired differences for signed-rank interpretation"],
    )
    if fit_policy() >= 7 and p_value < np.finfo(float).tiny:
        signed = stats.wilcoxon(left_values, right_values, method="asymptotic")
        store_log_tail(row, log_tail(abs(signed.zstatistic), None))
    return row


def variance_and_normality_tests(groups: Mapping[str, Sequence[float]]) -> list[dict[str, Any]]:
    # The same finite float values as _finite_values gives, kept as arrays:
    # scipy and sample_variance convert lists to exactly these arrays anyway.
    arrays = [_finite_array(values, label=f"group {name}") for name, values in groups.items()]
    if len(arrays) < 2:
        raise ValueError("variance tests require at least two groups")
    if fit_policy() >= 7:
        normalized, _ = normalized_groups(dict(enumerate(arrays)))
        arrays = list(normalized.values())
    combined = np.concatenate(arrays)
    zero_variance_group = any(sample_variance(values) == 0 for values in arrays)
    if zero_variance_group:
        levene_stat, levene_p = None, None
        bartlett_stat, bartlett_p = None, None
    else:
        levene_stat, levene_p = stats.levene(*arrays, center="median")
        bartlett_stat, bartlett_p = stats.bartlett(*arrays)
    if sample_variance(combined) == 0:
        shapiro_stat, shapiro_p = None, None
        shapiro_warnings = ["SHAPIRO_ZERO_VARIANCE"]
    else:
        shapiro_stat, shapiro_p = stats.shapiro(combined)
        shapiro_warnings = []
    variance_warnings = ["ZERO_VARIANCE_GROUP"] if zero_variance_group else []
    results = [
        _evidence_result(
            test_id="levene",
            test_type="levene",
            nobs=len(combined),
            statistic=levene_stat,
            p_value=levene_p,
            effect_size=None,
            assumptions=["independent observations", "groups contain at least two finite values"],
            warnings=variance_warnings,
        ),
        _evidence_result(
            test_id="bartlett",
            test_type="bartlett",
            nobs=len(combined),
            statistic=bartlett_stat,
            p_value=bartlett_p,
            effect_size=None,
            assumptions=["independent observations", "approximately normal groups"],
            warnings=variance_warnings,
        ),
        _evidence_result(
            test_id="shapiro_wilk",
            test_type="shapiro_wilk",
            nobs=len(combined),
            statistic=shapiro_stat,
            p_value=shapiro_p,
            effect_size=None,
            assumptions=["independent observations", "sample size is within Shapiro-Wilk operating range"],
            warnings=shapiro_warnings,
        ),
    ]
    if fit_policy() >= 7:
        attach_joint_probability(results[0], len(arrays)-1, len(combined)-len(arrays))
        attach_joint_probability(results[1], len(arrays)-1)
    return results

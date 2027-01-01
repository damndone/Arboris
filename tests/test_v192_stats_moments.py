"""Moments, mean tests, analysis of variance and Pearson's r against exact arithmetic, R and the present path."""

import json
import math
from fractions import Fraction
from pathlib import Path

import numpy as np
import pytest
from scipy import stats

from workbench.statistical_test_kernels import one_sample_t_test, paired_t_test, posthoc_anova, _welch_t_statistics
from workbench.stats_v2 import (
    mean_difference_test, mean_test, one_way_anova, pearson_correlation, summarize_moments)

R = json.loads((Path(__file__).parent / "fixtures/v192_data_operations/statistics.json").read_text(encoding="utf-8"))
OFFSETS = [0., 1e6, 1e12, -1e15]


def exact(values):
    values = [Fraction(float(value)) for value in values]
    mean = sum(values) / len(values)
    return mean, [sum((value - mean) ** power for value in values) for power in (2, 3, 4)]


def root(value):
    """Square root of a rational with far more digits than a double."""
    scale = 1 << 400
    return Fraction(math.isqrt(value.numerator * scale * scale // value.denominator), scale)


def close(actual, expected, rel=4e-15):
    assert abs(Fraction(actual) - expected) <= Fraction(rel) * abs(expected), (actual, float(expected))


def samples(offset, seed=51):
    rng = np.random.default_rng(seed)
    return [np.round(rng.normal(shift, 2., size), 3) + offset for shift, size in ((0., 400), (.3, 150), (.5, 37))]


@pytest.mark.parametrize("offset", OFFSETS)
def test_moments_are_exact_to_the_last_digits_at_any_offset(offset):
    for sample in samples(offset):
        mean, (second, third, fourth) = exact(sample)
        n, result = len(sample), summarize_moments(sample)
        assert result["mean"] == float(mean)
        close(result["variance"], second / (n - 1))
        spread = second / n
        close(result["kurtosis"], fourth / n / spread**2, 1e-14)
        close(result["skewness"], third / n / (spread * root(spread)), 1e-13)


@pytest.mark.parametrize("offset", OFFSETS)
def test_statistics_are_exact_to_the_last_digits_at_any_offset(offset):
    left, right, third = samples(offset)
    (a, (aa, _, _)), (b, (bb, _, _)), (c, (cc, _, _)) = map(exact, (left, right, third))
    n, m, k = map(len, (left, right, third))
    close(mean_test(left, against=offset)["statistic"], (a - Fraction(offset)) / root(aa / (n - 1) / n), 1e-13)
    close(mean_difference_test(left, right)["statistic"], (a - b) / root(aa / (n - 1) / n + bb / (m - 1) / m), 1e-13)
    pooled = (aa + bb) / (n + m - 2)
    close(mean_difference_test(left, right, equal_variances=True)["statistic"],
          (a - b) / root(pooled * (Fraction(1, n) + Fraction(1, m))), 1e-13)
    grand = (a * n + b * m + c * k) / (n + m + k)
    between = n * (a - grand) ** 2 + m * (b - grand) ** 2 + k * (c - grand) ** 2
    result = one_way_anova([left, right, third])
    close(result["statistic"], between / 2 / ((aa + bb + cc) / (n + m + k - 3)), 1e-13)
    x, y = left[:m], right
    (p, (pp, _, _)), (q, (qq, _, _)) = exact(x), exact(y)
    product = sum((Fraction(u) - p) * (Fraction(v) - q) for u, v in zip(x.tolist(), y.tolist()))
    close(pearson_correlation(x, y)[0], product / root(pp * qq), 1e-13)


def same(actual, expected, rel=1e-12):
    for name, value in expected.items():
        assert actual[name] == pytest.approx(value, rel=rel, abs=0), name


def test_results_match_r():
    a, b, c = (np.array(R[name]) for name in "abc")
    same(mean_test(a, against=5.), R["one"])
    same(mean_test(a[:6] - b), R["paired"])
    same(mean_difference_test(a, b), R["welch"])
    same(mean_difference_test(a, b, equal_variances=True), R["student"])
    same(one_way_anova([a, b, c]), R["anova"])
    assert pearson_correlation(a[:6], b) == pytest.approx(R["pearson"], rel=1e-12, abs=0)
    same(summarize_moments(a), {name: R[name] for name in ("variance", "skewness", "kurtosis")})


def test_ordinary_samples_match_the_present_path():
    for seed in range(20):
        left, right, third = samples(0., seed)
        t = _welch_t_statistics(left, right)
        assert (mean_difference_test(left, right)["statistic"], mean_difference_test(left, right)["p_value"]) == pytest.approx(
            t[:2], rel=1e-11, abs=0)
        for actual, present in (
            (mean_test(left, against=.25), one_sample_t_test(left, population_mean=.25)),
            (mean_test(left[:150] - right), paired_t_test(left[:150], right)),
            (one_way_anova([left, right, third]), posthoc_anova({"a": left, "b": right, "c": third}, correction="bonferroni")),
        ):
            assert (actual["statistic"], actual["p_value"]) == pytest.approx(
                (present["statistic"], present["p_value"]), rel=1e-11, abs=0)
        assert pearson_correlation(left[:150], right) == pytest.approx(
            tuple(stats.pearsonr(left[:150], right)), rel=1e-11, abs=0)


def test_an_offset_costs_the_present_path_digits_that_the_kernel_keeps():
    left, right, _ = samples(1e12)
    (a, (aa, _, _)), (b, (bb, _, _)) = exact(left), exact(right)
    n, m = len(left), len(right)
    truth = (a - b) / root(aa / (n - 1) / n + bb / (m - 1) / m)
    present, actual = _welch_t_statistics(left, right)[0], mean_difference_test(left, right)["statistic"]
    error = [abs(Fraction(value) / truth - 1) for value in (actual, present)]
    assert error[0] < Fraction(1, 10**13) < error[1]


@pytest.mark.parametrize("scale", [2.**-700, 2.**700, 2.**-990])
def test_the_unit_of_the_data_changes_no_statistic(scale):
    left, right, third = (np.round(sample * 8) for sample in samples(0.))
    pairs = [(mean_test(left), mean_test(left * scale)), (mean_difference_test(left, right), mean_difference_test(left * scale, right * scale)),
             (one_way_anova([left, right, third]), one_way_anova([left * scale, right * scale, third * scale])),
             (mean_difference_test(left, right, equal_variances=True),
              mean_difference_test(left * scale, right * scale, equal_variances=True))]
    for plain, scaled in pairs:
        for name in ("statistic", "p_value", "df"):
            assert scaled[name] == pytest.approx(plain[name], rel=1e-12, abs=0)
    assert pearson_correlation(left[:150] * scale, right) == pytest.approx(pearson_correlation(left[:150], right), rel=1e-12, abs=0)
    shapes = [summarize_moments(sample) for sample in (left, left * scale)]
    assert shapes[0]["kurtosis"] == pytest.approx(shapes[1]["kurtosis"], rel=1e-12)


def test_a_spread_beyond_a_double_is_absent_and_not_infinite_or_zero():
    for scale in (2.**700, 2.**-700):
        first, second = np.array([1., 2., 4.]) * scale, np.array([3., 5., 9.]) * scale
        assert summarize_moments(first)["variance"] is None
        result = one_way_anova([first, second])
        assert (result["between"], result["within"]) == (None, None) and result["statistic"] > 0


def test_constant_samples():
    assert summarize_moments([.1] * 7) == {"n": 7, "mean": .1, "variance": 0., "skewness": None, "kurtosis": None}
    assert summarize_moments([3.])["variance"] is None
    varied = [1., 2., 4.]
    assert mean_difference_test([.1] * 5, varied)["df"] == 2.
    assert mean_difference_test([.1] * 5, varied)["statistic"] == pytest.approx(
        stats.ttest_ind([.1] * 5, varied, equal_var=False).statistic, rel=1e-13)


@pytest.mark.parametrize("call,reason", [
    (lambda: mean_test([.1] * 4), "do not vary"), (lambda: mean_difference_test([1., 1.], [2., 2.]), "do not vary"),
    (lambda: one_way_anova([[1., 1.], [2., 2.]]), "no group varies"), (lambda: one_way_anova([[1., 2.]]), "two groups"),
    (lambda: one_way_anova([[1.], [2.]]), "more observations than groups"), (lambda: mean_test([1.]), "at least 2 observation"),
    (lambda: mean_test([1., np.nan]), "finite"), (lambda: summarize_moments([]), "at least 1 observation"),
    (lambda: summarize_moments([1.7e308, 1.7e308]), "range of a double"),
    (lambda: pearson_correlation([1., 1., 1.], [1., 2., 3.]), "constant"),
    (lambda: pearson_correlation([1., 2.], [1., 2.]), "three matched"),
    (lambda: pearson_correlation([1., np.inf, 2.], [1., 2., 3.]), "finite")])
def test_an_undefined_statistic_is_refused_with_its_cause(call, reason):
    with pytest.raises(ValueError, match=reason):
        call()


def test_a_perfect_correlation_never_passes_one():
    x = np.arange(10.) * .1
    for y, sign in ((3. * x + .7, 1), (-x, -1), (x * 1e-200, 1), (x * -1e150, -1)):
        r, p = pearson_correlation(x, y)
        assert 1. - 1e-15 <= sign * r <= 1. and 0. <= p < 1e-50

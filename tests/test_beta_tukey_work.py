"""A post-hoc comparison needs one tail per distinct range and must retain underflow evidence."""
from itertools import combinations
import math
from unittest.mock import patch

import numpy as np
import pytest
from statsmodels.stats.multicomp import pairwise_tukeyhsd

from workbench import native_studentized_range as ranges
from workbench.contracts.model.result_versions import applying_fit_policy
from workbench.econometrics.normalize import store_log_tail
from workbench.statistical_test_kernels import statsmodels_pairwise_tukey


def example(counts):
    labels = np.repeat(np.arange(len(counts))[::-1].astype(str), counts)
    values = np.random.default_rng(31).normal(size=len(labels)) + labels.astype(float)
    return values, labels


def test_current_fit_never_integrates_discarded_probabilities():
    inputs = example([8, 6, 7])
    with patch.object(ranges, "_native", return_value=None), \
            patch.object(ranges.studentized_range, "sf", wraps=ranges.studentized_range.sf) as old:
        with applying_fit_policy({"fit_policy_version": 7}):
            current = statsmodels_pairwise_tukey(*inputs)
        assert not old.called, "Compute the precise tail once instead of also integrating the old summary probability."
        with applying_fit_policy({"fit_policy_version": 6}):
            previous = statsmodels_pairwise_tukey(*inputs)
        assert old.call_count == 1
    assert len(previous) == len(current) == 3
    assert any(a["p_value"] != b["p_value"] for a, b in zip(current, previous, strict=True))


@pytest.mark.parametrize("counts", [[5, 6], [8, 6, 7], [6, 6, 6, 6], [4, 9, 7, 8, 3, 4]])
def test_every_pair_retains_the_unrounded_fit(counts):
    inputs = example(counts)
    raw = pairwise_tukeyhsd(*inputs)
    k, df = len(counts), raw.df_total
    critical = ranges.range_critical(k, df, .05)
    expected = []
    for (a, b), d, se in zip(combinations(raw.groupsunique, 2), raw.meandiffs, raw.std_pairs, strict=True):
        log_p = ranges.studentized_log_tail(abs(d)/se, k, df)
        pair = dict(group1=str(a), group2=str(b), mean_difference=float(d), ci_low=float(d-critical*se),
                    ci_high=float(d+critical*se), reject=log_p < math.log(.05), correction="tukey")
        store_log_tail(pair, log_p)
        expected.append(pair)
    assert statsmodels_pairwise_tukey(*inputs) == expected


def test_log_probability_survives_rounding_and_failure():
    labels = np.repeat(["a", "b", "c"], 70)
    sample = np.tile(np.arange(70, dtype=float), 3)
    sample[-70:] += 1e8
    before = statsmodels_pairwise_tukey(sample, labels)
    assert before[0]["p_value"] == 1
    assert before[1]["p_value"] is None and before[1]["log_p_value"] < -745
    with np.errstate(divide="ignore", invalid="ignore"), pytest.raises(ValueError, match="a and b"):
        statsmodels_pairwise_tukey(np.repeat([1., 2., 3.], 70), labels)
    assert statsmodels_pairwise_tukey(sample, labels) == before


def test_no_repeated_log_tails_within_a_fit_or_cached_values_between_fits():
    values, labels = example([11, 10, 9, 12])
    ranges.range_critical(4, len(labels) - 4, .05)
    with patch.object(ranges, "studentized_log_tail", wraps=ranges.studentized_log_tail) as evaluate:
        first = statsmodels_pairwise_tukey(values, labels)
        assert evaluate.call_count == len(first) == 6
        assert first == statsmodels_pairwise_tukey(values, labels)
        assert evaluate.call_count == 2 * len(first)


def test_failed_or_parallel_precise_fit_does_not_change_basic_probabilities():
    from concurrent.futures import ThreadPoolExecutor

    q = np.array([1., 2., 3.])
    expected = ranges.studentized_range.sf(q, 3, 18)
    with patch.object(ranges, "_native", return_value=None):
        with patch.object(ranges, "studentized_log_tail", side_effect=ValueError("incomplete")):
            with pytest.raises(ValueError, match="incomplete"):
                statsmodels_pairwise_tukey(*example([8, 6, 7]))
        with ranges.exact_tukey_tails():
            with ThreadPoolExecutor(max_workers=1) as executor:
                other = executor.submit(ranges.tukey_pvalue, 3, 18, q).result()
        assert other.tobytes() == expected.tobytes()
        assert ranges.tukey_pvalue(3, 18, q).tobytes() == expected.tobytes()

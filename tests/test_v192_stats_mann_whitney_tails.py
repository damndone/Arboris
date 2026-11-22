"""Independent finite-sample oracles for the v2 Mann–Whitney test."""

from itertools import combinations

import pandas as pd
import pytest

from workbench.statistical_tests import run_named_statistical_test
from workbench.stats_v2 import rank_test


def test_exact_two_sided_p_across_entire_unequal_sample_null_distribution():
    # Under exchangeability each of these 120 assignments has equal probability.
    pooled = tuple(range(10))
    assignments = []
    for left in combinations(pooled, 3):
        right = [value for value in pooled if value not in left]
        u = sum(x > y for x in left for y in right)
        assignments.append((left, right, u))

    maximum = 3 * 7
    for left, right, observed in assignments:
        distance = abs(2 * observed - maximum)
        extreme = sum(abs(2 * u - maximum) >= distance for _, _, u in assignments)
        p_value = extreme / len(assignments)
        assert rank_test([left, right]) == (observed, p_value)
        assert rank_test([right, left]) == (maximum - observed, p_value)


@pytest.mark.parametrize("small_size, statistic, p_value", [
    (8, 35, 0.49202190997856632),
    (9, 42, 0.5948534237883254),
])
def test_named_test_switches_from_exact_to_continuity_corrected_at_nine(small_size, statistic, p_value):
    # R 4.6.0 wilcox.test(x, y, exact=(length(x) == 8), correct=TRUE).
    left = list(range(2, 2 * small_size + 1, 2))
    right = [1, 3, 5, 7, 9, 11, 13, 20, 21, 22, 23]
    frame = pd.DataFrame({"value": left + right, "group": ["a"] * len(left) + ["b"] * len(right)})
    payload = run_named_statistical_test(
        frame, family="nonparametric", analysis_columns=["value", "group"], numerical_engine_version="v2",
    )
    row, = payload["results"]
    assert row["numerical_engine_version"] == "v2"
    assert row["statistic"] == statistic
    assert row["p_value"] == pytest.approx(p_value, rel=1e-12, abs=0)

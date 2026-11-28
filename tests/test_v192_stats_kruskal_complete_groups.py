"""Pairwise deletion can leave a selected Kruskal–Wallis test with two groups."""

import pandas as pd
import pytest
from scipy import stats

from workbench.statistical_tests import run_named_statistical_test


@pytest.mark.parametrize("left,right", [
    ([1, 2, 3], [4, 5, 6]),
    ([1, 2, 2], [2, 3, 4]),
])
def test_named_kruskal_uses_h_after_a_group_loses_all_outcomes(left, right):
    frame = pd.DataFrame({
        "outcome": left + right + [None, None],
        "group": ["a"] * len(left) + ["b"] * len(right) + ["c", "c"],
    })
    payload = run_named_statistical_test(
        frame, family="nonparametric", analysis_columns=["outcome", "group"],
        numerical_engine_version="v2",
    )
    row, = payload["results"]
    assert row["test_type"] == "kruskal_wallis"
    assert row["groups"] == ["a", "b"]
    assert row["nobs"] == len(left) + len(right)
    assert row["numerical_engine_version"] == "v2"
    assert (row["statistic"], row["p_value"]) == pytest.approx(
        tuple(stats.kruskal(left, right)), rel=1e-10, abs=0,
    )

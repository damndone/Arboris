"""Only distinct outcome/group columns define v2 named rank-test hypotheses."""

import pandas as pd
import pytest
from scipy import stats

from workbench.statistical_tests import run_named_statistical_test


def test_named_rank_correction_keeps_both_directions_for_distinct_role_eligible_columns():
    frame = pd.DataFrame({
        "score": [1, 1, 1, 2, 2, 2, 3, 3, 3, 3, 3, 3],
        "code": [0, 0, 1, 0, 0, 1, 0, 1, 1, 1, 1, 1],
        "site": list("aaabbbaababb"),
    })
    payload = run_named_statistical_test(
        frame, family="nonparametric", analysis_columns=list(frame), numerical_engine_version="v2",
    )
    expected = {}
    for outcome, group, reference in [
        ("score", "code", stats.mannwhitneyu),
        ("score", "site", stats.mannwhitneyu),
        ("code", "score", stats.kruskal),
        ("code", "site", stats.mannwhitneyu),
    ]:
        samples = [sample for _, sample in frame.groupby(group)[outcome]]
        expected[outcome, group] = reference(*samples).pvalue

    rows = payload["results"]
    assert sorted((row["outcome"], row["group"]) for row in rows) == sorted(expected)
    adjusted = stats.false_discovery_control(list(expected.values()), method="bh")
    adjusted_by_pair = dict(zip(expected, adjusted, strict=True))
    for row in rows:
        pair = row["outcome"], row["group"]
        assert row["p_value"] == pytest.approx(expected[pair], rel=1e-10, abs=0)
        assert row["p_value_corrected"] == pytest.approx(adjusted_by_pair[pair], rel=1e-10, abs=0)

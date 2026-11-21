"""Public statistical workflows checked against base R 4.6.0 reference values."""

import pandas as pd
import pytest

from workbench.statistical_exploration import ExplorationSpec, execute_exploration
from workbench.statistical_tests import run_named_statistical_test, run_statistical_tests


A = [-5., -1., 0., 0., 1., 7.]
B = [-2., 0., 3., 4., 7., 8.]
C = [0., 2., 3., 6., 9.]
Y = [2., 5., 1., 6., 4., 2., 3., 3., 0., 8., -1., 1.]


def assert_result(row, statistic, p_value, nobs):
    assert row["nobs"] == nobs
    assert row["statistic"] == pytest.approx(statistic, rel=1e-10, abs=0)
    assert row["p_value"] == pytest.approx(p_value, rel=1e-10, abs=0)


def test_pairwise_complete_tied_correlations_match_r():
    frame = pd.DataFrame({"x": A + B + [None, 3.], "y": Y + [7., None]})
    def named_rows(family):
        return run_named_statistical_test(frame, family=family, analysis_columns=["x", "y"])["results"]

    pearson, = named_rows("correlations")
    assert_result(pearson, -0.28262592250238960, 0.37342502817667467, 12)
    ranks = {row["test_type"]: row for row in named_rows("rank_correlations")}
    assert_result(ranks["spearman_correlation"], -0.34929297629693162, 0.26576111416526604, 12)
    assert_result(ranks["kendall_correlation"], -0.20800665631950505, 0.36411231648851938, 12)


@pytest.mark.parametrize("groups, section, parametric, rank", [
    ([A, B], "t_tests", (-1.33866926394464136, 0.21031538393460908),
     (10.5, 0.25812854498121751)),
    ([A, B, C], "anova", (1.51983584131326932, 0.25273633974726184),
     (2.88225538971807493, 0.23666072706008492)),
])
def test_group_tests_on_ties_and_missing_outcomes_match_r(groups, section, parametric, rank):
    values = [value for sample in groups for value in sample]
    labels = [label for label, sample in zip("abc", groups) for _ in sample]
    frame = pd.DataFrame({"outcome": values + [None], "group": labels + ["a"]})
    results = run_statistical_tests(frame, analysis_columns=["outcome", "group"])
    parametric_row, = results[section]["results"]
    rank_row, = results["nonparametric"]["results"]
    assert_result(parametric_row, *parametric, len(values))
    assert_result(rank_row, *rank, len(values))


def test_detail_percentiles_match_r_quantile_type_two():
    frame = pd.DataFrame({"value": A + B + [None]})
    spec = ExplorationSpec(operation="summarize_detail", selected_columns=("value",))
    detail = execute_exploration(frame, spec)["variables"]["value"]
    assert detail["percentiles"] == dict(zip(
        ("p1", "p5", "p10", "p25", "p50", "p75", "p90", "p95", "p99"),
        (-5., -5., -2., -0.5, 0.5, 5.5, 7., 8., 8.),
    ))

import numpy as np
import pandas as pd
import pytest

from workbench.statistical_tests import run_named_statistical_test
from workbench.stats_v2 import type2_percentiles, rank_test


def test_sorted_percentiles_use_r_type_two_without_mutating_input():
    values = np.array([7., -1., 0., 0., 1., -5., -2., 0., 3., 4., 7., 8.])
    saved = values.copy()
    np.testing.assert_array_equal(type2_percentiles(values, [99, 1, 25, 50, 75, 100, 0]),
                                  [8., -5., -.5, .5, 5.5, 8., -5.])
    np.testing.assert_array_equal(values, saved)


def test_numeric_boundaries():
    maximum = np.finfo(float).max
    assert type2_percentiles([maximum, maximum], [50])[0] == maximum
    with pytest.raises(ValueError):
        type2_percentiles([1., np.nan], [50])
    with pytest.raises(ValueError):
        type2_percentiles([1., 2.], [-1])
    with pytest.raises(ValueError):
        rank_test([[1., 1.], [1., 1.], [1., 1.]])
    assert rank_test([[1., 1.], [1., 1.]]) == (2., 1.)


@pytest.mark.parametrize("groups, target", [
    ([[-5,-1,0,0,1,7], [-2,0,3,4,7,8]], (10.5, .25812854498121751)),
    ([[-5,-1,0,0,1,7], [-2,0,3,4,7,8], [0,2,3,6,9]],
     (2.88225538971807493, .23666072706008492)),
    ([[1,2,3,4], [5,6,7,8]], (0., 2/70)),
    ([[0,3,5,7], [1,2,4,6,8]], (9., .90476190476190488)),
])
def test_named_rust_rank_tests_match_r(groups, target):
    frame = pd.DataFrame([(observation, str(index)) for index, sample in enumerate(groups)
                          for observation in sample] + [(None, "0")], columns=["value", "group"])
    result = run_named_statistical_test(frame, family="nonparametric",
                                        analysis_columns=["value", "group"], numerical_engine_version="v2")
    row, = result["results"]
    assert row["numerical_engine_version"] == "v2"
    assert row["nobs"] == sum(map(len, groups))
    assert (row["statistic"], row["p_value"]) == pytest.approx(target, rel=1e-10, abs=0)


def test_grouped_detail_uses_selected_percentile_engine_including_empty_groups():
    from workbench.statistical_exploration import ExplorationSpec, execute_exploration

    frame = pd.DataFrame({"value": [5., 1., 3., 7., None], "group": ["a","a","a","a","b"]})
    spec = ExplorationSpec(operation="summarize_detail", selected_columns=("value",),
                           options={"group_by": "group", "percentile_engine_version": "v2"})
    rows = execute_exploration(frame, spec)["groups"]
    a, b = [row["variables"]["value"] for row in rows]
    assert a["percentile_engine_version"] == b["percentile_engine_version"] == "v2"
    assert [a["percentiles"][key] for key in ["p25","p50","p75"]] == [2.,4.,6.]
    assert set(b["percentiles"].values()) == {None}


def test_rank_refuses_integer_precision_loss_and_oversize_exact_instead_of_approximating():
    with pytest.raises(ValueError, match="exact float64"):
        rank_test([np.array([2**53, 2**53 + 1]), [1, 2]])
    with pytest.raises(ValueError, match="exact Mann-Whitney"):
        rank_test([[0], np.arange(1, 65538)])


def test_seeded_rank_differences_and_repeatability():
    from scipy import stats

    rng = np.random.default_rng(192)
    for count, tied in [(2, True), (2, False), (3, True), (3, False)]:
        for _ in range(32):
            groups = [rng.integers(-5, 6, 7 + j) if tied else rng.normal(size=7 + j)
                      for j in range(count)]
            expected = stats.mannwhitneyu(*groups) if count == 2 else stats.kruskal(*groups)
            actual = rank_test(groups)
            assert actual == pytest.approx(tuple(expected), abs=1e-10, rel=0)
            assert np.asarray(actual).tobytes() == np.asarray(rank_test(groups)).tobytes()

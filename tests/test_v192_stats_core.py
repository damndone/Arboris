"""Rank test inputs, distribution tails and HTTP results.

Public statistical workflows checked against base R 4.6.0 reference values."""
import numpy as np
import pandas as pd
import pytest
from scipy import stats
from workbench.statistical_tests import run_named_statistical_test
from workbench.stats_v2 import type2_percentiles, rank_test
from itertools import combinations
from fastapi.testclient import TestClient
from tests.test_data_column_cast import _source_project
from workbench.app import app
from workbench.statistical_tests import run_statistical_tests
from workbench.statistical_exploration import ExplorationSpec, execute_exploration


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


def named_rank_rows(x, y):
    result = run_named_statistical_test(pd.DataFrame({"x": x, "y": y}), family="rank_correlations",
                                        analysis_columns=["x", "y"], numerical_engine_version="v2")
    return result["results"]


def test_named_rust_rank_correlations_match_tied_r_reference_after_pairwise_deletion():
    x = [-5,-1,0,0,1,7,-2,0,3,4,7,8,None,3]
    y = [2,5,1,6,4,2,3,3,0,8,-1,1,7,None]
    sp, kt = named_rank_rows(x, y)
    for row in (sp, kt):
        assert row["nobs"] == 12
        assert row["computation"]["engine"] == "rust-stats-core"
    assert (sp["statistic"], sp["p_value"]) == pytest.approx((-.34929297629693162,.26576111416526604), rel=1e-10)
    assert (kt["statistic"], kt["p_value"]) == pytest.approx((-.20800665631950505,.36411231648851938), rel=1e-10)


def test_named_rust_rank_constant_and_perfect_samples():
    for row in named_rank_rows([1,1,1,1], [4,3,2,1]):
        assert row["statistic"] is None
        assert row["p_value"] is None
        assert row["warnings"] == ["CORRELATION_CONSTANT_INPUT"]
    sp, kt = named_rank_rows([1,2,3,4], [4,3,2,1])
    assert (sp["statistic"], sp["p_value"]) == (-1., 0.)
    assert (kt["statistic"], kt["p_value"]) == (-1., 2/24)


def test_named_ranks_match_nontrivial_exact_kendall_and_asymptotic_spearman_in_r():
    sp, kt = named_rank_rows([0,1,7,3,5,8,4,6], [3,5,1,7,4,8,0,6])
    assert (sp["statistic"], sp["p_value"]) == pytest.approx((.23809523809523814, .57015632081576828), rel=1e-10)
    assert (kt["statistic"], kt["p_value"]) == pytest.approx((.21428571428571427, .54841269841269846), rel=1e-10)


@pytest.mark.parametrize("n", [3, 8, 20, 33, 34, 100])
def test_rank_correlation_small_sample_policy_and_repeatability(n):
    from scipy import stats
    from workbench.stats_v2 import rank_correlations

    rng = np.random.default_rng(192 + n)
    for x, y in [(np.arange(n), rng.permutation(n)), (np.arange(n) // 2, rng.permutation(n) // 2),
                 (np.arange(n), np.arange(n))]:
        result = np.asarray(rank_correlations(x, y))
        expected = [stats.spearmanr(x, y), stats.kendalltau(x, y)]
        np.testing.assert_allclose(result, expected, atol=1e-12, rtol=1e-12)
        assert result.tobytes() == np.asarray(rank_correlations(x, y)).tobytes()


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


@pytest.mark.parametrize("named", [True, False])
def test_boolean_indicator_rank_correlations_match_r(named):
    indicator = [True, False, True, False, False, True]
    scores = [1, 3, 2, 5, 4, 6]
    if named:
        frame = pd.DataFrame({"flag": pd.array([*indicator, pd.NA], dtype="boolean"),
                              "score": [*scores, 7]})
        result = run_named_statistical_test(frame, family="rank_correlations",
                                            analysis_columns=list(frame), numerical_engine_version="v2")
    else:
        frame = pd.DataFrame({"flag": indicator, "score": scores})
        result = run_statistical_tests(frame, analysis_columns=list(frame),
                                       rank_correlation_engine_version="v2")["rank_correlations"]
    expected = [(-0.29277002188455997, 0.57339225382535519),
                (-0.25819888974716115, 0.51269076026192328)]
    for row, reference in zip(result["results"], expected, strict=True):
        assert row["nobs"] == 6
        assert row["computation"]["engine"] == "rust-stats-core"
        assert (row["statistic"], row["p_value"]) == pytest.approx(reference, rel=1e-10, abs=0)


def test_boolean_response_mann_whitney_matches_r():
    frame = pd.DataFrame({"flag": [True, False, True, False, False, True],
                          "group": ["a"] * 3 + ["b"] * 3})
    result = run_named_statistical_test(frame, family="nonparametric",
                                        analysis_columns=list(frame), numerical_engine_version="v2")
    row, = result["results"]
    assert row["nobs"] == 6
    assert row["test_type"] == "mann_whitney_u"
    assert (row["statistic"], row["p_value"]) == pytest.approx((6., 0.6192567541768621), rel=1e-10, abs=0)


def test_exact_two_sided_p_across_entire_unequal_sample_null_distribution():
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


def test_manual_rank_request_persists_version_and_reexecutes_from_saved_options(tmp_path):
    frame = pd.DataFrame({"x": [0,1,7,3,5,8,4,6], "y": [3,5,1,7,4,8,0,6]})
    root, run, _ = _source_project(tmp_path, frame)
    client = TestClient(app, base_url="http://127.0.0.1")
    operation = "test.rank_correlations"

    def confirmed(request_id, spec):
        params = {"project_root": str(root)}
        body = {
            "mode": "preview", "request_id": request_id,
            "target": {"kind": "dataset_node", "run_id": run, "node_id": "stage:source", "artifact_id": "source_data"},
            "steps": [{"step_id": "rank", "operation_id": operation,
                       "spec": spec}],
        }
        preview = client.post("/operations/run", params=params, json=body)
        assert preview.status_code == 200, preview.text
        confirmation = {"mode": "confirm", **{key: preview.json()[key] for key in ("request_id", "preview_id", "fingerprint")}}
        response = client.post("/operations/run", params=params, json=confirmation)
        assert response.status_code == 200, response.text
        assert response.json()["status"] == "completed", response.json()
        step, = response.json()["steps"]
        ref, = step["artifact_refs"]
        downloaded = client.get(f"/runs/{run}/artifacts/{ref['artifact_id']}", params=params)
        assert downloaded.status_code == 200, downloaded.text
        return downloaded.json(), response.json()["operation_record_id"]

    base_spec = {"input_mode": "frame", "column_bindings": {"columns": ["x", "y"]}, "options": {}}
    v2, original_record = confirmed("rank-v2", {**base_spec, "options": {"numerical_engine_version": "v2"}})
    assert v2["request"]["options"]["numerical_engine_version"] == "v2"
    result = v2["result"]["result"]
    assert result["correction_scope"] == "automatic_core"
    sp, kt = result["results"]
    for row in (sp, kt):
        assert row["computation"]["engine"] == "rust-stats-core"
        assert row["numerical_engine_version"] == "v2"
    assert (sp["statistic"], sp["p_value"]) == pytest.approx((.23809523809523814, .57015632081576828), rel=1e-10, abs=0)
    assert (kt["statistic"], kt["p_value"]) == pytest.approx((.21428571428571427, .54841269841269846), rel=1e-10, abs=0)
    saved_spec = {key: v2["request"][key] for key in ("input_mode", "column_bindings", "options")}
    replay, replay_record = confirmed("rank-replay", saved_spec)
    assert replay_record != original_record
    assert replay["request_fingerprint"] == v2["request_fingerprint"]
    assert replay["result_sha256"] == v2["result_sha256"]
    legacy, _ = confirmed("rank-legacy", base_spec)
    assert legacy["request_fingerprint"] != v2["request_fingerprint"]
    assert all(row["computation"]["engine"] != "rust-stats-core" for row in legacy["result"]["result"]["results"])


def test_explicit_rank_version_survives_the_parallel_automatic_scan(monkeypatch):
    from workbench import statistical_tests

    frame = pd.DataFrame({"x": [0,1,7,3,5,8,4,6], "y": [3,5,1,7,4,8,0,6],
                          "group": ["a"] * 4 + ["b"] * 4})
    monkeypatch.setattr(statistical_tests, "_STATISTICS_PARALLEL_MIN_ROWS", 1)
    options = {"analysis_columns": list(frame)}
    original = statistical_tests.run_statistical_tests(frame, **options)
    selected = statistical_tests.run_statistical_tests(frame, **options, rank_correlation_engine_version="v2")
    rows = selected["rank_correlations"]["results"]
    assert len(rows) == 2
    assert all(row["computation"]["engine"] == "rust-stats-core" for row in rows)
    assert selected["t_tests"]["results"] == original["t_tests"]["results"]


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


@pytest.mark.parametrize("size", [1, 3, 11, 50, 190, 1024])
def test_native_multiplicity_preserves_each_historical_rounding_path(size):
    from statsmodels.stats.multitest import multipletests
    from workbench.stats_v2 import adjust_probabilities

    p = np.random.default_rng(size).random(size) ** 4
    p[::4] = 0.125
    if size > 5:
        p[1:4] = (0., np.nextafter(0., 1.), 1.)
    p = p[::-1]
    original = p.copy()
    order = np.argsort(p)
    expected = np.empty_like(p)
    expected[order] = np.minimum.accumulate((p[order] * size / np.arange(1, size + 1))[::-1])[::-1]
    holm, bh = adjust_probabilities(p, "holm_bh")
    np.testing.assert_array_equal(holm, multipletests(p, method="holm")[1])
    np.testing.assert_array_equal(holm, adjust_probabilities(p))
    np.testing.assert_array_equal(bh, expected)
    np.testing.assert_array_equal(adjust_probabilities(p, "fdr_bh"), multipletests(p, method="fdr_bh")[1])
    np.testing.assert_array_equal(p, original)


def test_adjust_probabilities_refuses_invalid_evidence():
    from workbench.stats_v2 import adjust_probabilities

    for sample in ([-0.01], [1.01], [float("inf")], [float("nan")], [[0.5]]):
        with pytest.raises(ValueError):
            adjust_probabilities(sample)
    with pytest.raises(ValueError):
        adjust_probabilities([0.1], "other")
    assert adjust_probabilities([]).size == 0


def test_adjustment_counts_only_eligible_members_and_keeps_test_families_separate():
    from workbench.combinators.by_group import adjust_across_groups

    rows = [dict(test_id="a", p_value=p) for p in (0.01, None, float("nan"), float("inf"), 0.04)]
    rows.append(dict(test_id="b", p_value=0.03))
    adjust_across_groups(rows)
    assert [r["groups_in_adjustment"] for r in rows] == [2, 2, 2, 2, 2, 1]
    for k in ("p_value_holm_across_groups", "p_value_bh_across_groups"):
        assert [r[k] for r in rows] == [0.02, None, None, None, 0.04, 0.03]


@pytest.mark.parametrize("zeros", [[0., -0.], [-0., 0.], [-0.], [0., -0., 0., -0.]])
def test_signed_zero_ties_keep_group_order_and_scan_bits(zeros):
    from statsmodels.stats.multitest import multipletests
    from workbench.stats_v2 import adjust_probabilities

    p = np.array([0.51, *zeros, 0.14] * 21)
    holm, bh = adjust_probabilities(p, "holm_bh")
    assert not np.signbit(holm).any()
    assert np.all(np.signbit(bh[p == 0]) == np.signbit(zeros[-1]))
    expected = multipletests(p, method="fdr_bh")[1]
    assert adjust_probabilities(p, "fdr_bh").tobytes() == expected.tobytes()

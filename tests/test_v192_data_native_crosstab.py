"""Counts, frequencies and proportions agree across grouped and survey tables."""

import json

import numpy as np
import pandas as pd
import pytest

from workbench import statistical_test_pairs as pairs
from workbench.data_v2 import bitmaps, numeric_crosstab, weighted_frequencies
from workbench.statistical_exploration import ExplorationSpec, execute_exploration
from workbench.statistical_test_proportions import check_groups, two_proportions
from workbench.statistical_test_values import StatisticalTestContractError
from workbench.statistical_tests import run_named_statistical_test
from workbench.survey import SurveyDesign, SurveyEngineError


def test_crosstab_keeps_first_complete_label_exact_numeric_keys_and_sorted_cells():
    if bitmaps.library() is None:
        pytest.skip("optional native/data_core build absent")
    for levels in (2, 3, 20):
        n = 61
        f = pd.DataFrame({"x": np.arange(n, dtype=np.uint64) % levels + 2**63,
                          "y": np.arange(n, dtype=float) % 5}, index=np.arange(n)[::-1])
        f.loc[::13, "y"] = np.nan
        f.iloc[1, 1] = -0.
        f.iloc[2, 1] = np.inf
        actual = numeric_crosstab(f.x, f.y, max_levels=20)
        pair = f.dropna()
        expected = pd.crosstab(pair.x, pair.y)
        pd.testing.assert_frame_equal(actual, expected, check_exact=True)
        assert actual.columns.to_numpy().tobytes() == expected.columns.to_numpy().tobytes()
        assert actual.to_numpy().tobytes() == expected.to_numpy().tobytes()
        assert numeric_crosstab(f.x, f.y, max_levels=1) is None


def test_named_contingency_results_are_identical_without_pandas_pair_materialization(monkeypatch):
    if bitmaps.library() is None:
        pytest.skip("optional native/data_core build absent")
    frame = pd.DataFrame({"a": [-0., 0., np.nan, 1., 0., 1., 0., 1.],
                          "b": [2., 1., 2., 2., 1., np.nan, 2., 1.]})

    def results():
        return json.dumps([run_named_statistical_test(frame, family=family, analysis_columns=["a", "b"])
                           for family in ("chi_square", "fisher_exact")])

    with monkeypatch.context() as native:
        native.setattr(pairs, "_pairwise", lambda *_args: pytest.fail("count numeric pairs directly"))
        actual = results()
    monkeypatch.setattr(bitmaps, "library", lambda: None)
    assert actual == results()


def test_crosstab_falls_back_for_duplicate_indexes_and_skips_incomplete_pairs():
    f = pd.DataFrame({"a": [0., 0., 1., 1.], "b": [0., 1., 1., 0.]}, index=[1, 1, 2, 3])
    with pytest.raises(ValueError, match="duplicate labels"):
        pairs._prepare_contingency_table(f, "a", "b")
    f = f.reset_index(drop=True)
    f.loc[1:, "a"] = np.nan
    assert pairs._prepare_contingency_table(f, "a", "b") is None


def test_selected_counts_skip_excluded_levels_and_keep_the_complete_sample(monkeypatch):
    from workbench.research_intents import two_period_steps
    from workbench.contracts.common.errors import OperationValidationError

    if bitmaps.library() is None:
        pytest.skip("optional native/data_core build absent")
    f = pd.DataFrame({"unit": [3, 1, 1, 2, 2, 2], "time": [4., 0., 1., 0., 1., np.nan],
                      "y": [np.nan, 1., 5., 2., 3., 9.]})
    design = dict(group="unit", period="time", outcome="y", control=None, pre=None, treated=1, post=1)
    with monkeypatch.context() as patch:
        patch.setattr(bitmaps, "library", lambda: None)
        expected = two_period_steps(dict(design), f, minimum_fit_n=10)
    with pytest.raises(ValueError, match="one entry per row"):
        numeric_crosstab(f.unit, f.time, max_levels=2, selection=np.ones(3, dtype=bool))
    monkeypatch.setattr(pd.Series, "groupby", lambda *_a, **_kw: pytest.fail("Use native selected counts"))
    assert two_period_steps(dict(design), f, minimum_fit_n=10) == expected
    with pytest.raises(OperationValidationError, match="four group-by-period"):
        two_period_steps(dict(design), f.assign(y=f.y.mask(f.index == 4)), minimum_fit_n=10)


def test_weighted_top_counts_match_pandas_and_preserve_ties_across_cutoff(monkeypatch):
    if bitmaps.library() is None:
        pytest.skip("optional native/data_core build absent")
    frame = pd.DataFrame({
        "f": [-0., 4., 0., np.nan, -2., -2., *range(104)],
        "u": np.arange(110, dtype=np.uint64) + 2**63,
        "w": [0, 2, 1, 4, 0, 0, *([1] * 104)],
    }, index=[3, 5] * 55)
    spec = ExplorationSpec(operation="tabulate", selected_columns=("f", "u"), options={"frequency_weight": "w"})
    actual = execute_exploration(frame, spec)
    assert actual["variables"]["f"] == {"valid": 107, "missing": 4, "obs": 111, "distinct": 104, "truncated": True}
    assert [row["value"] for row in actual["rows"][:3]] == [4., 0., 1.]
    monkeypatch.setattr(bitmaps, "library", lambda: None)
    assert json.dumps(actual) == json.dumps(execute_exploration(frame, spec))


def test_weighted_counts_handle_empty_categories_zero_limit_and_exact_integer_limit():
    values = pd.Series([2., 2., np.nan, 1.], name="group")
    weights = pd.Series([2**53 - 1, 1, 0, 0], name="w")
    shown, distinct, valid = weighted_frequencies(values, weights, 1)
    assert shown.to_dict() == {2.: 2**53} and distinct == 1 and valid == 2**53
    assert weighted_frequencies(values, weights, 0)[0].empty
    for subset in (slice(2, 4), slice(0, 0)):
        shown, distinct, valid = weighted_frequencies(values.iloc[subset], weights.iloc[subset], 100)
        assert shown.empty and distinct == valid == 0


def test_zero_only_keys_never_enter_ranking_and_first_zero_determines_tie_order():
    values = pd.Series([3, 1, 1, 3, 2, 4, 3])
    weights = pd.Series([0, 1, 2, 3, 0, 0, 0])
    shown, distinct, valid = weighted_frequencies(values, weights, 2)
    assert list(shown.items()) == [(3, 3), (1, 3)]
    assert (distinct, valid) == (2, 6)


def test_proportion_counts_use_complete_numeric_cells_and_preserve_event_and_group_order(monkeypatch):
    if bitmaps.library() is None:
        pytest.skip("optional native/data_core build absent")
    frame = pd.DataFrame({"arm": [-0., 0., 1., np.nan, 1., 1., 0., 1.],
                          "event": [0., 1., 1., 2., 0., 1., 1., np.nan]})

    def run(options):
        check_groups(frame, options)
        return json.dumps(two_proportions(frame, options))

    for extra in ({}, {"event_value": 0, "group_order": [1., -0.]}):
        options = {"group_column": "arm", "outcome_column": "event", **extra}
        with monkeypatch.context() as fast:
            fast.setattr(pd.DataFrame, "dropna", lambda *_a, **_k: pytest.fail("use complete cell counts"))
            actual = run(options)
        with monkeypatch.context() as reference:
            reference.setattr(bitmaps, "library", lambda: None)
            assert actual == run(options)
        assert json.loads(actual)["rows_dropped_missing"] == 2


def test_proportions_preserve_event_refusals_and_text_signed_zero_matching():
    frame = pd.DataFrame({"arm": [1, 1, 2, 2], "y": [-0., 0., 1., 1.]})
    options = {"group_column": "arm", "outcome_column": "y"}
    result = two_proportions(frame, {**options, "event_value": "-0.0"})
    assert result["effect"]["counts"]["1"]["events"] == 1
    with pytest.raises(StatisticalTestContractError, match="must be binary"):
        check_groups(frame, {**options, "event_value": 2})
    frame["y"] = [2., 2., 3., 3.]
    with pytest.raises(StatisticalTestContractError, match="set event_value"):
        check_groups(frame, options)


@pytest.mark.parametrize("strata", [None, "s"])
def test_unclustered_design_counts_observations_without_strings_or_boxed_fpc_values(strata, monkeypatch):
    frame = pd.DataFrame({"w": 1., "s": ["b", "a", "a", "b", "a"],
                          "n": np.full(5, 2**60 + 1, dtype=np.uint64)}, index=[3, 5, 3, 5, 1])
    reference = SurveyDesign(frame, "w", strata=strata)
    expected = reference._psu_key.groupby(reference._stratum_key).nunique()
    monkeypatch.setattr(SurveyDesign, "_psu_key", property(lambda _: pytest.fail("count rows directly")))
    original = pd.Series.tolist

    def check_numeric_inputs(series):
        assert series.name != "n", "borrow the numeric FPC column"
        return original(series)

    monkeypatch.setattr(pd.Series, "tolist", check_numeric_inputs)
    design = SurveyDesign(frame, "w", strata=strata, fpc="n")
    assert design.n_psu == 5 and design.degf == 5 - len(expected)
    pd.testing.assert_series_equal(design.psu_counts(), expected)
    assert design._fpc_fractions() == {key: count / float(2**60 + 1) for key, count in expected.items()}
    frame.iloc[0, 2] = 3
    with pytest.raises(SurveyEngineError, match="constant within each stratum"):
        design._fpc_fractions()

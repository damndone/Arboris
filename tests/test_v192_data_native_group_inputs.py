import json

import numpy as np
import pandas as pd
import pytest

from workbench.data_v2 import bitmaps


def test_n54_group_tests_reuse_stable_indices_with_identical_result_bytes(monkeypatch):
    from workbench import statistical_test_evidence as evidence
    from workbench import statistical_test_pairs as pairs

    if bitmaps.library() is None:
        pytest.skip("optional native/data_core build absent")
    frame = pd.DataFrame({
        "group": [*range(12), np.nan] * 4,
        "score": np.sin(np.arange(52)) + np.arange(52) % 13,
    }, index=[9, 9, 3, 7] * 13)
    frame.iloc[3, 1] = np.nan

    def results():
        prepared = pairs._PreparedGroups(frame, "score", "group")
        fitted = [method(frame, "score", "group", prepared=prepared)
                  for method in (pairs._anova, pairs._kruskal_wallis)]
        labels, samples = evidence._finite_groups(frame, "score", "group", prepared=prepared)
        return json.dumps(fitted, sort_keys=True), labels, [sample.tobytes() for sample in samples]

    with monkeypatch.context() as patch:
        patch.setattr(bitmaps, "library", lambda: None)
        expected = results()
    selectors = pairs.group_positions
    calls = []

    def capture(*args):
        found = selectors(*args)
        assert found is not None
        calls.append(len(found))
        return found

    monkeypatch.setattr(pairs, "group_positions", capture)
    assert results() == expected
    assert calls == [12], "Use one stable row selector for all tests on this group and outcome"


def test_n54_numeric_conversion_keeps_singletons_and_duplicate_row_labels():
    from workbench.statistical_test_pairs import _PreparedGroups

    groups = [2**60 + i for i in range(11)]
    frame = pd.DataFrame({"group": groups * 2, "value": ["bad", *map(str, range(1, 22))]}, index=[1] * 22)
    prepared = _PreparedGroups(frame, "value", "group")
    assert prepared.labels == groups
    assert prepared.numeric(0).isna().sum() == 1 and prepared.sample(0).iat[0] == 11
    pd.testing.assert_series_equal(prepared.sample(1), pd.Series([1, 12], index=[1, 1], name="value"))


def test_n55_excess_categories_refused_before_sorting_boxing_or_copying_frame(monkeypatch):
    from workbench.model_terms import ModelTermError, expand_branch_terms

    class NativeLevels(np.ndarray):
        def tolist(self):
            pytest.fail("Apply the indicator limit before converting distinct levels to Python")

    frame = pd.DataFrame({"id": [*range(51), np.nan, 3.], "x": 1, "y": 2})
    branch = {"branch_id": "m", "outcome": "y", "predictors": ["x"], "categorical": ["id"]}
    unique = pd.Series.unique
    monkeypatch.setattr(pd.Series, "unique", lambda series: unique(series).view(NativeLevels))
    monkeypatch.setattr(pd.DataFrame, "copy", lambda *_a, **_k: pytest.fail("Check the first category before copying"))
    with pytest.raises(ModelTermError, match="51 levels, above the limit of 50"):
        expand_branch_terms(frame, branch)


def test_n55_supported_levels_keep_typed_reference_and_independent_output():
    from workbench.model_terms import expand_branch_terms

    frame = pd.DataFrame({
        "wave": [2., 1., np.nan, 2.], "region": pd.Categorical(["b", "a", "a", "a"]), "x": 1, "y": 2,
    })
    branch = {"branch_id": "m", "outcome": "y", "predictors": ["x"], "categorical": ["wave", "region"]}
    expanded, columns, references = expand_branch_terms(frame, branch)
    assert columns == ["x", "wave_2", "region_b"] and references == {"wave": 1., "region": "a"}
    np.testing.assert_array_equal(expanded.wave_2, [1, 0, 0, 1])
    expanded.iloc[0, 0] = 4.
    assert frame.wave.iat[0] == 2. and "wave_2" not in frame

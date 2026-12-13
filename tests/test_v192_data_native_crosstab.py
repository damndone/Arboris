import json

import numpy as np
import pandas as pd
import pytest

from workbench import statistical_test_pairs as pairs
from workbench.data_v2 import bitmaps, numeric_crosstab
from workbench.statistical_tests import run_named_statistical_test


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
    from workbench.agent.playbook_chains import two_period_steps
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

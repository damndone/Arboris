import json

import numpy as np
import pandas as pd
import pytest

from workbench.data_v2 import bitmaps, weighted_frequencies
from workbench.statistical_exploration import ExplorationSpec, execute_exploration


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

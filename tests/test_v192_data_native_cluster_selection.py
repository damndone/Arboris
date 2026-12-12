import numpy as np
import pandas as pd
import pytest

from workbench.data_v2 import bitmaps, stable_groups
from workbench.survey import SurveyDesign


def test_group_positions_are_stable_beyond_byte_sized_codes_and_keep_missing_equality():
    keys = np.arange(600) % 290
    groups = list(stable_groups(keys))
    assert len(groups) == 290
    for key, rows in groups:
        np.testing.assert_array_equal(rows, np.flatnonzero(keys == key))
    with_missing = list(stable_groups(np.array(["q", np.nan, "q", "p"], dtype=object)))
    assert tuple(with_missing[0][1]) == (0, 2)
    assert np.isnan(with_missing[1][0]) and not len(with_missing[1][1])


@pytest.mark.parametrize("cluster", [None, "psu"])
def test_survey_variance_keeps_previous_row_order_and_sum_bits(cluster, monkeypatch):
    frame = pd.DataFrame({"s": ["x", "z", "x", "x", "z", "z"] * 5,
                          "psu": [3, 3, 1, 2, 1, 2] * 5, "w": 1.})
    design = SurveyDesign(frame, weight="w", strata="s", psu=cluster)
    contrib = np.random.default_rng(333).normal(size=(len(frame), 3))
    contrib[::5] *= 1e16
    mask = np.arange(len(frame)) % 4 != 0
    contrib[~mask] = 0.
    strata, psu = design._stratum_key.to_numpy(), design._psu_key.to_numpy()
    expected = np.zeros((3, 3))
    for key in pd.unique(strata):
        rows = strata == key
        values = np.array([contrib[rows & (psu == unit)].sum(axis=0) for unit in pd.unique(psu[rows])])
        centered = values - values.mean(axis=0)
        expected += (len(values) / (len(values) - 1)) * (centered.T @ centered)
    assert design._design_variance(contrib[mask], mask).tobytes() == expected.tobytes()
    monkeypatch.setattr(bitmaps, "library", lambda: None)
    assert design._design_variance(contrib[mask], mask).tobytes() == expected.tobytes()
    with pytest.raises(IndexError, match="one row per observation"):
        design._design_variance(contrib[:-1])

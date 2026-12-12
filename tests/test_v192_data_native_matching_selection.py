import numpy as np
import pandas as pd

from workbench.data_v2 import bitmaps
from workbench.engine.packs.matching.runtime import _nearest_controls, assess_balance


def test_n107_keep_all_distance_boundary_ties_until_logit_and_position_comparison(monkeypatch):
    matrix = np.array([[0., 0.], [3., 4.], [-3., 4.], [4., 3.], [-4., -3.], [0., 1.]])
    logits = np.array([0., 2., 1., -0.5, 0.5, 9.])
    available = np.arange(1, 6)
    args = matrix, np.ones(2), logits, 0, available, 3
    for reference in (False, True):
        if reference:
            monkeypatch.setattr(bitmaps, "library", lambda: None)
        np.testing.assert_array_equal(available[_nearest_controls(*args, 5.)], [5, 3, 4])
        np.testing.assert_array_equal(available[_nearest_controls(*args, np.nextafter(5., 0.))], [5])


def test_n107_repeated_controls_keep_multiplicity_and_positional_alignment():
    frame = pd.DataFrame({"id": list("abcd"), "t": [1, 0, 1, 0], "x": [1., 3., 5., 1.]},
                         index=[20, 20, 31, 11])
    pairs = [{"treated_position": treated, "control_position": 1} for treated in (0, 2)]
    result = assess_balance(frame, treatment_column="t", covariate_columns=["x"], id_column="id",
                            matched_pairs=pairs)["result"]
    assert result["covariates"]["x"]["after_smd"] == 0.
    assert result["covariates"]["x"]["after_variance_ratio"] is None
    assert result["matched_pair_count"] == 2

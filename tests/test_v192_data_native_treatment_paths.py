import numpy as np
import pandas as pd
import pytest

from workbench.data_v2 import bitmaps
from workbench.engine.dcdh_spec import normalize_treatment_path
from workbench.engine.did_spec import DIDSpecError, normalize_did_input


@pytest.mark.parametrize("reference", [False, True])
def test_n102_unsorted_path_order_and_absorbing_validation(reference, monkeypatch):
    if reference:
        monkeypatch.setattr(bitmaps, "library", lambda: None)
    frame = pd.DataFrame({"id": ["b", "x", "a"] * 3, "d": [0, 0, 1, 1, 0, 0, 1, 0, 0],
                          "y": np.arange(9), "t": np.repeat([2**53 + 1, 2**53, 2**53 + 4], 3)})
    norm = normalize_treatment_path(frame, entity="id", time="t", y="y", treatment="d")
    assert norm.excluded_units == ["b"]
    assert norm.summary["n_eligible_switchers"] == 1
    assert list(norm.frame["_dcdh_first_switch_direction"]) == ["down", "none", "up"] * 3
    with pytest.raises(DIDSpecError, match="DID_NON_ABSORBING: treatment for unit 'a'"):
        normalize_did_input(frame, mode="status", entity="id", time="t", y="y", status="d")


def test_n103_switch_back_excludes_prior_switchers_at_later_control_cutoffs():
    from workbench.engine.dcdh_estimator import dcdh_influence, estimate_dcdh_dynamic

    frame = pd.DataFrame({
        "id": np.repeat(["a", "b", "c"], 5),
        "t": np.tile(np.arange(1, 6), 3),
        "d": [0, 0, 1, 0, 0, 0, 0, 0, 1, 1, 0, 0, 0, 0, 0],
        "y": [0., 1., 5., 7., 8., 0., 1., 2., 5., 7., 0., 1., np.nan, 2., 3.],
    }).sample(frac=1, random_state=4)
    path = normalize_treatment_path(frame, entity="id", time="t", y="y", treatment="d")
    result = estimate_dcdh_dynamic(path)
    assert result["effect_estimate"] == [3., 5., 5.]
    risk = {r["ell"]: (r["n_switchers"], r["n_controls"]) for r in result["risk_set_by_ell"]}
    assert risk == {-2: (1, 2), 0: (1, 1), 1: (1, 1), 2: (1, 1)}
    assert all(isinstance(col, np.ndarray) for col in result["_internals"]["if_columns"])
    scores, _, total = dcdh_influence(result)
    assert total == 3 and scores.shape == (3, 4) and scores.flags.f_contiguous

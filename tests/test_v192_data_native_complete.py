import numpy as np
import pandas as pd
import pytest

from workbench.data_v2 import bitmaps, complete_case_count
from workbench.design_precheck import collect_design_findings


@pytest.mark.parametrize("native", [True, False])
def test_complete_cases_match_joint_mask_and_keep_design_evidence(native, monkeypatch):
    if not native:
        monkeypatch.setattr(bitmaps, "library", lambda: None)
    elif bitmaps.library() is None:
        pytest.skip("optional native/data_core build absent")
    frame = pd.DataFrame({"x": [0., np.inf, np.nan, 1., np.nan],
                          "y": [0., 2., 1., np.nan, np.nan],
                          "id": range(5),
                          "extra": pd.array([1, None, 1, 1, 2], dtype="Int64")}, index=[3, 3, 3, 2, 2])
    for names in (["x", "y"], ["x", "id"], ["id"], ["x", "y", "extra"]):
        count = complete_case_count([frame[column] for column in names])
        assert count == int(frame[names].notna().all(axis=1).sum())
    findings = collect_design_findings(frame, modelled_columns=["x", "y", "id"], survey_design={"n_obs": 2},
                                       rows_before_cleaning=5)
    assert findings[0]["evidence"] == {"rows_before": 5, "rows_analysed": 2, "rows_dropped": 3, "share_dropped": 0.6}


def test_complete_cases_accept_empty_rows_and_reject_misaligned_columns():
    column = pd.Series([], dtype=float)
    assert complete_case_count([column, column]) == 0
    with pytest.raises(ValueError, match="aligned"):
        complete_case_count([pd.Series([1, 2]), pd.Series([2, 1], index=[1, 0])])

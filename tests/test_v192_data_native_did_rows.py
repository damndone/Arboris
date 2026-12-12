import numpy as np
import pandas as pd
import pytest

from workbench.engine.cs_attgt import CSSpecError, entity_clusters, entity_cohorts


def test_n121_cluster_labels_use_the_first_physical_row_even_with_duplicate_indices():
    frame = pd.DataFrame({"id": [5, 3, 5, 3], "label": ["a", 1, "b", 2],
                          "_did_cohort": [np.nan, 7., np.nan, 7.]}, index=[5, 5, 2, 2])
    cohorts, first = entity_cohorts(frame, "id")
    pd.testing.assert_series_equal(cohorts, frame.groupby("id")["_did_cohort"].first())
    for positions in (None, first):
        labels = entity_clusters(frame, "id", "label", np.array([3, 5]), CSSpecError, "CS", positions)
        assert tuple(labels) == ("1", "a")
    frame.iloc[0, 1] = None
    with pytest.raises(CSSpecError, match="CS_CLUSTER_COL_NAN"):
        entity_clusters(frame, "id", "label", np.array([3, 5]), CSSpecError, "CS", first)
    frame.iloc[1, 2] = np.nan
    changed, _ = entity_cohorts(frame, "id")
    pd.testing.assert_series_equal(changed, frame.groupby("id")["_did_cohort"].first())


def test_n122_period_buckets_keep_shuffled_source_order_under_complete_case_selection():
    from workbench.engine.cs_attgt import att_gt_cell, period_positions

    rng = np.random.default_rng(42)
    units = np.repeat(np.arange(40), 4)
    frame = pd.DataFrame({"id": units, "period": np.tile(np.arange(1, 5), 40),
                          "_did_cohort": np.where(units < 20, 3., np.nan),
                          "y": rng.normal(size=160), "x": rng.normal(size=160)})
    frame.loc[1, "x"] = np.nan
    frame.loc[7, "y"] = np.nan
    frame = frame.sample(frac=1, random_state=5)
    frame.index = np.arange(len(frame)) % 5
    options = dict(frame=frame, entity="id", time="period", y="y", g=3., t=4., base_t=2.,
                   control_group="never", anticipation=0, covariates=["x"], est_method="dr")
    expected = att_gt_cell(**options)
    buckets = period_positions(frame.period, [1, 2, 3, 4])
    actual = att_gt_cell(**options, _periods=buckets)
    assert actual["att"] == expected["att"]
    for key in ("_units", "_D", "_X", "_dY", "_ps", "_trim", "_mhat"):
        assert actual[key].tobytes() == expected[key].tobytes()
    assert period_positions(pd.Series([2**60, 2**60 + 1]), [2**60, 2**60 + 1]) is None

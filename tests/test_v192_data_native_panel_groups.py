import numpy as np
import pandas as pd
import pytest

from workbench.data_v2 import bitmaps, finite_labels
from workbench.engine.cs_attgt import cohort_rows


@pytest.mark.parametrize("reference", [False, True])
def test_n99_first_sign_and_never_treated_rows_survive_alignment(reference, monkeypatch):
    if reference:
        monkeypatch.setattr(bitmaps, "library", lambda: None)
    labels = pd.Series([np.inf, -0.0, 2.0, np.nan, 0.0, -np.inf, -1.0, 2.0], index=list("gcadbefh"))
    units = np.sort(labels.index.to_numpy())
    expected = np.array([2.0, 0.0, -0.0, 0.0, 0.0, -1.0, 0.0, 2.0])
    for as_float in (False, True):
        rows, counts = cohort_rows(labels, units, float_keys=as_float)
        assert rows.tobytes() == expected.tobytes()
        assert list(counts.items()) == [(-1.0, 1), (0.0, 2), (2.0, 2)]
        assert np.signbit(list(counts)[1])
        assert type(next(iter(counts))) is (float if as_float else np.float64)
    assert np.isinf(labels.iloc[0])
    assert finite_labels(np.empty(0), replacement=0.0)[1] == {}
    with pytest.raises(KeyError):
        cohort_rows(labels, np.array(["z"]))


def test_n100_partition_keeps_cluster_and_within_cluster_sum_order():
    from workbench.engine.cs_aggregate import _cluster_rows, _se

    values = np.tile([1e16, 1.0, -1e16, -0.1, 0.1, 0.3], 43)
    for labels in (np.arange(values.size), np.arange(values.size) % 13,
                   np.tile(["z", "a", "z", "x", "a", "z"], 43),
                   np.tile([-0.0, np.nan, 0.0, 1.0, np.nan, 2.0], 43)):
        levels = np.unique(labels)
        partition = _cluster_rows(labels)
        for scores in (values, values[::-1]):
            sums = scores if len(levels) == len(labels) else np.array([scores[labels == c].sum() for c in levels])
            expected = np.sqrt(np.sum(sums ** 2)) / len(labels)
            assert _se(scores, labels, len(labels), partition=partition) == expected


def test_n101_sa_scatter_matches_treated_rows_and_sorted_cell_columns():
    from workbench.engine.sa_attgt import sa_influence

    ids = np.arange(4) + 2**53
    result = {"g": [2, 3, 4], "e": [0, 1, 2], "_internals": {
        "all_entity_ids": ids, "treated_entity_ids": ids[[0, 2, 3]], "ent_codes": np.array([2, 1, 0]),
        "kept_keys": [(3, 1), (4, 2), (2, 0)], "N_all": 4, "Dk": np.eye(3),
        "beta_kept": np.zeros(3), "y_abs": np.array([1., -2., 3.])}}
    scores = sa_influence(result)
    assert scores.flags.f_contiguous
    np.testing.assert_array_equal(scores, [[12., 0., 0.], [0., 0., 0.], [0., 0., -8.], [0., 4., 0.]])


def test_n101_cs_cell_uses_entity_first_cohort_on_unsorted_rows():
    from workbench.engine.cs_attgt import att_gt_cell

    frame = pd.DataFrame({"id": ["c", "b", "a", "d"] * 2, "t": [2] * 4 + [1] * 4,
                          "y": [7., 4., 8., 5., 1., 1., 3., 4.],
                          "_did_cohort": [2., np.nan, np.nan, np.inf, 2., np.nan, 2., np.inf]})
    cell = att_gt_cell(frame=frame, entity="id", time="t", y="y", g=2, t=2, base_t=1,
                       control_group="never", anticipation=0, covariates=[], est_method="reg")
    np.testing.assert_array_equal(cell["_D"], [1., 0., 1., 0.])
    np.testing.assert_array_equal(cell["_dY"], [5., 3., 6., 1.])

import numpy as np
import pandas as pd
import pytest

from workbench.survey import SurveyDesign, SurveyEngineError
from workbench.survey.replicates import build_replicates, replicate_columns


@pytest.mark.parametrize("cluster", [None, "unit"])
def test_streamed_and_materialized_columns_keep_first_seen_strata_and_replicate_order(cluster):
    frame = pd.DataFrame({"w": [1., 3., 2., 4.], "s": ["b", "a", "b", "a"], "unit": [1, 1, 2, 2]})
    design = SurveyDesign(frame, weight="w", strata="s", psu=cluster)
    columns, scales = replicate_columns(design, "jackknife")
    assert iter(columns) is columns
    expected = np.array([[0., 3., 4., 4.], [2., 3., 0., 4.], [1., 0., 2., 8.], [1., 6., 2., 0.]])
    np.testing.assert_array_equal(np.stack(list(columns)), expected)
    matrix, recorded = build_replicates(design, "jackknife")
    assert recorded == scales == [0.5] * 4
    assert matrix.flags.c_contiguous and matrix.tobytes() == expected.T.tobytes()
    boot, scales = replicate_columns(design, "bootstrap")
    rng = np.random.default_rng(20260805)
    for sample in (next(boot), next(boot)):
        expected = np.zeros(4)
        for rows in ([0, 2], [1, 3]):
            counts = np.bincount(rng.choice(2, size=1, replace=True), minlength=2)
            expected[rows] = design.weights[rows] * (1. + np.sqrt(2.) * (counts * 2 - 1.))
        assert sample.tobytes() == expected.tobytes()


def test_late_lonely_stratum_is_refused_before_returning_any_columns():
    frame = pd.DataFrame({"w": [1., 1., 1.], "s": ["first", "first", "last"]})
    design = SurveyDesign(frame, weight="w", strata="s")
    with pytest.raises(SurveyEngineError, match="last"):
        replicate_columns(design, "jackknife")


@pytest.mark.parametrize("strata,cluster", [(1, False), (3, True), (4, False), (17, True)])
def test_streamed_brr_keeps_sylvester_row_order_and_custom_signs(strata, cluster, monkeypatch):
    from scipy.linalg import hadamard

    from workbench.data_v2 import bitmaps

    rows = np.tile(np.arange(strata)[::-1], 4 if cluster else 2)
    second = np.arange(len(rows)) // strata % 2 == 1
    weights = np.linspace(.125, 1.75, len(rows))
    weights[0] = -0.
    frame = pd.DataFrame({"s": [f"h{i:02}" for i in rows], "u": ~second, "w": weights})
    design = SurveyDesign(frame, weight="w", strata="s", psu="u" if cluster else None)
    expected = hadamard(1 << strata.bit_length())

    def check(matrix):
        columns, scales = replicate_columns(design, "brr")
        assert scales == [1. / len(matrix)] * len(matrix)
        for actual, signs in zip(columns, matrix, strict=True):
            keep = (signs[rows + 1] < 0) == second
            assert actual.tobytes() == np.where(keep, weights * 2., 0.).tobytes()

    check(expected)
    with monkeypatch.context() as fallback:
        fallback.setattr(bitmaps, "library", lambda: None)
        check(expected)
    design.hadamard_matrix = (expected[::-1] > 0).astype(int).tolist()
    check(expected[::-1])

import numpy as np

from workbench import native_kernels
from workbench.engine.packs.matching.runtime import _nearest_controls


def test_n117_prune_only_strict_norm_misses_and_retain_original_ties_and_calipers(monkeypatch):
    rng = np.random.default_rng(319)
    matrix = rng.normal(size=(47, 7))
    matrix[4:7] = matrix[1]
    scales = np.arange(1., 8.)
    logits = rng.normal(size=len(matrix))
    positions = rng.permutation(np.arange(1, len(matrix)))
    cutoff = np.linalg.norm((matrix[0] - matrix[1]) / scales)

    def runs():
        return [tuple(_nearest_controls(layout, scales, logits, 0, positions, ratio, limit))
                for layout in (matrix, np.asfortranarray(matrix))
                for ratio in (1, 4, 46, 50)
                for limit in (None, 0., cutoff, np.nextafter(cutoff, 0.))]

    selected = runs()
    for values, scale in (([1e308, -1e308], 1.), ([0., 1.], 0.)):
        assert native_kernels.standardized_norm_bounds(
            np.array(values)[:, None], np.array([scale]), 0, np.array([1])
        ) is None
    bounds = native_kernels.standardized_norm_bounds(
        np.array([[0.], [1.e-160], [3.]]), np.ones(1), 0, np.array([1, 2])
    )
    if bounds is not None:
        np.testing.assert_array_equal(bounds, [0., 3.])
    monkeypatch.setattr(native_kernels, "_library", lambda: None)
    assert selected == runs()


def test_n118_first_row_and_subject_variation_keep_nan_and_integer_identity():
    import pandas as pd

    from workbench.data_v2 import group_variation

    labels = pd.Series(["z", "a", "b", "z", "b", "a"], dtype="string")
    first = pd.Series([-0., np.nan, np.nan, 0., 1., np.nan])
    second = pd.Series([2**60, 1, 0, 2**60 + 1, 0, 1])
    profile = group_variation(labels, first, second, sort=True)
    if profile is not None:
        levels, positions, counts, changed = profile
        assert tuple(levels) == ("a", "b", "z")
        np.testing.assert_array_equal(positions, [1, 2, 0])
        np.testing.assert_array_equal(counts, [2, 2, 2])
        np.testing.assert_array_equal(changed, [[False, True, False], [False, False, True]])
    assert group_variation(labels.astype("category"), first, sort=False) is None

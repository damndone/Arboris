import numpy as np
import pytest

from workbench import native_kernels


def test_n111_delete_one_keeps_numpy_reduction_tree_and_tied_middle_ranks():
    rng = np.random.default_rng(480)
    for size in (3, 4, 9, 128, 129, 130, 260, 513):
        values = rng.normal(size=size)
        values[::3] = 0.25
        values[1::8] *= 1e22
        for name, reduce in (("mean", np.mean), ("median", np.median)):
            actual = native_kernels.jackknife_statistics(values, name)
            if actual is None:
                pytest.skip("native kernels unavailable")
            expected = np.array([reduce(np.delete(values, i)) for i in range(size)])
            assert actual.tobytes() == expected.tobytes()
    assert native_kernels.jackknife_statistics(np.array([0., -0., 2.]), "median") is None
    assert native_kernels.jackknife_statistics(np.array([-1e308, 1e308, 1e308]), "mean") is None


def test_n112_exact_differences_preserve_both_sides_and_enumeration_order():
    from itertools import combinations
    from math import comb

    values = np.array([1e18, -2., 3., -1e18, -2., 2., 4., 5., 0., 1., 3.])
    for left in (2, 3, 9):
        for name, reduce in (("difference_in_means", np.mean), ("difference_in_medians", np.median)):
            actual = native_kernels.exact_permutation_statistics(values, left, comb(len(values), left), name)
            if actual is None:
                pytest.skip("native kernels unavailable")
            expected = []
            for indices in combinations(range(len(values)), left):
                mask = np.zeros(len(values), dtype=bool)
                mask[list(indices)] = True
                expected.append(reduce(values[mask]) - reduce(values[~mask]))
            assert actual.tobytes() == np.array(expected).tobytes()
    overflow = np.array([1e308, -1e308, 1e308, -1e308])
    assert native_kernels.exact_permutation_statistics(overflow, 2, 6, "difference_in_means") is None

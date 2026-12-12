import numpy as np
import pytest

from workbench.data_v2 import bitmaps
from workbench.engine.packs.spatial_statistics.common import SpatialStatisticsPackError, prepare_weights


def test_n115_directed_edges_and_weak_components_precede_normalization(monkeypatch):
    matrix = np.zeros((6, 6))
    matrix[0, 1:3], matrix[3, 4] = [1., 2.], 3.
    source = matrix.copy()
    policy = {"normalization": "row_standardize", "symmetry_policy": "allow_asymmetric",
              "row_sum_policy": "allow_zero_islands", "zero_diagonal_policy": "require_zero",
              "islands_policy": "keep_zero", "negative_weight_policy": "reject"}
    for reference in (False, True):
        if reference:
            monkeypatch.setattr(bitmaps, "library", lambda: None)
        normalized, summary = prepare_weights(np.arange(6), matrix, policy)
        assert matrix.tobytes() == source.tobytes()
        assert normalized.tobytes() == (source / 3.).tobytes()
        assert summary == {"n_nodes": 6, "n_edges": 3, "n_components": 3, "n_islands": 4,
                           "normalization": "row_standardize"}
        strict = dict(policy, symmetry_policy="require_symmetric")
        prepare_weights(np.arange(2), [[0., 1e-12], [0., 0.]], strict)
        with pytest.raises(SpatialStatisticsPackError, match="SPATIAL_ASYMMETRIC_WEIGHTS"):
            prepare_weights(np.arange(2), [[0., np.nextafter(1e-12, np.inf)], [0., 0.]], strict)
        with pytest.raises(SpatialStatisticsPackError, match="SPATIAL_NONFINITE_WEIGHT"):
            prepare_weights(np.arange(2), [[1., -1.], [np.inf, 0.]], strict)


def test_n116_pair_numerators_keep_multiplication_and_flat_reduction_order():
    from workbench.native_kernels import weighted_pair_sum

    rng = np.random.default_rng(301)
    for n in (3, 11, 12, 137):
        values = rng.normal(size=n)
        values[::5] *= 1e30
        weights = rng.uniform(size=(n, n))
        np.fill_diagonal(weights, 0.)
        for squared in (False, True):
            actual = weighted_pair_sum(values, weights, squared_difference=squared)
            if actual is None:
                pytest.skip("native kernels unavailable")
            expected = (((values[:, None] - values[None, :]) ** 2 * weights) if squared
                        else (weights * values[:, None] * values[None, :])).sum()
            assert np.float64(actual).tobytes() == expected.tobytes()
    assert weighted_pair_sum(values, weights.T, squared_difference=True) is None
    assert weighted_pair_sum(np.array([1e308, -1e308]), np.ones((2, 2)), squared_difference=True) is None

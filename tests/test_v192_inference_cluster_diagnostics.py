"""Contrast-specific effective cluster counts, independently evaluated in design coordinates."""
import mpmath as mp
import numpy as np
import pytest

from workbench.inference import cluster_covariance_qr


@pytest.mark.parametrize("method", ["CR2", "CR3"])
def test_effective_cluster_counts_follow_the_contrast(method):
    # All four clusters have two rows. The intercept and slope have different information.
    x = np.array([[1, v] for v in (-4, 3, -1, 0, -2, 1, 0, 3)])
    ids = np.repeat([9, -5, 88, 21], 2)
    q, r = np.linalg.qr(x)
    contrasts = np.eye(2)
    residual = np.arange(8) - q @ (q.T @ np.arange(8))
    args = (q, contrasts @ np.linalg.inv(r), residual, ids, method)
    cov, df, diagnostics = cluster_covariance_qr(*args, return_diagnostics=True)
    old_cov, old_df = cluster_covariance_qr(*args)
    np.testing.assert_array_equal(cov, old_cov)
    np.testing.assert_equal(df, old_df)
    assert diagnostics["working_target"] == "identity"
    assert diagnostics["n_clusters"] == 4
    with mp.workdps(60):
        design = mp.matrix(x.tolist())
        bread = (design.T * design) ** -1
        expected = []
        for contrast in contrasts:
            weights = design * bread * mp.matrix(contrast.tolist())
            contributions = [sum(weights[i] ** 2 for i, label in enumerate(ids) if label == g) for g in set(ids)]
            expected.append(float(sum(contributions) ** 2 / sum(v ** 2 for v in contributions)))
    assert expected[0] == 4 and expected[1] < 3
    np.testing.assert_allclose(diagnostics["effective_clusters"], expected, atol=0, rtol=1e-12)


def test_zero_contrast_has_undefined_effective_count():
    q = np.ones((6, 1)) / np.sqrt(6)
    args = (q, [[0.]], np.zeros(6), np.repeat([1, 2, 3], 2), "CR3")
    assert cluster_covariance_qr(*args)[0][0, 0] == 0.
    with pytest.raises(ValueError, match="effective cluster count"):
        cluster_covariance_qr(*args, return_diagnostics=True)


@pytest.mark.parametrize("method", ["CR2", "CR3"])
@pytest.mark.parametrize("sizes", [[1, 3, 4, 7, 1, 2, 8], [1, 1, 1], [5, 5]])
def test_cluster_size_distribution_uses_the_fit_sample(method, sizes):
    from collections import Counter

    labels = np.repeat(np.arange(len(sizes)) * -101, sizes)
    labels = np.random.default_rng(104).permutation(labels)
    q = np.full((len(labels), 1), 1 / np.sqrt(len(labels)))
    y = np.arange(len(labels), dtype=float)
    args = (q, [[1]], y - y.mean(), labels, method)
    cov, df, diagnostics = cluster_covariance_qr(*args, return_diagnostics=True)
    old_cov, old_df = cluster_covariance_qr(*args)
    np.testing.assert_array_equal(cov, old_cov)
    np.testing.assert_equal(df, old_df)
    observed = list(Counter(labels).values())
    bins = [(1, 1), (2, 3), (4, 7), (8, 15)]
    assert diagnostics["singleton_clusters"] == observed.count(1)
    assert diagnostics["cluster_sizes"] == {
        "min": min(observed), "max": max(observed),
        "bins": [
            {"lower": lo, "upper": hi, "n_clusters": count}
            for lo, hi in bins if (count := sum(lo <= size <= hi for size in observed))
        ],
    }

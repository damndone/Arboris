"""Exercise the verified native loader and the estimation-equation covariance boundary."""
import json

import mpmath as mp
import numpy as np
import pytest

from workbench.inference import cluster_covariance_qr, sandwich_covariance
from test_v192_inference_sandwich_reference import reference, REFERENCE


def fitted_scores():
    i = np.arange(1, 18)
    x = np.column_stack((np.ones(17), 7*i % 13 - 6))
    y = (3*i*i + 2*i) % 19 - 8
    q, r = np.linalg.qr(x)
    inverse_r = np.linalg.inv(r)
    return x * (y - q @ (q.T @ y))[:, None], inverse_r @ inverse_r.T, (q*q).sum(axis=1)


@pytest.mark.parametrize("method", ["HC0", "HC1", "HC2", "HC3", "CR1S", "HAC2"])
def test_native_against_independent_references(method):
    scores, bread, leverage = fitted_scores()
    options = {}
    if method in ("HC2", "HC3"):
        options["leverage"] = leverage
    if method == "CR1S":
        options["clusters"] = np.repeat([77, -9, 4, 600, 3], [2,4,3,5,3])
    if method == "HAC2":
        options.update(bandwidth=2, time=np.arange(17))
    actual = sandwich_covariance(scores, bread, "HAC" if method == "HAC2" else method, **options)
    with mp.workdps(60):
        expected, _ = reference(method)
        for got, wanted in zip(actual.flat, expected, strict=True):
            assert abs(mp.mpf(float(got)) / wanted - 1) < mp.mpf("1e-12")
    for provider in json.loads(REFERENCE.read_text()).values():
        if method in provider:
            np.testing.assert_allclose(actual.flatten(), np.array(provider[method], float), rtol=1e-10, atol=0)


@pytest.mark.parametrize(("method", "options", "reason"), [
    ("HC3", {"leverage": np.ones(17)}, "undefined"),
    ("HC2", {"leverage": np.full(17, np.nan)}, "undefined"),
    ("CR1", {"clusters": np.ones(17, int)}, "two distinct clusters"),
    ("HAC", {"time": np.arange(17)**2, "bandwidth": 1}, "equally spaced"),
])
def test_method_refusal(method, options, reason):
    scores, bread, _ = fitted_scores()
    with pytest.raises(ValueError, match=reason):
        sandwich_covariance(scores, bread, method, **options)


def test_nonsymmetric_bread_and_ordered_axes():
    scores = np.array([[1, -3], [2, 5], [4, -6], [3, 7]], dtype=float)
    bread = np.array([[.5, 2.0], [-1.0, .25]])
    transformed = scores @ bread.T
    expected = transformed.T @ transformed
    np.testing.assert_array_equal(sandwich_covariance(scores, bread, "HC0"), expected)
    np.testing.assert_array_equal(sandwich_covariance(scores, bread, "HAC", time=np.arange(4), bandwidth=0), expected)


@pytest.mark.parametrize("method", ["CR2", "CR3"])
def test_adjusted_cluster_covariance_and_contrast_df(method):
    i = np.arange(1, 18)
    x = np.column_stack((np.ones(17), 7*i % 13 - 6))
    y = (3*i*i + 2*i) % 19 - 8
    q, r = np.linalg.qr(x)
    residual = y - q @ (q.T @ y)
    labels = np.repeat([77, -9, 4, 600, 3], [2, 4, 3, 5, 3])
    covariance, dfs = cluster_covariance_qr(q, np.linalg.inv(r), residual, labels, method)
    with mp.workdps(60):
        expected, expected_dfs = reference(method)
        for got, wanted in zip(covariance.flat, expected, strict=True):
            assert abs(mp.mpf(float(got)) / wanted - 1) < mp.mpf("1e-12")
        for provider in json.loads(REFERENCE.read_text()).values():
            if method in provider:
                np.testing.assert_allclose(covariance.flatten(), np.array(provider[method], float), rtol=1e-10, atol=0)
            if method == "CR2":
                np.testing.assert_allclose(dfs, np.array(provider["Satterthwaite"], float), rtol=1e-10, atol=0)
        if method == "CR2":
            np.testing.assert_allclose(dfs, [float(x) for x in expected_dfs], rtol=1e-12, atol=0)
        else:
            assert dfs is None


def test_cluster_contrast_is_invariant_to_basis_rotation_and_row_permutation():
    x = np.column_stack((np.ones(17), np.arange(17), np.arange(17)**2))
    y = np.arange(17)**3 % 11
    q, r = np.linalg.qr(x)
    e = y - q @ (q.T @ y)
    labels = np.arange(17) % 5
    contrast = np.array([[1., -2., 3.]]) @ np.linalg.inv(r)
    cov, df = cluster_covariance_qr(q, contrast, e, labels, "CR2")
    rotation, _ = np.linalg.qr(np.array([[1., 2., 3.], [2., 2., -1.], [-1., 2., 0.]]))
    order = np.random.default_rng(7).permutation(17)
    changed_cov, changed_df = cluster_covariance_qr((q @ rotation)[order], contrast @ rotation, e[order], labels[order], "CR2")
    np.testing.assert_allclose(changed_cov, cov, rtol=1e-12, atol=0)
    np.testing.assert_allclose(changed_df, df, rtol=1e-12, atol=0)


def test_undefined_cluster_projection_is_refused():
    q = np.array([[1.], [0.], [0.], [0.]])
    with pytest.raises(ValueError, match="cluster leverage adjustment"):
        cluster_covariance_qr(q, [[1.]], np.zeros(4), [1, 2, 2, 3], "CR2")


def test_cr1_cluster_multiplier_is_distinct_from_cr1s():
    scores, bread, _ = fitted_scores()
    groups = np.arange(17) % 5
    cr1 = sandwich_covariance(scores, bread, "CR1", clusters=groups)
    cr1s = sandwich_covariance(scores, bread, "CR1S", clusters=groups)
    np.testing.assert_allclose(cr1 * 16/15, cr1s, rtol=1e-14, atol=0)


def test_returned_standard_errors_follow_parameter_order():
    from workbench.inference import standard_errors

    scores, bread, hats = fitted_scores()
    covariance = sandwich_covariance(scores, bread, "HC3", leverage=hats)
    reported = np.array(json.loads(REFERENCE.read_text())["Stata"]["HC3"], float).reshape(2, 2)
    np.testing.assert_allclose(standard_errors(covariance), np.diag(reported)**.5, rtol=1e-12, atol=0)
    with pytest.raises(ValueError, match="nonnegative"):
        standard_errors([[-1.]])


def test_non_aligned_input_is_copied_before_borrowing_rust_slices():
    scores, bread, _ = fitted_scores()
    buffer = bytearray(scores.nbytes + 1)
    unaligned = np.ndarray(scores.shape, dtype=np.float64, buffer=buffer, offset=1)
    unaligned[:] = scores
    assert unaligned.flags.c_contiguous and not unaligned.flags.aligned
    np.testing.assert_array_equal(
        sandwich_covariance(unaligned, bread, "HC0"),
        sandwich_covariance(scores, bread, "HC0"),
    )


def test_df_is_scale_invariant_for_tiny_estimable_contrast():
    q = np.ones((8, 1)) / np.sqrt(8)
    residual = np.arange(8) - 3.5
    groups = np.repeat(np.arange(4), 2)
    covariance, df = cluster_covariance_qr(q, [[1.]], residual, groups, "CR2")
    small, small_df = cluster_covariance_qr(q, [[1e-100]], residual, groups, "CR2")
    np.testing.assert_allclose(small / 1e-200, covariance, rtol=1e-12, atol=0)
    np.testing.assert_allclose(small_df, df, rtol=1e-12, atol=0)

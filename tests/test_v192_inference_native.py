"""Exercise the verified native loader and the estimation-equation covariance boundary.

Contrast-specific effective cluster counts, independently evaluated in design coordinates.

Exercise native sum-score conventions with independently fitted family references."""
import json
import mpmath as mp
import numpy as np
import pytest
from workbench.inference import cluster_covariance_qr, sandwich_covariance
from test_v192_inference_sandwich_reference import reference, REFERENCE
from pathlib import Path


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


@pytest.mark.parametrize("method", ["CR2", "CR3"])
def test_effective_cluster_counts_follow_the_contrast(method):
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


FIXTURE = Path(__file__).parents[1] / "docs/superpowers/evaluations/2026-11-21-v1.9.2-inference-validation-families.json"


REFERENCES = json.loads(FIXTURE.read_text())


def design():
    i = np.arange(1, 40)
    x = np.column_stack((np.ones(len(i)), (7*i) % 13 - 6))
    y = (3*i*i + 2*i) % 19 - 8
    groups = np.repeat(np.arange(6), [3, 8, 7, 9, 5, 7])
    return i, x, y, groups


def compare(name, covariance):
    sources = ["R"] if name == "WLS_HC0" else ["R", "Stata"]
    for source in sources:
        np.testing.assert_allclose(covariance.flatten(), np.array(REFERENCES[source][name], float), rtol=1e-10, atol=0)


@pytest.mark.parametrize("method", ["HC0", "HC1", "HC2", "HC3", "CR1S"])
def test_analytic_weight_score_is_weighted_once(method):
    i, x, y, groups = design()
    w = 1 + i % 4
    weighted_x = np.sqrt(w)[:, None] * x
    q, r = np.linalg.qr(weighted_x)
    beta = np.linalg.solve(r, q.T @ (y * np.sqrt(w)))
    inverse_r = np.linalg.inv(r)
    scores = x * (w * (y - x @ beta))[:, None]
    options = {}
    if method in {"HC2", "HC3"}:
        options["leverage"] = (q*q).sum(axis=1)
    if method == "CR1S":
        options["clusters"] = groups
    cov = sandwich_covariance(scores, inverse_r @ inverse_r.T, method, **options)
    compare(f"WLS_{method}", cov)


def test_iv_uses_projected_design_and_structural_residuals():
    i, exog, u, _ = design()
    z = (5*i) % 17 - 8
    endog = z + exog[:, 1] + u
    y = 2*endog - exog[:, 1] + u
    x = np.column_stack((exog, endog))
    instruments = np.column_stack((exog, z))
    q, _ = np.linalg.qr(instruments)
    projected = q @ (q.T @ x)
    beta = np.linalg.lstsq(projected, y, rcond=None)[0]
    scores = projected * (y - x @ beta)[:, None]
    compare("IV_HC1", sandwich_covariance(scores, np.linalg.inv(projected.T @ x), "HC1"))


def test_poisson_canonical_score_uses_model_information():
    i, x, _, _ = design()
    count = (i*i + 3*i) % 7
    beta = np.zeros(2)
    for _ in range(40):
        mu = np.exp(x @ beta)
        step = np.linalg.solve(x.T @ (mu[:, None] * x), x.T @ (count - mu))
        beta += step
        if np.max(np.abs(step)) < 1e-14:
            break
    else:
        pytest.fail("test reference IRLS did not converge")
    mu = np.exp(x @ beta)
    scores = x * (count - mu)[:, None]
    compare("Poisson_HC0", sandwich_covariance(scores, np.linalg.inv(x.T @ (mu[:, None]*x)), "HC0"))

    from workbench.inference import hc0_covariance_from_design
    bread = np.linalg.inv(x.T @ (mu[:, None] * x))
    actual = hc0_covariance_from_design(np.ascontiguousarray(x.T), count - mu, bread)
    compare("Poisson_HC0", actual)
    dense = sandwich_covariance(scores, bread, "HC0")
    np.testing.assert_array_equal(actual.view(np.uint64), dense.view(np.uint64))


@pytest.mark.parametrize("method", ["HC2", "HC3"])
def test_full_dummy_fe_leverage(method):
    _, x, y, groups = design()
    design_matrix = np.column_stack((x, np.eye(6)[groups, 1:]))
    q, r = np.linalg.qr(design_matrix)
    inverse_r = np.linalg.inv(r)
    scores = design_matrix * (y - q @ (q.T @ y))[:, None]
    covariance = sandwich_covariance(scores, inverse_r @ inverse_r.T, method, leverage=(q*q).sum(axis=1))
    compare(f"DummyFE_{method}", covariance[1:2, 1:2])

"""Multivariate inputs, transformed outputs, cluster diagnostics and spatial weights."""

from scipy.spatial.distance import cdist
import numpy as np
import pandas as pd
import pytest

from workbench import native_kernels
from workbench.data_v2 import bitmaps
from workbench.engine.packs.multivariate import correspondence, cronbach_alpha, fit_mca
from workbench.engine.packs.multivariate.clustering import _silhouette, fit_clustering
from workbench.engine.packs.multivariate.common import MultivariatePackError
from workbench.engine.packs.spatial_statistics.common import SpatialStatisticsPackError, prepare_weights


def test_n90_mca_preserves_type_and_spelling_with_repeated_labels_and_duplicate_indexes(monkeypatch):
    frame = pd.DataFrame({
        "a": [-0., 0., -0., 0., 2., 2., 0., 0.], "b": ["a", "a", "b", "b"] * 2,
    }, index=[8, 8, 4, 2, 1, 1, 1, 0])
    calls = []
    original = correspondence._category_token
    monkeypatch.setattr(correspondence, "_category_token", lambda item: calls.append(item) or original(item))
    result = fit_mca(frame, columns=["a", "b"], n_dimensions=1)["result"]
    assert result["indicator_columns"] == ["a=-0.0", "a=0.0", "a=2.0", "b=a", "b=b"]
    assert len(calls) <= 11, "Tokenize categories once before filling the indicator matrix"
    frame["a"] = pd.array([1, "1", True, 1., 2., True, 1, 1.], dtype=object)
    assert fit_mca(frame, columns=["a", "b"], n_dimensions=1)["result"]["category_counts"]["a"] == 5


def test_n90_mca_validates_later_categories_even_after_capacity_is_exceeded():
    frame = pd.DataFrame({"a": np.arange(101), "b": np.zeros(101)})
    frame.loc[100, "b"] = np.inf
    with pytest.raises(MultivariatePackError, match="NON_FINITE_VALUE"):
        fit_mca(frame, columns=["a", "b"], n_dimensions=1)


def test_n91_discriminant_keeps_stratified_permutations_and_original_row_order(monkeypatch):
    from workbench.data_v2 import bitmaps
    from workbench.engine.packs.multivariate import discriminant

    labels = np.array([1, "1", 2**63 + 3, 1, "1", 1, 2**63 + 3, "1", 1] * 3, dtype=object)
    frame = pd.DataFrame({"x": np.arange(len(labels)), "y": labels}, index=np.arange(len(labels)) // 2)
    rng = np.random.default_rng(42)
    classes = [1, 2**63 + 3, "1"]
    pieces = [np.flatnonzero(labels == label) for label in classes]
    test = np.sort(np.concatenate([rng.permutation(rows)[:round(.3 * len(rows))] for rows in pieces]))
    for fallback in (False, True):
        if fallback:
            monkeypatch.setattr(bitmaps, "library", lambda: None)
        _, _, order, groups, _, _ = discriminant.prepare_supervised(frame, ["x"], "y")
        assert list(order) == classes
        train, held = discriminant._split_holdout(groups, .3, 42)
        np.testing.assert_array_equal(held, test)
        for training, rows in zip(train, pieces, strict=True):
            np.testing.assert_array_equal(training, np.setdiff1d(rows, test))
    frame['z'] = np.sin(frame.x)
    changed = frame.copy()
    changed.iloc[test, 0] += 1000
    for method in ("lda", "qda"):
        opts = dict(features=["x", "z"], target="y", method=method, prior_policy="empirical",
                    regularization=.1, evaluation="holdout", test_size=.3, random_state=42)
        before = discriminant.fit_discriminant(frame, **opts)["result"]
        after = discriminant.fit_discriminant(changed, **opts)["result"]
        assert before["class_parameters"] == after["class_parameters"], "Fit only the retained training rows"


def test_n92_manova_bounds_only_position_evidence_and_preserves_label_collision_checks():
    from workbench.engine.packs.multivariate.manova import prepare_frame

    frame = pd.DataFrame({"a": [0., np.nan, 1., 3., 2.], "b": [2., 4., 5., 6., 7.], "factor": [2, 10, 2, 10, 10]})
    args = (["a", "b"], ["factor"], [], "complete_case_v1", 2)
    complete, prefix, count, truncated, levels = prepare_frame(frame, *args)
    assert (prefix, count, truncated, levels) == ((0, 2), 4, True, {"factor": ["10", "2"]})
    assert list(complete.factor) == ["2", "2", "10", "10"]
    for labels in ([0., 1., -0., 1., 1.], [1, 1, "1", "2", "2"]):
        with pytest.raises(MultivariatePackError, match="ambiguous category identities"):
            prepare_frame(frame.assign(factor=labels), *args)


def test_n113_omitted_columns_keep_sequential_totals_and_numpy_variances(monkeypatch):
    data = np.asfortranarray(np.random.default_rng(21).normal(size=(271, 13)))
    data[:, 1] *= 1e20
    data[:, 4] = -data[:, 1]
    omitted = native_kernels.omission_variances(data)
    if omitted is not None:
        expected = np.array([np.var(np.delete(data, i, axis=1).sum(axis=1), ddof=1) for i in range(13)])
        assert omitted.tobytes() == expected.tobytes()
    assert native_kernels.omission_variances(data.copy()) is None
    frame = pd.DataFrame(data, columns=[f"item{i}" for i in range(13)])
    result = cronbach_alpha(frame, list(frame))
    monkeypatch.setattr(native_kernels, "_library", lambda: None)
    assert result == cronbach_alpha(frame, list(frame))


def test_n114_result_arrays_preserve_shape_scalars_and_pack_rejections():
    import pytest

    from workbench.engine.packs import repeated_measures_anova
    from workbench.engine.packs.multivariate.common import json_native as multivariate
    from workbench.engine.packs.time_series.common import json_native as time_series

    matrix = np.asfortranarray([[-0., 2.], [1e-308, 1e20]])
    for convert, reason in ((multivariate, "MULTIVARIATE_NON_FINITE_VALUE"),
                            (time_series, "TIME_SERIES_NON_FINITE_RESULT"),
                            (repeated_measures_anova._json_native, "REPEATED_MEASURES_ANOVA_NON_FINITE_RESULT")):
        result = convert({"matrix": matrix, "labels": np.array([2**63 + 7], dtype=np.uint64)})
        assert np.array(result["matrix"]).tobytes() == matrix.tobytes()
        assert result["labels"] == [2**63 + 7]
        assert convert(np.empty((2, 0))) == [[], []]
        with pytest.raises(ValueError, match=reason):
            convert(np.array([0., np.inf]))
    assert time_series(np.array([2. + 1e-12j])) == [2.]
    with pytest.raises(ValueError, match="materially complex"):
        time_series(np.array([2. + 1e-6j]))


def test_n106_stable_silhouette_groups_match_singletons_and_pairwise_numpy_reduction(monkeypatch):
    values = np.random.default_rng(106).normal(size=(171, 4))
    distances = cdist(values, values, metric="cityblock")
    labels = np.arange(len(values)) % 6 == 0
    labels = labels.astype(np.int64)
    labels[-1] = 2
    scores = native_kernels.silhouette_scores(distances, labels, 3)
    result = _silhouette(distances, labels)
    if native_kernels._library() is not None:
        assert scores[-1] == 1.0
        distances[0, 1] = np.nan
        assert native_kernels.silhouette_scores(distances, labels, 3) is None
        distances[0, 1] = distances[1, 0]
    monkeypatch.setattr(native_kernels, "_library", lambda: None)
    assert result == _silhouette(distances, labels)


@pytest.mark.parametrize("algorithm", ["kmeans", "hierarchical"])
def test_n106_candidate_report_reuses_the_declared_seed_and_selected_fit(algorithm, monkeypatch):
    frame = pd.DataFrame(np.random.default_rng(82).normal(size=(44, 3)), columns=list("xyz"))
    options = dict(algorithm=algorithm, standardization="none", include_assignments=True,
                   random_state=28 if algorithm == "kmeans" else None)
    report = fit_clustering(frame, list(frame), selection="silhouette_candidates", candidate_ks=[4, 2, 3], **options)
    monkeypatch.setattr(native_kernels, "_library", lambda: None)
    assert report == fit_clustering(frame, list(frame), selection="silhouette_candidates", candidate_ks=[4, 2, 3], **options)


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

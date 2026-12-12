import numpy as np
import pandas as pd
import pytest

from workbench.engine.packs.multivariate import correspondence, fit_mca
from workbench.engine.packs.multivariate.common import MultivariatePackError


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
        _, _, order, groups, _, _ = discriminant._prepare_supervised(frame, ["x"], "y")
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
    from workbench.engine.packs.multivariate.manova import _prepare_frame

    frame = pd.DataFrame({"a": [0., np.nan, 1., 3., 2.], "b": [2., 4., 5., 6., 7.], "factor": [2, 10, 2, 10, 10]})
    args = (["a", "b"], ["factor"], [], "complete_case_v1", 2)
    complete, prefix, count, truncated, levels = _prepare_frame(frame, *args)
    assert (prefix, count, truncated, levels) == ((0, 2), 4, True, {"factor": ["10", "2"]})
    assert list(complete.factor) == ["2", "2", "10", "10"]
    for labels in ([0., 1., -0., 1., 1.], [1, 1, "1", "2", "2"]):
        with pytest.raises(MultivariatePackError, match="ambiguous category identities"):
            _prepare_frame(frame.assign(factor=labels), *args)

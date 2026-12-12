import numpy as np
import pandas as pd
import pytest
from scipy.spatial.distance import cdist

from workbench import native_kernels
from workbench.engine.packs.multivariate.clustering import _silhouette, fit_clustering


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

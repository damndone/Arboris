import json

import numpy as np
import pandas as pd
import pytest

from workbench import network_analysis as network
from workbench.data_v2 import bitmaps
from workbench.data_v2.network import network_paths


def _encoded(result):
    return json.dumps(result, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def test_n52_complete_network_payload_matches_reference_in_both_directions(monkeypatch):
    if bitmaps.library() is None:
        pytest.skip("optional native/data_core build absent")
    matrix = np.zeros((19, 19))
    for a, b in [(0, 1), (0, 2), (0, 3), (1, 4), (2, 4), (3, 4), (3, 5), (4, 6), (5, 6), (6, 0), (7, 8)]:
        matrix[a, b] = 1
    names = [f"node{i}" for i in range(len(matrix))]
    for directed in (False, True):
        adjacency = matrix if directed else np.maximum(matrix, matrix.T)
        frame = pd.DataFrame(adjacency, columns=names)
        options = dict(input_form="adjacency_matrix", matrix_columns=names, directed=directed)
        with monkeypatch.context() as patch:
            patch.setattr(bitmaps, "library", lambda: None)
            reference = network.network_centrality(frame, options)
        with monkeypatch.context() as patch:
            patch.setattr(network, "_betweenness", lambda *_a, **_k: pytest.fail("Reuse the native summaries and path scores"))
            actual = network.network_centrality(frame, options)
        assert _encoded(actual) == _encoded(reference)
        assert actual["nodes"][-1]["unreachable_nodes"] == names[:10]
        assert actual["connected_components"] == (None if directed else 12)


@pytest.mark.parametrize("directed", [False, True])
def test_fallback_reuses_distances_without_a_second_dense_path_matrix(monkeypatch, directed):
    from scipy.sparse.csgraph import shortest_path

    matrix = np.zeros((32, 32))
    matrix[np.arange(10), np.arange(1, 11)] = 1
    matrix[11:14, 14:18] = 1
    matrix[18, 11:14] = 1
    if not directed:
        matrix = np.maximum(matrix, matrix.T)
    names = [str(i) for i in range(len(matrix))]
    distances = shortest_path(matrix, method="D", directed=directed, unweighted=True)
    monkeypatch.setattr(bitmaps, "library", lambda: None)
    seen = []
    compute = network._betweenness

    def collect(neighbours, *, observe):
        def check(source, distance):
            seen.append(source)
            assert distance.shape == (len(matrix),), "Retain one distance vector per source"
            observe(source, distance)
        return compute(neighbours, observe=check)

    monkeypatch.setattr(network, "_betweenness", collect)
    result = network.network_centrality(pd.DataFrame(matrix, columns=names),
        dict(input_form="adjacency_matrix", matrix_columns=names, directed=directed))
    assert seen == list(range(len(matrix)))
    for row, node in zip(distances, result["nodes"], strict=True):
        reachable = np.isfinite(row)
        assert node["reachable_nodes"] == reachable.sum() - 1
        assert node["sum_of_distances"] == (row[reachable].sum() if reachable.sum() > 1 else None)
        assert node.get("unreachable_nodes", []) == [names[i] for i in np.flatnonzero(~reachable)[:10]]
    assert result["connected_components"] == (None if directed else sum(not np.isfinite(row[:i]).any()
                                                                      for i, row in enumerate(distances)))


def test_n52_many_equal_paths_and_both_memory_orders_keep_exact_scores():
    if bitmaps.library() is None:
        pytest.skip("optional native/data_core build absent")
    matrix = np.zeros((111, 111))
    for i in range(0, 108, 3):
        matrix[i:i + 3, i + 3:i + 6] = 1
    reference = network._betweenness([np.flatnonzero(row) for row in matrix])
    for array in (matrix, matrix.T.copy().T):
        count, farness, scores, unreachable, _ = network_paths(array, unreachable_limit=3)
        assert scores.tobytes() == reference.tobytes()
        assert count[0] == 108 and farness[0] == 3 * sum(range(1, 37))
        np.testing.assert_array_equal(unreachable[-1], [0, 1, 2])


def test_n52_native_rejection_and_overflow_are_distinct(monkeypatch, caplog):
    matrix = np.eye(3)
    broken = type("Broken", (), {"arboris_data_network_paths": lambda *_: -1})()
    monkeypatch.setattr(bitmaps, "library", lambda: broken)
    with pytest.raises(RuntimeError, match="network path"):
        network_paths(matrix, unreachable_limit=1)
    monkeypatch.setattr(broken, "arboris_data_network_paths", lambda *_: 0)
    assert network_paths(matrix, unreachable_limit=1) is None
    assert "overflowed" in caplog.text


def test_n53_edge_labels_match_string_identity_before_duplicate_collapse(monkeypatch):
    cases = [
        pd.DataFrame({"a": [2**60, 2**60 + 1, 2**60], "b": ["x", str(2**60), "x"]}),
        pd.DataFrame({"a": [-0., 0., 1., np.inf], "b": [0., 1., -0., -np.inf]}),
        pd.DataFrame({"a": pd.Series(["y", "x", "x"], dtype="category"), "b": ["z", "z", "z"]}),
        pd.DataFrame({"a": [1, "1", "z"], "b": ["a", "b", "a"]}),
    ]
    for frame in cases:
        ends = [(str(a), str(b)) for a, b in frame.itertuples(index=False)]
        names = sorted({label for pair in ends for label in pair})
        for directed in (False, True):
            expected = np.zeros((len(names), len(names)))
            for a, b in ends:
                expected[names.index(a), names.index(b)] = 1.
                if not directed:
                    expected[names.index(b), names.index(a)] = 1.
            with monkeypatch.context() as patch:
                patch.setattr(pd.DataFrame, "itertuples", lambda *_a, **_k: pytest.fail("Do not box row pairs"))
                labels, adjacency = network._edge_list(frame, "a", "b", directed)
            assert labels == names and adjacency.tobytes() == expected.tobytes()


def test_n53_refuse_oversize_networks_before_dense_allocation_and_keep_invalid_input_order(monkeypatch):
    edges = pd.DataFrame({"a": np.arange(network.MAX_NODES), "b": np.arange(network.MAX_NODES) + 1})
    zeros = np.zeros

    def bounded(shape, *args, **kwargs):
        assert shape != (network.MAX_NODES + 1,) * 2, "Refuse oversized node sets before allocating adjacency"
        return zeros(shape, *args, **kwargs)

    monkeypatch.setattr(np, "zeros", bounded)
    with pytest.raises(network.NetworkInputError, match="above the limit"):
        network._edge_list(edges, "a", "b", False)
    edges.loc[0, "b"] = 0
    with pytest.raises(network.NetworkInputError, match="self-ties"):
        network._edge_list(edges, "a", "b", False)
    edges.loc[1, "a"] = np.nan
    with pytest.raises(network.NetworkInputError, match="missing source"):
        network._edge_list(edges, "a", "b", False)
    with pytest.raises(network.NetworkInputError, match="unambiguous"):
        network._edge_list(edges[["a", "a"]], "a", "a", False)


def test_oversize_adjacency_is_rejected_before_conversion(monkeypatch):
    monkeypatch.setattr(network, "MAX_NODES", 2)
    frame = pd.DataFrame({"a": ["invalid"] * 3, "b": 1, "c": 1})
    with pytest.raises(network.NetworkInputError, match="above the limit"):
        network.network_centrality(frame, {"input_form": "adjacency_matrix", "matrix_columns": list(frame)})

"""test.discrete_causal_graph: the Rust PC kernel against pcalg and bnlearn, and the family's contract.

oracle.json comes from tests/fixtures/discrete_causal_graph/generate_oracle.R (pcalg 2.7.12, bnlearn 5.3) on the
data cases.py generates; the suite never calls R.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
from itertools import combinations
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from workbench import native_causal_graph
from workbench.native_causal_graph import (NeighbourhoodTooLarge, critical_values, g_square, pc_stable,
                                          pc_stable_resamples)
from workbench.statistical_test_values import StatisticalTestContractError
from workbench.statistical_tests import TEST_FAMILIES, run_named_statistical_test

FIXTURES = Path(__file__).parent / "fixtures/discrete_causal_graph"
ORACLE = json.loads((FIXTURES / "oracle.json").read_text())
G_SQUARE_RELATIVE = 1e-12


def _load_cases():
    spec = importlib.util.spec_from_file_location("discrete_causal_graph_cases", FIXTURES / "cases.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


CASES_MODULE = _load_cases()
CASES = CASES_MODULE.cases()


def _codes(frame: pd.DataFrame):
    codes = np.column_stack([pd.factorize(frame[c], sort=True)[0] for c in frame]).astype(np.uint8)
    return codes, [int(frame[c].nunique()) for c in frame]


def test_the_generated_data_is_the_data_the_oracle_saw():
    assert set(CASES) == set(ORACLE["graphs"])
    for name, frame in CASES.items():
        assert hashlib.sha256(CASES_MODULE.csv_bytes(frame)).hexdigest() == ORACLE["graphs"][name]["sha256"], (
            f"{name}: cases.py now generates other data; rerun generate_oracle.R on its output")


@pytest.mark.parametrize("name", sorted(ORACLE["graphs"]))
@pytest.mark.parametrize("alpha", ["0.05", "0.01"])
def test_the_graph_is_pcalgs_cell_for_cell(name, alpha):
    codes, levels = _codes(CASES[name])
    graph = pc_stable(codes, levels, alpha=float(alpha))
    reference = ORACLE["graphs"][name]["by_alpha"][alpha]
    assert graph.pdag.tolist() == reference["pcalg_pdag"]
    if graph.tests_below_min_rows == 0:
        skeleton = ((graph.pdag != 0) | (graph.pdag.T != 0)).astype(int)
        assert skeleton.tolist() == reference["bnlearn_skeleton"]


def test_the_grid_reaches_rows_per_df_conflicts_and_ambiguous_triples():
    below = conflicts = ambiguous = directed = 0
    for name, frame in CASES.items():
        codes, levels = _codes(frame)
        for alpha in (0.05, 0.01):
            graph = pc_stable(codes, levels, alpha=alpha)
            below += graph.tests_below_min_rows
            conflicts += int(np.count_nonzero(np.triu(graph.pdag == 2)))
            ambiguous += graph.ambiguous_triples
            directed += int(np.count_nonzero((graph.pdag == 1) & (graph.pdag.T == 0)))
    assert below and conflicts and ambiguous and directed


def test_g_square_is_bnlearns():
    for check in ORACLE["g_square"]:
        codes, levels = _codes(CASES[check["case"]])
        value = g_square(codes, levels, check["x"], check["y"], list(check["given"]))
        reference = float(check["g_square"])
        assert abs(value - reference) <= G_SQUARE_RELATIVE * max(1.0, abs(reference)), check
        df = (levels[check["x"]] - 1) * (levels[check["y"]] - 1) * int(np.prod([levels[s] for s in check["given"]]))
        assert df == check["df"]


@pytest.mark.parametrize("levels,rows", [([2, 3, 4, 2], 1000), ([2] * 9, 5000), ([4, 4, 3], 100), ([2, 2], 15),
                                              ([2, 4, 5, 7, 9], 500000), ([2, 2], 9)])
def test_every_reachable_df_has_a_critical_value(levels, rows):
    """Calibration must cover exactly the attainable conditioning sets."""
    degrees, critical = critical_values(levels, rows, 0.05)
    expected = set()
    for x, y in combinations(range(len(levels)), 2):
        rest = [k for k in range(len(levels)) if k not in (x, y)]
        for size in range(len(rest) + 1):
            for given in combinations(rest, size):
                df = (levels[x] - 1) * (levels[y] - 1) * int(np.prod([levels[s] for s in given]))
                if rows >= 10 * df:
                    expected.add(df)
    assert expected == set(degrees.tolist()) and np.all(np.diff(degrees.astype(np.int64)) > 0)
    assert all(rows >= 10 * df for df in degrees.tolist())
    assert np.all(np.isfinite(critical)) and np.all(critical > 0)


def test_a_wide_neighbourhood_is_refused_with_the_node():
    frame = CASES["latent2"]
    codes, levels = _codes(frame)
    with pytest.raises(NeighbourhoodTooLarge) as exc:
        pc_stable(codes, levels, alpha=0.05, neighbour_limit=1)
    assert exc.value.degree > 1 and 0 <= exc.value.node < frame.shape[1]


def _collider(n=4000, seed=3):
    rng = np.random.default_rng(seed)
    a, b, z = rng.integers(0, 2, n), rng.integers(0, 2, n), rng.integers(0, 3, n)
    c = np.where(rng.random(n) < 0.1, rng.integers(0, 2, n), a | b)
    return pd.DataFrame({"a": a, "b": b, "c": c, "z": z})


def _chain(n=4000, seed=4):
    rng = np.random.default_rng(seed)
    a = rng.integers(0, 2, n)
    b = np.where(rng.random(n) < 0.2, 1 - a, a)
    c = np.where(rng.random(n) < 0.2, 1 - b, b)
    return pd.DataFrame({"a": a, "b": b, "c": c})


def _run(frame, focus, **options):
    result = run_named_statistical_test(frame, family="discrete_causal_graph", analysis_columns=list(frame.columns),
                                        focus=focus, bootstrap_replications=50, **options)
    [row] = result["results"]
    return row


def test_a_collider_orients_both_edges_and_determined_follows_the_share():
    row = _run(_collider(), ["c", "a"])
    effect = row["effect"]
    share = effect["bootstrap_share"]["a -> c"]
    assert effect["direct_edge"] == "a -> c" and effect["most_supported_edge"] == "a -> c" and share >= 0.85
    assert effect["direction_determined"] is (share >= 0.95)
    assert effect["causal_relation"] == "a causes c"
    assert effect["causal_relation_determined"] is (effect["causal_relation_share"]["a causes c"] >= 0.95)
    assert sum(effect["bootstrap_share"].values()) == pytest.approx(1)
    assert sum(effect["causal_relation_share"].values()) == pytest.approx(1)
    assert row["test_type"] == "discrete_causal_graph" and row["nobs"] == 4000


def test_a_chain_is_not_identified_and_names_the_separating_set():
    adjacent = _run(_chain(), ["a", "b"])["effect"]
    assert adjacent["direct_edge"] == "a - b (direction not identified)" and not adjacent["direction_determined"]
    assert adjacent["causal_relation_estimate"] == "not identified"
    apart = _run(_chain(), ["a", "c"])["effect"]
    assert apart["direct_edge"] is None and apart["separating_set"] == ["b"]
    assert apart["separating_test"]["p_value"] > 0.05 and apart["marginal_test"]["p_value"] < 1e-6
    assert apart["causal_relation_estimate"] == "not identified"


def test_independent_columns_cause_neither():
    effect = _run(_collider(), ["a", "z"])["effect"]
    assert effect["direct_edge"] is None and effect["causal_relation_estimate"] == "neither causes the other"


def test_a_conflict_is_reported_not_oriented():
    effect = _run(CASES["latent2"], ["b", "c"])["effect"]
    assert effect["direct_edge"] == "b <-> c (conflicting orientations)" and not effect["direction_determined"]


def test_the_same_seed_gives_the_same_result_and_text_labels_work():
    frame = _collider().replace({"c": {0: "no", 1: "yes"}})
    first, second = _run(frame, ["a", "c"], seed=11), _run(frame, ["a", "c"], seed=11)
    assert first == second and first["effect"]["levels"]["c"] == ["no", "yes"]


def test_missing_rows_are_dropped_and_counted_and_constant_columns_listed():
    frame = _collider().assign(k=1)
    frame.loc[:9, "z"] = np.nan
    row = _run(frame, ["a", "c"])
    assert row["nobs"] == 3990 and row["rows_dropped_missing"] == 10
    assert row["effect"]["graph"]["constant_columns_without_edges"] == ["k"]


@pytest.mark.parametrize("change,message", [
    (lambda f: f.assign(w=np.arange(len(f))), "more than 10 distinct values: w"),
    (lambda f: f.assign(w=np.nan), "no observed values: w"),
    (lambda f: f.head(20), "at least 30 rows"),
])
def test_inputs_it_cannot_take_are_refused_by_name(change, message):
    with pytest.raises(StatisticalTestContractError, match=message):
        _run(change(_collider()), ["a", "c"])


def test_a_constant_focus_and_a_bad_focus_are_refused():
    with pytest.raises(StatisticalTestContractError, match="cannot relate a constant column: k"):
        _run(_collider().assign(k=1), ["a", "k"])
    with pytest.raises(StatisticalTestContractError, match="focus names two different analysis columns"):
        _run(_collider(), ["a", "a"])


def test_the_family_runs_only_when_named():
    assert not TEST_FAMILIES["discrete_causal_graph"].automatic


@pytest.mark.parametrize("name", ["dag1", "dag17", "latent2"])
def test_threaded_resamples_are_the_serial_graphs_whatever_the_thread_count(name, monkeypatch):
    codes, levels = _codes(CASES[name])
    indices = np.random.default_rng(9).integers(0, len(codes), (7, len(codes)))
    serial = [pc_stable(codes[row], levels, alpha=0.05).pdag for row in indices]
    for budget in (codes.size, 64 * codes.size):
        monkeypatch.setattr(native_causal_graph, "RESAMPLE_BUFFER_BYTES", budget)
        pdags, status = pc_stable_resamples(codes, levels, indices, alpha=0.05)
        assert status.tolist() == [0] * 7 and all(np.array_equal(a, b) for a, b in zip(pdags, serial))


def test_a_resample_whose_neighbourhood_is_too_wide_is_marked_not_fatal():
    codes, levels = _codes(CASES["latent2"])
    indices = np.random.default_rng(9).integers(0, len(codes), (3, len(codes)))
    pdags, status = pc_stable_resamples(codes, levels, indices, alpha=0.05, neighbour_limit=1)
    assert set(status.tolist()) == {3} and not pdags.any()


def test_resample_indices_out_of_range_are_refused():
    codes, levels = _codes(CASES["latent0"])
    with pytest.raises(ValueError, match="invalid kernel input"):
        pc_stable_resamples(codes, levels, np.full((2, len(codes)), len(codes)), alpha=0.05)


def test_without_a_focus_more_than_twenty_columns_are_refused():
    frame = pd.DataFrame({f"c{k}": np.arange(40) % 2 for k in range(21)})
    with pytest.raises(StatisticalTestContractError, match="name the pair asked about in options.focus"):
        run_named_statistical_test(frame, family="discrete_causal_graph", analysis_columns=list(frame.columns))


def test_mixed_value_types_are_coded_and_labels_stay_json_values():
    frame = _collider()
    mixed = frame.assign(z=frame["z"].astype(object))
    mixed.loc[0, "z"] = "two"
    assert _run(mixed, ["a", "z"])["effect"]["levels"]["z"] == [0, 1, 2, "two"]
    dated = frame.assign(c=pd.to_datetime("2020-01-01") + pd.to_timedelta(frame["c"], unit="D"))
    levels = _run(dated, ["a", "c"])["effect"]["levels"]["c"]
    assert levels == ["2020-01-01 00:00:00", "2020-01-02 00:00:00"]
    json.dumps(levels)


def test_the_workflow_step_runs_it_and_preflight_refuses_bad_inputs():
    from workbench.agent.workflow_capability_adapters import (WorkflowCapabilityAdapterError,
                                                              get_workflow_capability_adapter, preflight_statistical)

    frame = _collider()
    raw = {"operation_id": "test.discrete_causal_graph", "input_mode": "frame",
           "column_bindings": {"columns": list(frame.columns)},
           "options": {"focus": ["a", "c"], "bootstrap_replications": 50}}
    assert preflight_statistical(frame, raw) is None
    adapter = get_workflow_capability_adapter("statistical_test")
    [row] = adapter.execute(frame, adapter.validate_request(raw["operation_id"], raw)).payload["result"]["results"]
    assert row["effect"]["direct_edge"] == "a -> c" and row["effect"]["left_out_columns"] == []
    with pytest.raises(WorkflowCapabilityAdapterError, match="more than 10 distinct values: w"):
        preflight_statistical(frame.assign(w=np.arange(len(frame))), {**raw, "column_bindings": {
            "columns": [*frame.columns, "w"]}})


@pytest.mark.parametrize("width", [1, 2, 5, 20, 65, 100])
def test_native_reachability_preserves_paths_without_adding_empty_paths(width):
    from scipy.sparse.csgraph import breadth_first_order

    for probability in (0, .03, .5):
        graph = np.random.default_rng(width).random((width, width)) < probability
        np.fill_diagonal(graph, False)
        graph = graph.T
        before = graph.copy()
        expected = np.zeros_like(graph)
        for i in range(width):
            for j in np.flatnonzero(graph[i]):
                expected[i, breadth_first_order(graph, j, return_predecessors=False)] = True
        np.testing.assert_array_equal(native_causal_graph.reachable(graph), expected)
        np.testing.assert_array_equal(graph, before)


def test_native_reachability_requires_a_square_boolean_adjacency():
    for bad in (np.ones((3, 2), bool), np.ones((0, 0), bool), np.eye(3), np.array([True])):
        with pytest.raises(ValueError):
            native_causal_graph.reachable(bad)


@pytest.mark.parametrize("width", [2, 3, 8, 20, 65, 100])
def test_graph_votes_match_independent_paths_and_every_edge_state(width):
    from scipy.sparse.csgraph import shortest_path

    rng = np.random.default_rng(width)
    pairs = [(0, width - 1), (width - 1, 0)]
    graphs = np.zeros((17, width, width), dtype=np.int8)
    expected = np.zeros((len(pairs), 9), dtype=np.uint64)
    outcomes = [(1, 0), (0, 1), (1, 1), (2, 2), (0, 0)]
    for i, g in enumerate(graphs):
        for a, b in zip(*np.where(np.triu(rng.random(g.shape) < 2 / width, 1)), strict=True):
            g[a, b], g[b, a] = outcomes[rng.integers(4)]
        g[0, -1], g[-1, 0] = outcomes[i % 5]
        sure = np.isfinite(shortest_path((g == 1) & (g.T == 0), directed=True, unweighted=True))
        maybe = np.isfinite(shortest_path(g != 0, directed=True, unweighted=True))
        for row, (a, b) in zip(expected, pairs, strict=True):
            row[outcomes.index((g[a, b], g[b, a]))] += 1
            relation = (0 if sure[a, b] else 1) if sure[a, b] != sure[b, a] else (
                3 if maybe[a, b] or maybe[b, a] else 2)
            row[5 + relation] += 1
    before = graphs.copy()
    actual = native_causal_graph.graph_votes(graphs[::-1], pairs)
    np.testing.assert_array_equal(actual, expected)
    np.testing.assert_array_equal(actual, native_causal_graph.graph_votes(graphs[:16], pairs)
                                  + native_causal_graph.graph_votes(graphs[16:], pairs))
    np.testing.assert_array_equal(before, graphs)


def test_graph_votes_refuse_invalid_shapes_indices_and_inconsistent_conflicts():
    vote = native_causal_graph.graph_votes
    good = np.zeros((2, 3, 3), dtype=np.int8)
    for graph in (good[0], good[:, :2], good.astype(float), np.ones_like(good), np.full_like(good, -1)):
        with pytest.raises(ValueError):
            vote(graph, [(0, 1)])
    for pair in [(-1, 1), (1, 1), (0, 3), (0.5, 1), (0, 1, 2)]:
        with pytest.raises(ValueError):
            vote(good, [pair])
    good[0, 0, 1] = 2
    with pytest.raises(ValueError):
        vote(good, [(0, 1)])


def test_graph_build_identity_matches_loaded_abi():
    from workbench.native_build import MODULES

    assert native_causal_graph._library().arboris_causal_graph_abi() == MODULES["causal_graph"][3]


def test_pc_calibrates_once_and_never_reuses_incompatible_thresholds(monkeypatch):
    from scipy import stats

    calls = []
    original = stats.chi2.isf

    def record(alpha, df):
        calls.append(alpha)
        return original(alpha, df)

    monkeypatch.setattr(stats.chi2, "isf", record)
    frame = _chain(417, seed=88)
    _run(frame, ["a", "c"], confidence_level=0.93)
    assert len(calls) == 1
    _run(frame, ["a", "c"], confidence_level=0.94)
    _run(frame.iloc[:-1], ["a", "c"], confidence_level=0.94)
    _run(frame.assign(extra=np.arange(417) % 3), ["a", "c"], confidence_level=0.94)
    assert calls == [1 - 0.93] + [1 - 0.94] * 3


@pytest.mark.parametrize("levels", [[1, 2], [0, 2], [2, 257], [2, 2.5], [2], [[2], [2]]])
def test_invalid_level_counts_cannot_reach_native_calibration(levels):
    with pytest.raises(ValueError):
        critical_values(levels, 100, 0.05)


def test_calibration_cache_cannot_bypass_level_type_checks():
    codes = np.zeros((120, 2), dtype=np.uint8)
    pc_stable(codes, [2, 2], alpha=0.05)
    with pytest.raises(ValueError):
        pc_stable(codes, [2.0, 2.0], alpha=0.05)


def test_wide_calibration_can_grow_beyond_the_initial_buffer():
    levels = [2, 3, 4, 5, 6, 7, 8, 9, 10, 2]
    degrees, values = critical_values(levels, 100000, 0.05)
    assert degrees.size > 256 and np.isfinite(values).all()
    assert degrees[-1] <= 10000


@pytest.mark.parametrize("column", ["conflicting values", "not identified", "before <-> after"])
def test_column_names_do_not_change_a_directed_result(column):
    effect = _run(_collider().rename(columns={"a": column}), ["c", column])["effect"]
    assert effect["conclusion"].startswith(f"{column} -> c is a direct edge")
    assert effect["direction_determined"] is (effect["bootstrap_share"][f"{column} -> c"] >= 0.95)


def test_arrow_in_name_cannot_identify_an_undirected_edge():
    column = "before -> after"
    effect = _run(_chain().rename(columns={"a": column}), [column, "b"])["effect"]
    assert effect["direct_edge"].endswith("(direction not identified)")
    assert not effect["direction_determined"]


def test_observed_bootstrap_and_g_tests_reuse_one_encoded_table(monkeypatch):
    original = native_causal_graph._codes
    buffers = []

    def track(codes, levels):
        matrix, levels = original(codes, levels)
        assert np.shares_memory(matrix, codes)
        buffers.append(matrix.ctypes.data)
        return matrix, levels

    monkeypatch.setattr(native_causal_graph, "_codes", track)
    result = run_named_statistical_test(_chain(360), family="discrete_causal_graph",
                                        analysis_columns=["a", "b", "c"], bootstrap_replications=50)
    assert len(result["results"]) == 3
    assert len(buffers) > 1 and len(set(buffers)) == 1

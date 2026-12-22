"""network.centrality against the published Padgett Florentine marriage network (QRData 403)."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from workbench.network_analysis import NetworkInputError, network_centrality

FAMILIES = ["ACCIAIUOL", "ALBIZZI", "BARBADORI", "BISCHERI", "CASTELLAN", "GINORI", "GUADAGNI", "LAMBERTES",
            "MEDICI", "PAZZI", "PERUZZI", "PUCCI", "RIDOLFI", "SALVIATI", "STROZZI", "TORNABUON"]
MARRIAGES = [("ACCIAIUOL", "MEDICI"), ("ALBIZZI", "GINORI"), ("ALBIZZI", "GUADAGNI"), ("ALBIZZI", "MEDICI"),
             ("BARBADORI", "CASTELLAN"), ("BARBADORI", "MEDICI"), ("BISCHERI", "GUADAGNI"), ("BISCHERI", "PERUZZI"),
             ("BISCHERI", "STROZZI"), ("CASTELLAN", "PERUZZI"), ("CASTELLAN", "STROZZI"), ("GUADAGNI", "LAMBERTES"),
             ("GUADAGNI", "TORNABUON"), ("MEDICI", "RIDOLFI"), ("MEDICI", "SALVIATI"), ("MEDICI", "TORNABUON"),
             ("PAZZI", "SALVIATI"), ("PERUZZI", "STROZZI"), ("RIDOLFI", "STROZZI"), ("RIDOLFI", "TORNABUON")]


def _matrix_frame() -> pd.DataFrame:
    ties = {frozenset(pair) for pair in MARRIAGES}
    rows = [{"FAMILY": left, **{right.lower(): int(frozenset((left, right)) in ties) for right in FAMILIES}}
            for left in FAMILIES]
    return pd.DataFrame(rows)


def _by_node(result):
    return {row["node"]: row for row in result["nodes"]}


def _matrix_options(**extra):
    return {"input_form": "adjacency_matrix", "matrix_columns": [name.lower() for name in FAMILIES],
            "label_column": "FAMILY", **extra}


def test_centralities_match_the_published_florentine_values():
    result = network_centrality(_matrix_frame(), _matrix_options())
    nodes = _by_node(result)
    assert (result["n_nodes"], result["n_ties"], result["connected_components"], result["isolated_nodes"]) == (
        16, 20, 2, ["PUCCI"])
    medici, guadagni = nodes["MEDICI"], nodes["GUADAGNI"]
    assert (medici["degree"], medici["betweenness"], medici["sum_of_distances"]) == (6, 47.5, 25.0)
    assert guadagni["closeness"] == pytest.approx(1 / 30)
    assert guadagni["closeness_normalized"] == pytest.approx(14 / 30)
    assert guadagni["closeness_unreachable_at_n"] == pytest.approx(1 / (30 + 16))
    assert "Not connected" in result["closeness_note"]
    assert guadagni["betweenness"] == pytest.approx(23.1666667)
    assert medici["eigenvector"] == 1.0
    assert nodes["PUCCI"]["closeness"] is None and nodes["PUCCI"]["eigenvector"] == 0.0


def test_an_edge_list_gives_the_same_centralities_as_its_matrix():
    edges = pd.DataFrame(MARRIAGES, columns=["from", "to"])
    from_edges = _by_node(network_centrality(edges, {"input_form": "edge_list", "source_column": "from",
                                                     "target_column": "to"}))
    from_matrix = _by_node(network_centrality(_matrix_frame(), _matrix_options()))
    for name, row in from_edges.items():
        assert row["betweenness"] == pytest.approx(from_matrix[name]["betweenness"])
        assert row["degree"] == from_matrix[name]["degree"]
    assert "PUCCI" not in from_edges
    assert all(row["closeness_unreachable_at_n"] == row["closeness"] for row in from_edges.values())


def test_directed_ties_count_out_paths_and_in_and_out_degree():
    edges = pd.DataFrame({"from": ["a", "b"], "to": ["b", "c"]})
    nodes = _by_node(network_centrality(edges, {"input_form": "edge_list", "source_column": "from",
                                                "target_column": "to", "directed": True}))
    assert (nodes["a"]["out_degree"], nodes["a"]["in_degree"], nodes["a"]["sum_of_distances"]) == (1, 0, 3.0)
    assert nodes["b"]["betweenness"] == 1.0 and nodes["c"]["closeness"] is None
    assert "eigenvector" not in nodes["a"]


@pytest.mark.parametrize("change, message", [
    (lambda frame: frame.iloc[:-1], "an adjacency matrix is square"),
    (lambda frame: frame.assign(medici=2), "entries must be 0 or 1"),
    (lambda frame: frame.assign(acciaiuol=[1] + [0] * 15), "non-zero diagonal"),
])
def test_a_frame_that_is_not_a_binary_network_is_refused(change, message):
    with pytest.raises(NetworkInputError, match=message):
        network_centrality(change(_matrix_frame()), _matrix_options())


def test_an_asymmetric_matrix_must_be_declared_directed():
    frame = _matrix_frame()
    frame.loc[0, "albizzi"] = 1
    with pytest.raises(NetworkInputError, match="not symmetric; set directed true"):
        network_centrality(frame, _matrix_options())
    assert network_centrality(frame, _matrix_options(directed=True))["directed"] is True


def test_matrix_columns_out_of_row_order_are_refused_with_the_row_order_to_resend():
    import json
    import re

    columns = [name.lower() for name in FAMILIES]
    with pytest.raises(NetworkInputError, match="not in the order of the rows") as refused:
        network_centrality(_matrix_frame(), _matrix_options(matrix_columns=[columns[1], columns[0], *columns[2:]]))
    ordered = json.loads(re.search(r"matrix_columns=(\[.*?\])", str(refused.value)).group(1))
    assert ordered == columns
    assert network_centrality(_matrix_frame(), _matrix_options(matrix_columns=ordered)) == \
        network_centrality(_matrix_frame(), _matrix_options(matrix_columns=columns))


@pytest.mark.parametrize("directed", [False, True])
def test_labeled_matrix_uses_an_explicit_bijection_without_mutating_the_frame(directed):
    frame = pd.DataFrame({"row_key": [" EAST ", "West", "south"], "west": [1, 0, int(not directed)],
                          "south": [0, 1, 0], "east": [0, int(not directed), 0]})
    original = frame.copy()
    reference = network_centrality(frame, dict(input_form="adjacency_matrix", directed=directed,
                                                matrix_columns=["east", "west", "south"]))
    actual = network_centrality(frame, dict(input_form="labeled_matrix", directed=directed,
                                           label_column="row_key", matrix_columns=["west", "south", "east"]))
    assert actual == reference
    pd.testing.assert_frame_equal(frame, original)


@pytest.mark.parametrize("labels,columns", [
    (["a", "A"], ["a", "b"]), (["x", "b"], ["a", "b"]), (["a", "b"], ["b", "B"]),
    (["", "b"], [" ", "b"]), ([None, "b"], ["None", "b"]),
])
def test_labeled_matrix_rejects_ambiguous_or_missing_keys(labels, columns):
    frame = pd.DataFrame({"key": labels, columns[0]: [0, 1], columns[1]: [1, 0]})
    with pytest.raises(NetworkInputError, match="label|one-to-one"):
        network_centrality(frame, dict(input_form="labeled_matrix", matrix_columns=columns, label_column="key"))


def test_the_workflow_capability_reports_only_the_named_nodes_and_names_exact_spelling():
    from workbench.agent.workflow_capability_adapters import WorkflowCapabilityAdapterError
    from workbench.agent.workflow_capability_registry import workflow_capability_registry

    operation = workflow_capability_registry().require("network.centrality")
    request = {"operation_id": "network.centrality", "input_mode": "frame",
               "column_bindings": {"matrix_columns": [name.lower() for name in FAMILIES], "label_column": "FAMILY"},
               "options": {"input_form": "adjacency_matrix", "nodes": ["GUADAGNI"]}}
    _, execution = operation.execute_with_context(_matrix_frame(), request)
    assert [row["node"] for row in execution.payload["result"]["nodes"]] == ["GUADAGNI"]
    with pytest.raises(WorkflowCapabilityAdapterError, match="'guadagni' is 'GUADAGNI'"):
        operation.execute_with_context(_matrix_frame(), {**request, "options": {**request["options"], "nodes": ["guadagni"]}})
    with pytest.raises(WorkflowCapabilityAdapterError, match="source_column and target_column belong to input_form edge_list"):
        operation.validate_request({**request, "column_bindings": {**request["column_bindings"], "source_column": "x"}})


def test_rows_in_time_order_can_be_numbered_and_used_as_the_time_of_a_granger_test(tmp_path: Path):
    """QRData 222 and 239: a series with no time column, its rows already in time order."""
    from tests.test_data_column_cast import _source_project
    from workbench.agent.workflow import compile_workflow
    from workbench.agent.workflow_runtime import build_workflow_step_executor

    frame = pd.DataFrame({"cloud": [float((index * 7) % 11) for index in range(40)],
                          "pressure": [float((index * 3) % 13) for index in range(40)]})
    project, run_id, artifact_id = _source_project(tmp_path, frame)
    draft = compile_workflow(
        workflow_id="wf_row_order_time",
        target={"run_id": run_id, "node_ref": "stage:source", "artifact_id": artifact_id},
        preconditions={"context_fingerprint": "sha256:fixture"},
        steps=[
            {"step_id": "order", "operation_id": "data.row_index", "spec": {"output": "period"}},
            {"step_id": "granger", "operation_id": "time_series.granger", "depends_on": ["order"], "spec": {
                "input_mode": "frame", "source": {"from_step": "order", "output": "produced_dataset"},
                "column_bindings": {"time": "period", "cause": "cloud", "effect": "pressure"},
                "options": {"time_order": "declared_monotonic", "max_lag": 2}}},
        ],
        available_columns=list(frame.columns),
    )
    executor = build_workflow_step_executor(project, draft)
    results = {}
    for step in draft.steps:
        results[step.step_id] = executor(step, results)
    granger = results["granger"].payload["result"]
    assert (granger["status"], granger["n_observations"]) == ("completed", 40)
    assert [lag["lag"] for lag in granger["result"]["lags"]] == [1, 2]


def test_a_disconnected_network_names_each_nodes_unreachable_nodes_and_the_all_node_convention():
    """Fixed-panel rounds read closeness over reachable nodes for a question defining it over all other nodes."""
    result = network_centrality(_matrix_frame(), _matrix_options())
    nodes = _by_node(result)
    assert (nodes["GUADAGNI"]["unreachable_nodes"], nodes["GUADAGNI"]["unreachable_count"]) == (["PUCCI"], 1)
    assert nodes["PUCCI"]["unreachable_count"] == 15 and len(nodes["PUCCI"]["unreachable_nodes"]) == 10
    assert result["closeness_note"].startswith("Not connected. Summed over every other node, unreachable ones at distance n: closeness_unreachable_at_n.")
    connected = network_centrality(pd.DataFrame(MARRIAGES, columns=["from", "to"]),
                                   {"input_form": "edge_list", "source_column": "from", "target_column": "to"})
    assert "closeness_note" not in connected
    assert all("unreachable_nodes" not in row for row in connected["nodes"])
    assert result["conventions"]["closeness"][-1] == "closeness_unreachable_at_n"
    assert "conventions" not in connected



def test_the_capability_assumptions_name_the_convention_of_every_closeness_field():
    """An assumption saying unreachable nodes are left out of closeness contradicted closeness_unreachable_at_n."""
    from workbench.agent.workflow_capability_registry import workflow_capability_registry

    operation = workflow_capability_registry().require("network.centrality")
    request = {"operation_id": "network.centrality", "input_mode": "frame",
               "column_bindings": {"matrix_columns": [name.lower() for name in FAMILIES], "label_column": "FAMILY"},
               "options": {"input_form": "adjacency_matrix", "nodes": ["GUADAGNI"]}}
    payload = operation.execute_with_context(_matrix_frame(), request)[1].payload
    [reach] = [text for text in payload["assumptions"] if "reach" in text]
    fields = [name for name in payload["result"]["definitions"] if name.startswith("closeness")]
    assert fields and all(name in reach for name in fields)


def test_the_closeness_note_survives_the_shortest_string_a_result_view_keeps():
    """Panel qr55-ask-4684a355 (403): the results view cut the note before the field that sums over every node."""
    note = network_centrality(_matrix_frame(), _matrix_options())["closeness_note"]
    assert len(note) <= 240 and "closeness_unreachable_at_n" in note[:110]


def test_only_the_all_nodes_convention_is_defined_as_a_sum_over_all_other_nodes():
    """Exploratory round 638d5b25 (403): shown every convention, the Agent read "reachable other nodes" as "all"."""
    definitions = network_centrality(_matrix_frame(), _matrix_options())["definitions"]
    assert "to all other nodes" in definitions["closeness_unreachable_at_n"]
    assert "not a sum over all other nodes" in definitions["closeness"]

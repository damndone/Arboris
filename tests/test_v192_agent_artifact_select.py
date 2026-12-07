"""A long result list cut for room can be read item by item (exploratory QR55 qrdata.403)."""
from __future__ import annotations

import json
from pathlib import Path

from tests.test_agent_context_tools import (
    _inspect_artifact,
    _load_provider_type,
    _make_orchestrator,
    _write_completed_workflow_result,
    _write_project_run,
)
from workbench.agent.context_tools_support.result_selection import item_fields, select_items

FAMILIES = ["ACCIAIUOL", "ALBIZZI", "BARBADORI", "BISCHERI", "CASTELLAN", "GINORI", "GUADAGNI", "LAMBERTES",
            "MEDICI", "PAZZI", "PERUZZI", "PUCCI", "RIDOLFI", "SALVIATI", "STROZZI", "TORNABUON"]


def _node(index: int, name: str) -> dict:
    return {"node": name, "closeness": round(1 / (20 + index), 6), "closeness_normalized": 0.3 + index / 100,
            "betweenness": float(index), "betweenness_normalized": index / 105, "degree": index % 4,
            "eigenvector": 0.1 * (index % 7), "reachable_nodes": 14, "sum_of_distances": 20.0 + index,
            "closeness_unreachable_at_n": 0.02, "closeness_wasserman_faust": 0.3}


def _centrality_artifact() -> dict:
    return {"result": {"operation_id": "network.centrality", "source_columns": ["family"],
                       "result": {"directed": False, "n_nodes": 16, "isolated_nodes": ["PUCCI"],
                                  "nodes": [_node(index, name) for index, name in enumerate(FAMILIES)]}}}


def _read(tmp_path: Path, **extra):
    project_root = tmp_path / "project"
    _write_project_run(project_root)
    record_id, artifact_id = _write_completed_workflow_result(
        project_root, artifact_type="workflow_capability_result", artifact_id="centrality",
        artifact_payload=_centrality_artifact())
    orchestrator = _make_orchestrator(tmp_path, context_provider=_load_provider_type()(project_root))
    return _inspect_artifact(orchestrator, owner_run_id="run-a", op_node_id="model:ols_1", active_head_run_id="run-a",
                             operation_record_id=record_id, artifact_id=artifact_id, **extra)


def test_a_cut_list_says_how_to_read_the_omitted_items(tmp_path):
    result = _read(tmp_path)
    assert result.ok is True
    shown = json.dumps(result.output["artifact_evidence"]["result"])
    assert "TORNABUON" not in shown
    assert "items_omitted_for_room" in result.output["omitted_sections"]
    assert 'select {"field": "node", "values": ["<value>"]}' in result.output["selection"]["how_to_read_omitted_items"]


def test_select_reads_the_named_item_with_every_field(tmp_path):
    result = _read(tmp_path, select={"field": "node", "values": ["tornabuon", "GUADAGNI"]})
    assert result.ok is True
    nodes = result.output["artifact_evidence"]["result"]["nodes"]
    assert [node["node"] for node in nodes] == ["GUADAGNI", "TORNABUON"]
    assert nodes[1]["closeness"] == round(1 / 35, 6) and nodes[1]["sum_of_distances"] == 35.0
    assert "_omitted_item_count" not in json.dumps(nodes)
    assert result.output["artifact_evidence"]["result"]["n_nodes"] == 16
    assert result.output["selection"] == {"field": "node", "values": ["tornabuon", "GUADAGNI"], "matched": 2, "of": 16}


def test_select_with_a_field_no_item_has_names_the_fields_that_do(tmp_path):
    result = _read(tmp_path, select={"field": "family", "values": ["GUADAGNI"]})
    assert result.ok is False
    message = json.dumps(result.to_payload())
    assert "SELECT_FIELD_NOT_IN_RESULT" in message and '\\"node\\"' in message


def test_select_that_matches_nothing_reports_zero_of_the_list(tmp_path):
    result = _read(tmp_path, select={"field": "node", "values": ["NOBODY"]})
    assert result.ok is True
    assert result.output["artifact_evidence"]["result"]["nodes"] == []
    assert result.output["selection"]["matched"] == 0


def test_select_items_matches_numbers_and_text_but_not_booleans_as_numbers():
    rows = {"groups": [{"key": 1, "n": 3}, {"key": True, "n": 4}, {"key": "1", "n": 5}], "label": "x"}
    chosen, kept, of = select_items(rows, "key", [1])
    assert (chosen["groups"], kept, of) == ([{"key": 1, "n": 3}], 1, 3)
    assert chosen["label"] == "x"
    assert select_items({"a": [1, 2]}, "key", ["x"]) == ({"a": [1, 2]}, 0, 0)


def test_item_fields_prefers_the_longest_list():
    assert item_fields({"short": [{"term": "a"}, {"term": "b"}], "long": [{"node": "x", "v": 1}] * 3}) == ["node", "term"]
    assert item_fields({"x": 1}) == []


def test_select_on_a_result_without_a_list_says_to_read_it_without_select(tmp_path):
    """The refusal named no possible next call when the result had no list at all ("Fields that name its
    items: []"), so the only repair is to read the same result without select."""

    project_root = tmp_path / "project"
    _write_project_run(project_root)
    record_id, artifact_id = _write_completed_workflow_result(
        project_root, artifact_type="workflow_capability_result", artifact_id="summary",
        artifact_payload={"result": {"operation_id": "statistical.explore",
                                     "result": {"n_observations": 80, "mean": 3.25}}})
    orchestrator = _make_orchestrator(tmp_path, context_provider=_load_provider_type()(project_root))
    result = _inspect_artifact(
        orchestrator, owner_run_id="run-a", op_node_id="model:ols_1", active_head_run_id="run-a",
        operation_record_id=record_id, artifact_id=artifact_id, select={"field": "node", "values": ["x"]})
    message = json.dumps(result.to_payload())
    assert result.ok is False
    assert "SELECT_FIELD_NOT_IN_RESULT" in message and "without select" in message

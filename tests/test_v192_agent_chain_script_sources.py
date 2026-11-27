"""A script approval binds the result packet named by the model graph."""
import hashlib
import json

from tests.test_agent_plan_preflight import _execute_tool, fixture
from workbench.graph_model import Node, NodeKind
from workbench.graph_store import GraphStore


def test_script_proposal_uses_registered_mixed_model_packet(fixture):
    run_id = fixture.run_id
    run = fixture.project_root / "runs" / run_id
    target = "model:linear_mixed_effects_1"
    packet_id = "linear_mixed_effects_1.result"
    packet_path = "model_results/lmm.json"
    packet = run / packet_path
    packet.parent.mkdir(exist_ok=True)
    packet.write_bytes(b"{}")
    graph_store = GraphStore(run.parent)
    graph = graph_store.read(run_id)
    graph.nodes[target] = Node(
        id=target, kind=NodeKind.MODEL, display_label="Mixed model", created_at="2026-11-27T00:00:00Z",
        parent_stage_id=None, branch_id="main", payload_ref=packet_path,
    )
    graph_store.write(graph)
    index_path = run / "artifacts_index.json"
    index = json.loads(index_path.read_text())
    index["artifacts"].append({"artifact_id": packet_id, "artifact_type": "model_result_packet",
                               "path": packet_path, "sha256": hashlib.sha256(packet.read_bytes()).hexdigest()})
    index_path.write_text(json.dumps(index))

    result = _execute_tool(fixture, "export_analysis_script", {"run_id": run_id, "target": target, "language": "r"})
    assert result.ok, result
    assert result.output["requires_confirmation"]
    proposal = result.output["proposal"]
    assert proposal["target"]["artifact_id"] == packet_id
    assert proposal["target"]["node_ref"] == target
    assert not (run / "exports").exists()


def test_script_proposal_refuses_dataset_as_postestimation(fixture):
    result = _execute_tool(fixture, "export_analysis_script", {
        "run_id": fixture.run_id, "target": f"artifact:{fixture.artifact_id}", "language": "r",
    })
    assert not result.ok
    assert "EXPORT_SOURCE_UNAVAILABLE" in str(result.error_details)

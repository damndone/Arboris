import asyncio
import hashlib
import json
from pathlib import Path

import pytest

from workbench.agent.context_tools import NodeOperationContextProvider
from workbench.agent.request_projection import summarize_guarded
from workbench.agent.tools import ToolRegistry
from workbench.econometrics.did_inference import did_covariance_fields
from workbench.lineage.card_preview import build_card_previews
from workbench.orchestrator import run_workflow
from workbench.projects import create_project


PANEL = Path(__file__).resolve().parents[1] / "examples/datasets/cs_did_staggered.csv"


def coefficient_read(root, run_ids):
    registry = ToolRegistry()
    tool_id = "inspect_project_model_coefficients"
    registry.register(next(t for t in NodeOperationContextProvider(root).global_tool_definitions(session_id="main")
                           if t.tool_id == tool_id))
    result = asyncio.run(registry.execute({"tool_call_id": "compare", "tool_id": tool_id,
                                           "arguments": {"run_ids": run_ids, "terms": ["ATT"]}}, session_id="main"))
    assert result.ok, result.error_details
    message = {"role": "tool", "name": tool_id, "content": json.dumps(result.to_payload())}
    guarded = summarize_guarded(message, "tool-result:compare", tool_id=tool_id)
    return json.loads(guarded["content"])["output"]["models"]


def test_two_staggered_fits_keep_their_own_inference_in_the_agent_request(tmp_path):
    root = create_project(tmp_path, "panel").root
    ids = []
    for family in ("cs_did", "sa_did"):
        run = run_workflow(root, [PANEL], mode="auto", model_type=family, y="outcome", x=[],
                           entity_col="state", time_col="year", did_mode="cohort",
                           did_cohort_col="first_treated_year", cs_cluster_var="state")
        run_dir = root / "runs" / run["run_id"]
        model_id = f"{family}_1"
        stored = json.loads((run_dir / "model_results" / f"{model_id}.json").read_bytes())
        assert stored["covariance_evidence"]["cluster_count"] == 12
        graph = json.loads((run_dir / "graph.json").read_bytes())
        node = f"model:{model_id}"
        card = build_card_previews(run_dir, graph, run, {}, [node])[node]
        assert any("Clustered influence function (state)" in line for line in card["lines"])
        ids.append(run["run_id"])
    rows = coefficient_read(root, ids)
    for model, expected in zip(rows, ([-6, -5, 5, 6], [-7, -6, 3]), strict=True):
        assert model["covariance"] == "clustered"
        assert model["inference"]["cluster_variable"] == "state"
        assert model["inference"]["cluster_count"] == 12
        support, = model["coefficient_inference"]["warnings"]
        assert support == {"code": "DID_DYNAMIC_THIN_SUPPORT", "event_times": expected,
                           "cohorts_per_event_time": 1, "event_times_omitted": 0}


@pytest.mark.parametrize("metadata", [{}, {"cluster_level": "entity", "n_clusters": True},
                                     {"cluster_level": "entity", "n_clusters": 1},
                                     {"cluster_level": "region", "cluster_var": "state", "n_clusters": 4}])
def test_missing_or_conflicting_cluster_receipts_do_not_establish_adjustment(metadata):
    assert did_covariance_fields(metadata, "state") == {}


def test_extra_cluster_level_is_distinct_from_entity():
    fields = did_covariance_fields({"cluster_level": "region", "cluster_var": "region",
                                    "n_clusters": 4, "n_units": 12}, "state")
    assert "covariance" not in fields
    assert fields["covariance_estimator"] == "Clustered influence function (region)"
    assert fields["covariance_evidence"]["covariance"] == "clustered"
    assert fields["covariance_evidence"]["cluster_variable"] == "region"
    assert fields["covariance_evidence"]["cluster_entity"] is False

def test_legacy_diagnostic_must_be_registered_and_match_the_saved_att(tmp_path):
    from workbench.agent.context_tools_support.did_inference import with_saved_did_covariance

    family = "cs_did"
    result = {"model_type": family, "model_id": "cs_did_1", "coefficients": {"ATT": {"estimate": 2.0, "std_error": 0.2}}}
    (tmp_path / "run_inputs.json").write_text(json.dumps({"form": {"entity_col": "state", "model_type": family}}))
    diagnostic = {"available": True, "metadata": {"cluster_level": "entity", "cluster_var": None, "n_clusters": 12},
                  "aggregations": {"simple": {"overall": 2.0, "overall_se": 0.2}}}
    path = tmp_path / "cs_did.json"
    path.write_text(json.dumps(diagnostic))
    assert "covariance" not in with_saved_did_covariance(tmp_path, result)
    entry = {"artifact_id": family, "artifact_type": "model_diagnostic", "path": path.name,
             "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "inputs": ["cleaned_dataset"]}
    (tmp_path / "artifacts_index.json").write_text(json.dumps({"artifacts": [entry]}))
    assert with_saved_did_covariance(tmp_path, result)["covariance_evidence"]["cluster_variable"] == "state"
    mismatched = {**result, "coefficients": {"ATT": {"estimate": 4.0, "std_error": 0.2}}}
    assert "covariance" not in with_saved_did_covariance(tmp_path, mismatched)
    assert "covariance_evidence" not in with_saved_did_covariance(tmp_path, mismatched)
    path.write_text(json.dumps({**diagnostic, "metadata": {}}))
    assert "covariance_evidence" not in with_saved_did_covariance(tmp_path, result)
    assert "covariance" not in with_saved_did_covariance(tmp_path, result)

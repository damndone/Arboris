"""Group-time effect estimators disclose their clustering, thin support and pre-period evidence to every reader."""
import asyncio
import hashlib
import json
from pathlib import Path

import pytest

from workbench.agent.completion import evaluate
from workbench.agent.completion_profiles import native_findings
from workbench.agent.context_tools import NodeOperationContextProvider
from workbench.agent.tools import ToolRegistry
from workbench.lineage.card_preview import build_card_previews
from workbench.orchestrator import run_workflow
from workbench.projects import create_project
from workbench.services.effect_evidence import effect_diagnostics, grouping_evidence, recorded_warnings
from workbench.services.results_service import read_model_results

PANEL = Path(__file__).resolve().parents[1] / "examples/datasets/cs_did_staggered.csv"
FAMILIES = ("cs_did", "sa_did")


def _fit(root, family, **options):
    run = run_workflow(root, [PANEL], mode="auto", model_type=family, y="outcome", x=[], entity_col="state",
                       time_col="year", did_mode="cohort", did_cohort_col="first_treated_year", **options)
    return root / "runs" / run["run_id"]


@pytest.fixture(scope="module")
def fits(tmp_path_factory):
    root = create_project(tmp_path_factory.mktemp("effects"), "effects").root
    return root, {"cs_did": _fit(root, "cs_did", cs_cluster_var="state"), "sa_did": _fit(root, "sa_did")}


@pytest.mark.parametrize("family", FAMILIES)
def test_every_reader_sees_the_clustering_the_fit_used(fits, family):
    root, runs = fits
    run = runs[family]
    path = run / "model_results" / f"{family}_1.json"
    before = path.read_bytes()
    result, = read_model_results(run)
    assert result["covariance_evidence"] == {
        "covariance": "clustered", "covariance_method": "influence_function",
        "covariance_estimator": "Clustered influence function (state)",
        "cluster_variable": "state", "cluster_count": 12, "cluster_entity": True, "confidence_level": 0.95}
    assert (result["y_column"], result["entity_col"], result["time_col"]) == ("outcome", "state", "year")

    graph = json.loads((run / "graph.json").read_bytes())
    manifest = json.loads((run / "run_manifest.json").read_bytes())
    node = f"model:{family}_1"
    lines = build_card_previews(run, graph, manifest, {}, [node])[node]["lines"]
    assert any("y=outcome" in line for line in lines)
    assert "Covariance: Clustered influence function (state)" in lines

    name = "inspect_project_model_coefficients"
    registry = ToolRegistry()
    registry.register(next(tool for tool in NodeOperationContextProvider(root).global_tool_definitions(session_id="main")
                           if tool.tool_id == name))
    reply = asyncio.run(registry.execute({"tool_call_id": "read", "tool_id": name,
                                          "arguments": {"run_ids": [run.name], "terms": ["ATT"]}}, session_id="main"))
    model, = reply.output["models"]
    assert model["covariance_details"]["cluster_variable"] == "state"
    assert model["covariance_details"]["cluster_count"] == 12
    assert any("supported by a single cohort" in warning for warning in model["warnings"])
    assert path.read_bytes() == before
    assert "covariance_evidence" not in json.loads(before)


def test_a_changed_effect_document_discloses_nothing(tmp_path):
    root = create_project(tmp_path, "changed").root
    run = _fit(root, "sa_did")
    document = run / "sa_did.json"
    document.write_bytes(document.read_bytes().replace(b'"n_clusters": 12', b'"n_clusters": 11'))
    result, = read_model_results(run)
    assert "covariance_evidence" not in result


@pytest.mark.parametrize("metadata, expected", [
    ({"cluster_level": "region", "cluster_var": "region", "n_clusters": 5}, ("region", False)),
    ({"cluster_level": "entity", "cluster_var": None, "n_clusters": 5}, ("state", True)),
    ({"cluster_level": "entity", "cluster_var": "entity", "n_clusters": 5}, ("entity", False)),
    ({"cluster_level": "entity", "cluster_var": "region", "n_clusters": 5}, None),
    ({"cluster_level": "region", "cluster_var": "region", "n_clusters": 1}, None),
    ({}, None),
])
def test_grouping_is_reported_only_from_an_unambiguous_receipt(metadata, expected):
    evidence = grouping_evidence({"metadata": metadata}, "state")
    assert (evidence and (evidence["cluster_variable"], evidence["cluster_entity"])) == expected


def _document(bands, *, clusters=12, times=(-2.0, -1.0, 0.0), errors=(0.1, 0.1, 0.1), **diagnostics):
    return {"available": True, "metadata": {"n_units": 12, "n_clusters": clusters}, "diagnostics": diagnostics,
            "aggregations": {"simple": {"overall": 1.0, "overall_se": 0.2},
                             "dynamic": {"event_time": list(times), "se": list(errors), "uniform_band": bands}}}


@pytest.mark.parametrize("document, findings", [
    (_document([[-1, 1], [-1, 1], [2, 3]]), []),
    (_document([[0.1, 1], [-1, 1], [2, 3]]), ["did:diagnostics:pretrends_rejected_requires_revision"]),
    (_document([[-1, 1], [0, 0], [2, 3]], errors=(0.0, 0.0, 0.1)), ["did:diagnostics:pretrends_unavailable"]),
    (_document([[-1, 1], [-1, 1], [2, 3]], clusters=6), ["did:diagnostics:few_clusters_inference_unverified"]),
    (_document([[-1, 1], [-1, 1], [2, 3]], omitted_cells=[{"g": 5, "t": 3}]),
     ["did:diagnostics:pretrends_partly_unidentified"]),
    (_document([[-1, 1], [-1, 1], [2, 3]], omitted_cells=[{"g": 5, "t": 7}]), []),
])
def test_design_gaps_come_from_the_saved_event_study(document, findings):
    model = {"model_id": "cs_did_1", "model_type": "cs_did", "nobs": 12,
             "coefficients": {"ATT": {"estimate": 1.0, "std_error": 0.2}}}
    assert native_findings("did", [effect_diagnostics(document, model)]) == findings
    assert effect_diagnostics(document, {**model, "nobs": 11}) is None


def test_warnings_are_bounded_and_count_what_was_left_out():
    shown = recorded_warnings({"warnings": ["a" * 999, {"code": "C", "message": "m", "detail": 1}, 3, *["w"] * 20]})
    assert len(shown["warnings"]) == 16 and shown["warnings_omitted"] == 6
    assert len(shown["warnings"][0]) == 240 and shown["warnings"][1] == {"code": "C", "message": "m"}
    assert recorded_warnings({"warnings": []}) == {}


@pytest.mark.parametrize("primary, comparison", [("cs_did", "sa_did"), ("sa_did", "cs_did")])
def test_an_approved_group_time_fit_can_satisfy_the_did_delivery_check(fits, primary, comparison):
    root, runs = fits
    main = runs[primary]
    source = next(item for item in json.loads((main / "artifacts_index.json").read_bytes())["artifacts"]
                  if item["artifact_id"] == "cleaned_dataset")
    contract = {"playbooks": ["did"], "source": {"run_id": main.name, "artifact_id": "cleaned_dataset",
                "sha256": hashlib.sha256((main / source["path"]).read_bytes()).hexdigest()}}
    ref = {"run_id": main.name, "artifact_id": f"{primary}_1"}
    evidence = {"models": [ref], "diagnostics": [{"run_id": main.name, "artifact_id": primary}],
                "sensitivity": [{"run_id": runs[comparison].name, "artifact_id": f"{comparison}_1"}]}
    checked = evaluate(root, contract, evidence)
    assert not [item for item in checked["missing"] if item.startswith("did:")], checked["missing"]
    without = evaluate(root, contract, {**evidence, "diagnostics": []})
    assert "did:diagnostics:computed_and_model_bound" in without["missing"]
    alone = evaluate(root, contract, {**evidence, "sensitivity": [ref]})
    assert "did:sensitivity:distinct_point_estimation" in alone["missing"]

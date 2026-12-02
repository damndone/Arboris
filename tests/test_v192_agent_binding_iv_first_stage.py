"""A confirmed first-stage request publishes a readable supplement to the original fit."""
from workbench.agent.workflow import compile_workflow, execute_workflow
from workbench.agent.workflow_runtime_parts.projection import collect_post_estimation_results
from tests.test_agent_completion_iv import build_products


def test_first_stage_workflow_returns_saved_evidence_for_the_model(tmp_path):
    project, contract, _ = build_products(tmp_path / "first-stage-workflow")
    source = contract["source"]
    draft = compile_workflow(
        workflow_id="read-first-stage",
        target={"run_id": source["run_id"], "node_ref": "stage:cleaned", "artifact_id": source["artifact_id"]},
        preconditions={"source_artifact_fingerprint": source["sha256"], "context_fingerprint": "first-stage-test"},
        steps=[{"step_id": "stage", "operation_id": "iv.first_stage",
                "spec": {"model_ref": "iv_2sls_1", "model_run_id": source["run_id"]}}],
    )
    state = execute_workflow(project, draft)
    assert state.status == "completed", state.to_dict()
    [artifact_id] = state.steps["stage"].artifact_ids
    [entry] = [entry for entry in collect_post_estimation_results(project, source["run_id"])
               if entry["artifact_id"] == artifact_id]
    assert entry["operation_id"] == "iv.first_stage"
    result = entry["result"]
    assert result["source"] == source
    assert result["model_id"] == "iv_2sls_1"
    [equation] = result["equations"]
    assert equation["dependent"] == "education"
    assert equation["coefficients"][-1]["term"] == "near_college"
    assert equation["excluded_instruments_test"]["test"] == "wald_chi2"
    assert result["strength_certified"] is False
    assert execute_workflow(project, draft).to_dict() == state.to_dict()


def test_first_stage_manual_confirmation_binds_the_saved_owner(tmp_path):
    from fastapi.testclient import TestClient
    from workbench.app import app

    project, contract, evidence = build_products(tmp_path / "manual")
    source = contract["source"]
    run = source["run_id"]
    target = {"kind": "dataset_node", "node_id": "stage:cleaned",
              "artifact_id": source["artifact_id"], "run_id": run}
    client = TestClient(app, base_url="http://127.0.0.1")
    params = {"project_root": str(project)}
    for request_id, owner in [("foreign", evidence["sensitivity"][0]["run_id"]), ("original", run)]:
        step = {"step_id": "stage", "operation_id": "iv.first_stage",
                "spec": {"model_ref": "model:iv_2sls_1", "model_run_id": owner}}
        preview = client.post("/operations/run", params=params, json={
            "request_id": request_id, "mode": "preview", "target": target, "steps": [step]})
        assert preview.status_code == 200, preview.text
        assert not collect_post_estimation_results(project, run)
        confirm = {key: preview.json()[key] for key in ("request_id", "preview_id", "fingerprint")}
        response = client.post("/operations/run", params=params, json={"mode": "confirm", **confirm})
        assert response.status_code == 200, response.text
        receipt = response.json()
        if owner != run:
            assert receipt["status"] == "failed", receipt
            assert not collect_post_estimation_results(project, run)
            continue
        assert receipt["status"] == "completed", receipt
        [ref] = receipt["steps"][0]["artifact_refs"]
        detail = client.get(f"/runs/{run}", params=params)
        assert detail.status_code == 200, detail.text
        [entry] = detail.json()["post_estimation_results"]
        assert ref == {"run_id": run, "artifact_id": entry["artifact_id"]}
        assert entry["result"]["model_run_id"] == run
        assert entry["result"]["covariance"] == "HC0"
        assert client.post("/operations/run", params=params, json={"mode": "confirm", **confirm}).json() == receipt

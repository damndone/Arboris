"""An IV coefficient inspection carries the producer's calibrated diagnostic identity."""
import hashlib
import json

import pytest

from tests.test_agent_plan_preflight import fixture
from workbench.agent.contract_help import workflow_input_detail
from workbench.agent.workflow_contracts import workflow_step_vocabulary

from tests.test_agent_context_tools import _write_project_run
from tests.test_v192_agent_request_projection import append_result, setup
from workbench.agent.context_tools import InspectResultSummaryRequest, NodeOperationContextProvider
from workbench.canonical import sha256_canonical
from workbench.egress import EgressPolicy, save_policy


def selected_iv(project, *, corrupt=False):
    _write_project_run(project)
    root = project / "runs/run-a"
    model_path = root / "model_results/ols_1.json"
    model = {**json.loads(model_path.read_text()), "model_type": "iv_2sls"}
    entries = []

    def register(key, kind, path, value, inputs):
        path.write_text(json.dumps(value, indent=2))
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        entries.append(dict(artifact_id=key, artifact_type=kind, path=str(path.relative_to(root)),
                            inputs=inputs, sha256=digest))
        return digest

    register("ols_1", "model_result", model_path, model, ["cleaned_dataset"])
    weak = dict(test="wald_chi2", covariance="robust", first_stage_statistic=205.62096537495765,
                reference_distribution="chi2(1)", first_stage_f=None, threshold=None,
                caution_threshold=None, verdict="unassessed", strength_certified=False)
    diag = dict(identification="just", weak_instruments={**weak, "private_rows": [332954]},
                overidentification={"applicable": False, "verdict": "Not applicable (just-identified)."})
    path = root / "iv_diagnostics.json"
    digest = register("iv_diagnostics", "model_diagnostic", path, diag, ["cleaned_dataset"])
    packet = dict(contract="analysis-completion.evidence.v2", status="complete", model_id="ols_1",
                  model_type="iv_2sls", model_payload_sha256=sha256_canonical(model),
                  diagnostic_artifact_ids=["iv_diagnostics"], diagnostic_artifact_sha256={"iv_diagnostics": digest})
    register("ols_1.completion", "analysis_completion_evidence", root / "model_results/ols_1.completion.json",
             packet, ["ols_1", "iv_diagnostics"])
    (root / "artifacts_index.json").write_text(json.dumps({"artifacts": entries}))
    if corrupt:
        path.write_text(path.read_text() + " ")
    result = NodeOperationContextProvider(project).inspect_result_summary(InspectResultSummaryRequest(
        request_id="iv", owner_run_id="run-a", active_head_run_id="run-a", op_node_id="model:ols_1"))
    return result, weak, digest


@pytest.mark.parametrize("corrupt", [False, True])
def test_iv_result_keeps_reference_and_null_thresholds_through_wire(tmp_path, monkeypatch, corrupt):
    repo, _, ask = setup(tmp_path, monkeypatch)
    result, weak, digest = selected_iv(tmp_path / "analysis", corrupt=corrupt)
    iv = result["result_summary"]["iv_diagnostics"]
    if corrupt:
        assert iv["status"] == "unavailable" and "weak_instruments" not in iv
    else:
        assert iv["weak_instruments"] == weak
        assert iv["identification"] == "just" and iv["overidentification"]["applicable"] is False
        assert iv["source"] == dict(artifact_id="iv_diagnostics", model_id="ols_1", run_id="run-a", sha256=digest)
    result["result_summary"]["checks"] = [{"status": "caution", "summary": "large" * 1200}]
    append_result(repo, "chain", "inspect_result_summary", "iv-read", result)

    def wire():
        return next(m["content"] for m in ask("Read the fit.")["messages"] if m.get("tool_call_id") == "iv-read")

    assert json.loads(wire())["output"]["result_summary"]["iv_diagnostics"] == iv
    save_policy(tmp_path, EgressPolicy(providers={"nvidia": frozenset({"metadata"})}))
    assert "205.620965" not in wire()


def test_authorized_project_coefficient_lookup_also_delivers_iv_diagnostic(tmp_path, monkeypatch):
    from workbench.agent.context_tools import InspectProjectModelCoefficientsRequest
    repo, _, ask = setup(tmp_path, monkeypatch)
    project = tmp_path / "analysis"
    result, weak, _ = selected_iv(project)
    output = NodeOperationContextProvider(project).inspect_project_model_coefficients(
        InspectProjectModelCoefficientsRequest(run_ids=("run-a",), terms=("x",)))
    assert output["models"][0]["iv_diagnostics"] == result["result_summary"]["iv_diagnostics"]
    output["omitted_sections"] = ["unused " * 1500]
    append_result(repo, "chain", "inspect_project_model_coefficients", "coef", output)
    msg = next(m["content"] for m in ask("Read the coefficients.")["messages"] if m.get("tool_call_id") == "coef")
    assert json.loads(msg)["output"]["models"][0]["iv_diagnostics"]["weak_instruments"] == weak


def test_inspected_workflow_address_and_iv_fields_reach_next_request(tmp_path, monkeypatch):
    from workbench.agent.context_tools_support.node_tools import _step_vocabulary_view

    repo, _, ask = setup(tmp_path, monkeypatch)
    node = "model:ols_1"
    vocabulary = workflow_step_vocabulary()
    selected = _step_vocabulary_view(vocabulary, ("model.genesis",))
    pins = dict(active_head_run_id="head", context_version="node-operation-context/v1",
                context_fingerprint="nocv1:example", owner_resolution="active_head_contains_node")
    output = {**pins, "operation": {"operation_id": "operation.multi_step", "operation_version": "v1"},
              "op_node_id": node, "node": {"id": node, "kind": "model"}, "owner_run_id": "owner",
              "contract": {"op_type": "operation.multi_step",
                           "step_vocabulary": selected}}
    append_result(repo, "chain", "inspect_operation_contract", "contract", output)
    msg = next(m["content"] for m in ask("Prepare this 2SLS model.", answered=False)["messages"] if m.get("tool_call_id") == "contract")
    result = json.loads(msg)["output"]
    assert "clustered" not in result["contract"]["step_vocabulary"]["covariance_by_family"]["iv_2sls"]
    assert result["proposal_fields"]["inspected_address"] == {
        "target": {"node_ref": node, "run_id": "owner"}, "preconditions": pins}
    shape = result["proposal_fields"]["iv_workflow_fields"]
    assert shape["changes.steps[].spec.iv_endog"] == "array of column names"
    assert shape["changes.steps[].spec.iv_instruments"] == "array of column names"
    assert "changes.steps[].spec.branches[].predictors" in shape


def test_original_iv_type_error_pinpoints_branch_and_destination():
    args = {"operation_id": "operation.multi_step", "changes": {"steps": [
        {"operation_id": "model.genesis", "spec": {"model_family": "iv_2sls", "branches": [
            {"iv_endog": "education"}]}}]}}
    detail = workflow_input_detail("model.genesis field iv_endog must be a list", args)
    assert detail["path"] == "arguments.changes.steps[0].spec.branches[0].iv_endog"
    assert detail["actual_type"] == "string" and detail["expected_type"] == "array"
    assert "arguments.changes.steps[0].spec.iv_endog" in detail["message"]


def test_first_typed_iv_card_executes_only_on_public_confirmation(fixture):
    from fastapi.testclient import TestClient
    from tests.test_agent_plan_preflight import SESSION, _arguments, _execute_tool
    from workbench.app import app

    fixture.orchestrator.execution_policy = "proposal_only"
    step = {"step_id": "fit", "operation_id": "model.genesis", "spec": {
        "model_family": "iv_2sls", "iv_endog": ["entity"], "iv_instruments": ["instrument"],
        "estimation_engine": "reference",
        "branches": [{"branch_id": "primary", "outcome": "wage", "predictors": ["event"], "covariance": "robust"}]}}
    args = _arguments(fixture, [step])
    args["target"].pop("artifact_id")
    result = _execute_tool(fixture, "run_operation", args)
    assert result.ok and result.output["requires_confirmation"], result
    proposal = result.output["proposal"]
    assert not fixture.orchestrator.operation_store.list_records()
    with TestClient(app) as client:
        response = client.post(f"/agent/sessions/{SESSION}/proposals/{proposal['proposal_id']}/confirm",
                               params={"project_root": str(fixture.project_root)},
                               json={"revision": proposal["revision"], "fingerprint": proposal["fingerprint"],
                                     "active_head_run_id": fixture.run_id})
    assert response.status_code == 200, response.text
    parent, = [r for r in fixture.orchestrator.operation_store.list_records() if r.proposal_id == proposal["proposal_id"]]
    assert parent.status == "completed", parent.error

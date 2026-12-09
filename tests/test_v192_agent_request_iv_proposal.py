"""The model sees a directly usable IV card shape at its guarded inspection address."""
import json

from tests.test_agent_plan_preflight import fixture
from tests.test_v192_agent_request_projection import append_result, setup
from workbench.agent.contract_help import workflow_input_detail
from workbench.agent.workflow_contracts import workflow_step_vocabulary


def test_inspected_workflow_address_and_iv_fields_reach_next_request(tmp_path, monkeypatch):
    repo, _, ask = setup(tmp_path, monkeypatch)
    node = "model:ols_1"
    vocabulary = workflow_step_vocabulary()
    genesis = vocabulary["step_operations"]["model.genesis"]
    pins = dict(active_head_run_id="head", context_version="node-operation-context/v1",
                context_fingerprint="nocv1:example", owner_resolution="active_head_contains_node")
    output = {**pins, "operation": {"operation_id": "operation.multi_step", "operation_version": "v1"},
              "op_node_id": node, "node": {"id": node, "kind": "model"}, "owner_run_id": "owner",
              "contract": {"op_type": "operation.multi_step",
                           "step_vocabulary": {"step_operations": {"model.genesis": genesis}}}}
    append_result(repo, "chain", "inspect_operation_contract", "contract", output)
    msg = next(m["content"] for m in ask("Prepare this 2SLS model.", answered=False)["messages"] if m.get("tool_call_id") == "contract")
    result = json.loads(msg)["output"]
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

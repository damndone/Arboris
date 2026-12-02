"""Registered first-stage coefficients survive the public reader's depth and item limits."""
import json

from tests.test_agent_completion_iv import products
from workbench.agent.context_tools_support.summaries_public import _public_operation_artifact_result


def test_first_stage_coefficients_and_joint_wald_are_bounded_and_typed():
    row = {"term": "z", "role": "excluded_instrument", "estimate": 1.25, "std_error": 0.09}
    test = {"test": "wald_chi2", "reference_distribution": "chi2(1)", "df": 1,
            "statistic": 192.9, "p_value": 0.0, "status": "available"}
    result = {"contract": "iv-first-stage.evidence.v1", "nobs": 1500, "covariance": "HC0",
              "strength_certified": False, "equations": [
                  {"dependent": "schooling", "coefficients": [{**row, "raw_rows": ["PRIVATE"]}] * 150,
                   "excluded_instruments_test": {**test, "data": "PRIVATE"}}] * 100}
    view, omitted = _public_operation_artifact_result("post_estimation", {"result": result})
    eq = view["equations"][0]
    assert eq["coefficients"][0] == row
    assert eq["excluded_instruments_test"] == test
    assert len(eq["coefficients"]) + eq["coefficients_omitted"] == 150
    assert len(view["equations"]) + view["equations_omitted"] == 100
    assert not view["strength_certified"] and "raw_rows" in omitted
    assert "PRIVATE" not in json.dumps(view) and len(json.dumps(view)) < 7500


def test_first_stage_receipt_keeps_unavailable_wald_and_follows_egress(tmp_path, monkeypatch):
    from tests.test_v192_agent_request_projection import append_result, setup
    from workbench.egress import EgressPolicy, save_policy

    repo, _, ask = setup(tmp_path, monkeypatch)
    result = {"contract": "iv-first-stage.evidence.v1", "strength_certified": False,
              "equations": [{"dependent": "schooling", "coefficients": [
                  {"term": "z", "role": "excluded_instrument", "estimate": 1.25, "std_error": 0.0}],
                  "excluded_instruments_test": {"test": "wald_chi2", "reference_distribution": "chi2(1)",
                                                "df": 1, "statistic": None, "p_value": None, "status": "unavailable"}}]}
    view, omitted = _public_operation_artifact_result("post_estimation", {"result": result})
    append_result(repo, "chain", "inspect_operation_artifact", "table", {
        "artifact_evidence": {"available": True, "result": view, "evidence_ref": {"artifact_id": "table"}},
        "omitted_sections": omitted, "detail": "long" * 1900})

    def read():
        return next(m["content"] for m in ask("Read the table.")["messages"] if m.get("tool_call_id") == "table")

    equation, = json.loads(read())["output"]["artifact_evidence"]["result"]["equations"]
    assert equation["excluded_instruments_test"] == result["equations"][0]["excluded_instruments_test"]
    assert equation["coefficients"][0]["estimate"] == 1.25
    save_policy(tmp_path, EgressPolicy(providers={"nvidia": frozenset({"metadata"})}))
    assert "1.25" not in read()

def test_completed_robust_iv_discovers_only_registered_table_workflow(products, monkeypatch):
    from workbench.agent.context_tools import InspectProjectModelCoefficientsRequest, NodeOperationContextProvider
    from workbench.agent import workflow_contracts

    project, contract, evidence = products
    run = contract["source"]["run_id"]
    model = evidence["models"][0]["artifact_id"]
    request = InspectProjectModelCoefficientsRequest(run_ids=(run,), terms=("education",))
    provider = NodeOperationContextProvider(project)

    def read():
        return provider.inspect_project_model_coefficients(request)["models"][0]["iv_diagnostics"]

    assert read()["first_stage_table_request"]["step"] == {
        "operation_id": "iv.first_stage", "spec": {"model_ref": model, "model_run_id": run}}
    others = dict(workflow_contracts.WORKFLOW_STEP_SPEC_CONTRACTS)
    others.pop("iv.first_stage")
    monkeypatch.setattr(workflow_contracts, "WORKFLOW_STEP_SPEC_CONTRACTS", others)
    assert "first_stage_table_request" not in read()

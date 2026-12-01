"""An IV coefficient inspection carries the producer's calibrated diagnostic identity."""
import hashlib
import json

import pytest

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

"""The first request names the project result reader and a paired receipt retains both sample sizes."""
import json

from tests.test_v192_agent_request_projection import append_result, offered, setup


def test_first_request_names_paired_saved_fit_reader_and_keeps_nobs(tmp_path, monkeypatch):
    repo, _, ask = setup(tmp_path, monkeypatch)
    body = ask("Compare education in the two saved models.")
    desc = offered(body)["inspect_project_model_coefficients"]["description"]
    assert "Compare saved run_ids[]" in desc and "IV diagnostics" in desc
    assert "HTML" in body["messages"][0]["content"]
    models = [dict(run_id=f"r-{family}", model_id=family, model_type=family, nobs=1500,
                   coefficients=[dict(term="education", estimate=effect)],
                   evidence_ref={"run_id": f"r-{family}", "artifact_id": family})
              for family, effect in (("ols", 0.141), ("iv_2sls", 0.090))]
    append_result(repo, "chain", "inspect_project_model_coefficients", "fits", {
        "models": models, "omitted_sections": ["excluded" * 1000]})
    receipt = next(m["content"] for m in ask("Read the pair.")["messages"] if m.get("tool_call_id") == "fits")
    assert json.loads(receipt)["output"]["models"] == models


def test_iv_second_stage_covariance_has_its_own_model_source(tmp_path):
    import hashlib
    from tests.test_v192_agent_request_iv_diagnostics import selected_iv
    from workbench.agent.context_tools import InspectProjectModelCoefficientsRequest, NodeOperationContextProvider
    project = tmp_path / "analysis"
    selected_iv(project)
    run = project / "runs/run-a"
    path = run / "kernel.json"
    index = run / "artifacts_index.json"
    path.write_text(json.dumps({"contract": "workbench.inference_kernel.v1", "model_type": "iv_2sls",
                                "model_id": "ols_1", "covariance_estimator": "robust", "reference_distribution": "z"}))
    artifact = {"artifact_type": "inference_kernel", "artifact_id": "inference_kernel_ols_1",
                "path": path.name, "sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "inputs": ["ols_1"]}
    records = json.loads(index.read_bytes())
    records["artifacts"].append(artifact)
    index.write_text(json.dumps(records))
    def lookup():
        request = InspectProjectModelCoefficientsRequest(run_ids=("run-a",), terms=("x1",))
        return NodeOperationContextProvider(project).inspect_project_model_coefficients(request)["models"][0]
    model = lookup()
    kernel = model["coefficient_inference"]
    assert kernel["covariance_estimator"] == "robust" and kernel["reference_distribution"] == "z"
    assert kernel["source"]["sha256"] == artifact["sha256"]
    assert model["iv_diagnostics"]["weak_instruments"]["reference_distribution"] == "chi2(1)"
    path.write_text(path.read_text() + " ")
    assert "coefficient_inference" not in lookup()


def test_cross_run_reads_overlap_preserve_order_and_reject_unknown_run_before_reading(tmp_path, monkeypatch):
    from contextvars import ContextVar
    from threading import Barrier, get_ident

    import pytest
    from tests.test_agent_context_tools import _write_project_run
    from workbench.agent.context_tools import InspectProjectModelCoefficientsRequest, NodeOperationContextProvider
    from workbench.agent.context_tools_support import model_tools
    from workbench.agent.tools import ToolVisibleError

    for name in ("second", "first"):
        _write_project_run(tmp_path, run_id=name)
    provider = NodeOperationContextProvider(tmp_path)
    seen = {}
    owner = ContextVar("test_owner")
    owner.set("current-project")
    barrier = Barrier(2, timeout=1)
    read = model_tools.read_model_results

    def observe(path):
        seen[path.name] = (get_ident(), owner.get())
        barrier.wait()
        return read(path)

    monkeypatch.setattr(model_tools, "read_model_results", observe)

    def lookup(*runs):
        return provider.inspect_project_model_coefficients(
            InspectProjectModelCoefficientsRequest(run_ids=runs, terms=("x1",)))["models"]

    with pytest.raises(ToolVisibleError, match="PROJECT_RUN_NOT_FOUND"):
        lookup("second", "unavailable")
    assert not seen
    rows = lookup("second", "first")
    assert [row["run_id"] for row in rows] == ["second", "first"]
    assert {session for _, session in seen.values()} == {"current-project"}
    assert len({thread for thread, _ in seen.values()}) == 2

    def broken(path):
        if path.name == "first":
            raise ValueError("unreadable model")
        return read(path)

    monkeypatch.setattr(model_tools, "read_model_results", broken)
    with pytest.raises(ValueError, match="unreadable model"):
        lookup("second", "first")

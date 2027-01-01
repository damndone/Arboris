"""R06 compatibility through the ordinary run and rerun entry points."""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

import pytest

from workbench.graph_store import GraphStore
from workbench.orchestrator import run_workflow
from workbench.projects import create_project
from workbench.run_request import form_from_request
from workbench.services.rerun_service import RerunService, RerunSubmissionRequest
from workbench.services.results_service import read_model_results


V1_OLS_SHA256 = "869ddd82289ab867b546899794d1641a4d1d26529cffc079e1db8a9af285706d"


@pytest.fixture
def analysis(tmp_path):
    project = create_project(tmp_path, "versions").root
    source = tmp_path / "data.csv"
    source.write_text("x,y\n" + "".join(f"{i},{i * 1.25 + (i % 7) * 0.3}\n" for i in range(1, 51)))

    def run(**options):
        result = run_workflow(project, [source], mode="auto", y="y", x=["x"], model_type="ols", **options)
        return project / "runs" / result["run_id"]

    return run


def _read(root: Path, path: str):
    return json.loads((root / path).read_bytes())


def _rerun(root: Path, overrides: dict) -> Path:
    graph = GraphStore(root.parent).read(root.name)
    model_node = next(key for key, node in graph.nodes.items() if node.stage and node.stage.value == "model")
    result = RerunService(root.parent.parent).submit(RerunSubmissionRequest(root.name, model_node, overrides))
    child = root.parent / result.run_id
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if _read(child, "run_manifest.json").get("status") in {"completed", "failed", "blocked"}:
            return child
        time.sleep(0.02)
    pytest.fail("rerun did not reach a terminal state")


def test_new_analysis_records_the_used_engine_and_separate_policy(analysis):
    root = analysis()
    packet = _read(root, "model_results/ols_1.json")["estimation_engine_versions"]
    assert packet.get("numerical_engine_version") == "v1"
    assert packet.get("inference_policy_version") == "v1"
    assert packet["requested_engine_version"] == "v2"
    assert "ols" in packet["engine_fallback_reason"] and "v2" in packet["engine_fallback_reason"]


def test_switch_to_v1_reproduces_the_complete_v191_packet(analysis):
    form = form_from_request({"y": "y", "estimation_engine": "v1"})
    root = analysis(estimation_engine=form["estimation_engine"], covariance="robust")
    packet = (root / "model_results/ols_1.json").read_bytes()
    named_no_covariance = packet.replace(b'"covariance_explicit": true', b'"covariance_explicit": false')
    assert hashlib.sha256(named_no_covariance).hexdigest() == V1_OLS_SHA256
    public, = read_model_results(root)
    assert public["numerical_engine_version"] == public["requested_engine_version"] == "v1"
    assert public["inference_policy_version"] == "v1"
    assert "engine_fallback_reason" not in public


def test_explicit_v2_cannot_publish_a_legacy_estimate(analysis):
    root = analysis(estimation_engine="v2")
    assert _read(root, "run_manifest.json")["status"] == "failed"
    assert "ENGINE_VERSION_UNAVAILABLE" in {issue["code"] for issue in _read(root, "errors.json")["issues"]}
    assert not (root / "model_results/ols_1.json").exists()


def test_rerun_of_pre_versioned_evidence_pins_legacy_versions(analysis):
    parent = analysis(covariance="robust")
    path = parent / "run_inputs.json"
    inputs = json.loads(path.read_bytes())
    inputs.pop("estimation_engine_versions", None)
    inputs["form"]["covariance"] = ""
    inputs["contract_summary"]["covariance_explicit"] = False
    path.write_text(json.dumps(inputs))
    packet_path = parent / "model_results/ols_1.json"
    original = _read(parent, "model_results/ols_1.json")
    original.pop("estimation_engine_versions", None)
    packet_path.write_text(json.dumps(original))
    parent_inputs, parent_packet = path.read_bytes(), packet_path.read_bytes()
    child = _rerun(parent, {})
    assert _read(child, "run_inputs.json")["form"].get("estimation_engine") == "v1"
    assert hashlib.sha256((child / "model_results/ols_1.json").read_bytes()).hexdigest() == V1_OLS_SHA256
    assert path.read_bytes() == parent_inputs and packet_path.read_bytes() == parent_packet
    assert "numerical_engine_version" not in read_model_results(parent)[0]


def test_rerun_switch_is_accepted_by_the_model_operation_contract(analysis):
    parent = analysis()
    child = _rerun(parent, {"numerical_engine_version": "v1"})
    assert _read(child, "run_manifest.json")["status"] == "completed"
    assert read_model_results(child)[0]["requested_engine_version"] == "v1"


def test_new_defaults_and_saved_replays_when_a_family_gains_v2(analysis, monkeypatch):
    import sys
    from types import ModuleType
    from workbench.engine.registry import MODEL_REGISTRY

    before = analysis()
    calls = []

    def example_v2(ctx, env):
        calls.append(env.run_id)
        return MODEL_REGISTRY["ols"].fit(ctx, env)

    implementation = ModuleType("workbench.estimation_v2")
    implementation.FITTERS = {"ols": example_v2}
    monkeypatch.setitem(sys.modules, implementation.__name__, implementation)
    after = analysis()
    current = read_model_results(after)[0]
    assert current["numerical_engine_version"] == "v2"
    assert current["inference_policy_version"] == "v1"
    assert "engine_fallback_reason" not in current
    old_replay = _rerun(before, {})
    new_replay = _rerun(after, {})
    assert read_model_results(old_replay)[0]["numerical_engine_version"] == "v1"
    assert read_model_results(new_replay)[0]["numerical_engine_version"] == "v2"
    assert calls == [after.name, new_replay.name]
    indexes = [_read(run, "node_index.json") for run in (before, after, new_replay)]
    assert len({index["stage:cleaned"]["node_hash"] for index in indexes}) == 1
    for key in ("model:ols_1", "report:html"):
        assert indexes[0][key]["node_hash"] != indexes[1][key]["node_hash"]
        assert indexes[1][key]["node_hash"] == indexes[2][key]["node_hash"]


def test_a_saved_receipt_cannot_replace_other_result_evidence(analysis):
    root = analysis(estimation_engine="v1")
    path = root / "run_inputs.json"
    document = json.loads(path.read_bytes())
    document["estimation_engine_versions"]["ols_1"]["coefficients"] = {"invented": {"estimate": 999}}
    path.write_text(json.dumps(document))
    with pytest.raises(ValueError, match="RESULT_VERSIONS_INVALID"):
        read_model_results(root)


def test_the_lmm_reader_accepts_versioned_payloads_and_rejects_false_claims():
    from test_lmm_result_adapter import _complete_payload
    from workbench.services.lmm_result_adapter import parse_lmm_result_payload_v1

    historical = _complete_payload()
    assert parse_lmm_result_payload_v1(historical) == historical
    versions = {"requested_engine_version": "v2", "numerical_engine_version": "v1",
                "inference_policy_version": "v1", "engine_fallback_reason": "No v2 LMM adapter."}
    versioned = {**historical, "estimation_engine_versions": versions}
    assert parse_lmm_result_payload_v1(versioned) == versioned
    with pytest.raises(ValueError):
        parse_lmm_result_payload_v1({**historical, "estimation_engine_versions": {**versions, "numerical_engine_version": "v2"}})


def test_each_group_keeps_its_receipt_and_other_model_ids_are_untouched(tmp_path):
    from test_by_group_invariance import _frame, _run

    source = tmp_path / "groups.csv"
    _frame().to_csv(source, index=False)
    result, root = _run(tmp_path, "groups", source, "ols", "y", by_group={"column": "region"})
    assert result["status"] == "completed"
    models = read_model_results(root)
    receipts = _read(root, "run_inputs.json")["estimation_engine_versions"]
    assert len(models) == 5
    assert set(receipts) == {model["model_id"] for model in models}
    assert all(model["numerical_engine_version"] == "v1" for model in models)
    other = {"model_id": "another", "coefficients": {}}
    (root / "model_results/another.json").write_text(json.dumps(other))
    assert next(model for model in read_model_results(root) if model["model_id"] == "another") == other


def test_multiple_imputation_records_the_engine_used_by_the_pooled_model(tmp_path):
    from test_multiple_imputation_run import _run

    _, root = _run(tmp_path, "pooled", m=2)
    packet = _read(root, "model_results/ols_1.json")
    assert packet["multiple_imputation"]["m"] == 2
    assert _read(root, "run_inputs.json")["estimation_engine_versions"] == {"ols_1": packet["estimation_engine_versions"]}


def test_fingerprint_covers_the_version_used_for_each_selected_result():
    from workbench.services.rerun_service import rerun_input_fingerprint

    evidence = {"form": {}, "upload": {"sha256": "a" * 64}, "estimation_engine_versions": {}}
    before = rerun_input_fingerprint(evidence)
    evidence["estimation_engine_versions"]["ols_1"] = {"numerical_engine_version": "v2"}
    assert rerun_input_fingerprint(evidence) != before


def test_common_evidence_projection_preserves_both_versions():
    from workbench.contracts.model.result_envelope import project_result_evidence

    versions = {"requested_engine_version": "v2", "numerical_engine_version": "v2", "inference_policy_version": "v1"}
    projected = project_result_evidence({"model_id": "fit", "estimation_engine_versions": versions})
    assert all(projected.get(key) == value for key, value in versions.items())


def test_lmm_publishes_its_version_only_through_the_admitted_packet(tmp_path, monkeypatch):
    import test_agent_completion_lmm as lmm
    from workbench.contracts.model.result_versions import ResultVersions
    from workbench.services.lmm_result_adapter import read_lmm_public_results

    fit = lmm.fit_from_context
    selection = ResultVersions("v2", "v1", fallback_reason="No v2 LMM adapter.")

    def versioned_fit(ctx, env):
        ctx.artifacts["_result_versions"] = selection
        return fit(ctx, env)

    monkeypatch.setattr(lmm, "fit_from_context", versioned_fit)
    root, _, _, _ = lmm.native_run(tmp_path)
    model, = read_lmm_public_results(root)
    assert model.get("numerical_engine_version") == "v1"
    assert model["payload"]["estimation_engine_versions"] == selection.as_dict()
    assert "estimation_engine_versions" not in _read(root, "run_inputs.json")


@pytest.mark.parametrize("overrides", [{}, {"numerical_engine_version": "v1"}])
def test_rerun_refuses_unavailable_saved_policy_before_creating_a_child(analysis, overrides):
    from workbench.services.rerun_service import RerunServiceError

    parent = analysis()
    path = parent / "run_inputs.json"
    inputs = json.loads(path.read_bytes())
    inputs["estimation_engine_versions"]["ols_1"]["inference_policy_version"] = "v17"
    path.write_text(json.dumps(inputs))
    previous = set(parent.parent.iterdir())
    with pytest.raises(RerunServiceError, match="INFERENCE_POLICY_VERSION_UNAVAILABLE"):
        _rerun(parent, overrides)
    assert set(parent.parent.iterdir()) == previous


def test_post_runs_version_pin_reaches_the_http_result_envelope(tmp_path):
    from test_rerun_service import client, _wait_terminal

    project = create_project(tmp_path, "http").root
    data = b"x,y\n" + b"".join(f"{i},{i * 1.25 + i % 4}\n".encode() for i in range(50))
    response = client.post("/runs", files={"file": ("fit.csv", data, "text/csv")}, data={
        "project_root": str(project), "model_type": "ols", "y": "y", "x": "x", "estimation_engine": "v1",
    })
    response.raise_for_status()
    run_id = response.json()["run_id"]
    assert _wait_terminal(project, run_id) == "completed"
    result, = client.get(f"/runs/{run_id}", params={"project_root": str(project)}).json()["model_results"]
    assert result["requested_engine_version"] == result["numerical_engine_version"] == "v1"
    assert result["inference_policy_version"] == "v1"


def test_opt_in_robust_ols_uses_one_native_fit_and_reruns_the_same_version(analysis, tmp_path):
    from workbench.contracts.model.result_versions import PROJECTED_HC_POLICY
    from workbench.estimation_v2.linear import fit_ols_inference_frame, fit_robust_ols
    from workbench.inference import sandwich_covariance
    import numpy as np
    import pandas as pd
    import statsmodels.api as sm

    parent = analysis(estimation_engine="v2", covariance="robust")
    assert _read(parent, "run_manifest.json")["status"] == "completed", _read(parent, "errors.json")
    frame = pd.read_csv(tmp_path / "data.csv")
    expected = fit_ols_inference_frame(frame, y="y", regressors=["x"])
    model = sm.OLS(frame["y"].to_numpy(float), sm.add_constant(frame["x"].to_numpy(float)))
    hc1 = fit_robust_ols(model, covariance_version=2)[1].cov_params()
    np.testing.assert_allclose(hc1, sandwich_covariance(expected.scores, expected.inverse_bread, "HC1"), rtol=1e-12)
    for run in (parent, _rerun(parent, {})):
        result, = read_model_results(run)
        assert result["engine"] == "arboris-estimation"
        from workbench.estimation_engine import engine_provenance
        assert engine_provenance(result)["used"] == "Rust v2"
        assert result["numerical_engine_version"] == "v2"
        assert result["inference_policy_version"] == PROJECTED_HC_POLICY
        packet = _read(run, "model_results/ols_1.json")
        assert packet["covariance_evidence"]["engine"] == result["engine"]
        assert packet["covariance_estimator"] == "HC1"
        assert packet["covariance_evidence"]["effective_df"] == 48
        kernel = _read(run, "model_results/inference_kernels/ols_1.json")
        assert kernel["reference_distribution"] == "t" and kernel["df_resid"] == 48
        assert kernel["nobs"] == result["nobs"] == 50
        np.testing.assert_array_equal(kernel["params"], expected.coefficients)
        np.testing.assert_array_equal(kernel["vcov"], hc1)
        assert packet["coefficients"]["x"]["std_error"] == np.sqrt(hc1[1, 1])
        from workbench.contracts.model.result_versions import verify_native_ols, ResultVersionError
        for change in ({"nobs": 49}, {"params": [0, 0]}, {"covariance_estimator": "HC3"}, {"df_resid": 49}):
            with pytest.raises(ResultVersionError, match="INFERENCE_POLICY_EVIDENCE_MISMATCH"):
                verify_native_ols(packet, {**kernel, **change})
        assert "v2" in (run / "reports/report.html").read_text()
    assert read_model_results(_rerun(parent, {"numerical_engine_version": "v1"}))[0]["numerical_engine_version"] == "v1"


@pytest.mark.parametrize("options", [{"covariance": "unadjusted"}, {"covariance": "robust", "analysis_weight": "x"}])
def test_ols_v2_never_substitutes_an_unavailable_fit(analysis, options):
    path = analysis(estimation_engine="v2", **options)
    assert _read(path, "run_manifest.json")["status"] == "failed"
    assert "ENGINE_VERSION_UNAVAILABLE" in (path / "errors.json").read_text()
    assert not (path / "model_results/ols_1.json").exists()

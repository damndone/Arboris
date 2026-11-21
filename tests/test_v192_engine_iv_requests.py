"""Dispatch at the public IV workflow boundary, including incomplete v2 registrations."""
import json
import sys
from pathlib import Path
from types import ModuleType

import pytest

from workbench.engine.registry import ModelOptionsValidationError
from workbench.orchestrator import run_workflow
from workbench.projects import create_project
from workbench.services.results_service import read_model_results


def run_iv(project, covariance, **options):
    source = Path(__file__).parent / "fixtures/fast_engine_iv/data.csv"
    result = run_workflow(project, [source], mode="auto", model_type="iv_2sls", y="y", x=["w"],
                          iv_endog=["d1"], iv_instruments=["z1", "z2"], covariance=covariance, **options)
    return result["status"], project / "runs" / result["run_id"]


@pytest.mark.parametrize("covariance", ["robust", "kernel", "unadjusted"])
def test_explicit_iv_resolves_the_specific_request(tmp_path, monkeypatch, covariance):
    project = create_project(tmp_path, "iv-requests").root
    calls = []

    def probe(ctx, env):
        # Stop before publication. The isolated routing probe has no numerical results.
        raise ModelOptionsValidationError("ADMITTED_REQUEST_PROBE", "reached the robust adapter")

    def resolve_iv(ctx):
        calls.append(ctx.artifacts["_covariance"])
        return probe if calls[-1] == "robust" else None

    implementation = ModuleType("workbench.estimation_v2")
    implementation.FITTER_RESOLVERS = {"iv_2sls": resolve_iv}
    implementation.FITTERS = {"iv_2sls": probe}
    monkeypatch.setitem(sys.modules, implementation.__name__, implementation)
    status, root = run_iv(project, covariance, estimation_engine="v2")
    assert calls == [covariance]
    assert status == "failed"
    errors = json.loads((root / "errors.json").read_bytes())["issues"]
    expected = "ADMITTED_REQUEST_PROBE" if covariance == "robust" else "ENGINE_VERSION_UNAVAILABLE"
    issue = next(issue for issue in errors if issue["code"] == expected)
    if covariance != "robust":
        assert covariance in issue["message"]
    assert not (root / "model_results/iv_2sls_1.json").exists()


def test_partial_iv_has_no_family_wide_default_and_legacy_fit_is_preserved(tmp_path, monkeypatch):
    project = create_project(tmp_path, "iv-fallback").root
    implementation = ModuleType("workbench.estimation_v2")

    def incomplete_fit(ctx, env):
        pytest.fail("A family registration cannot certify an IV request")

    implementation.FITTERS = {"iv_2sls": incomplete_fit}
    monkeypatch.setitem(sys.modules, implementation.__name__, implementation)
    status, root = run_iv(project, "kernel")
    assert status == "completed"
    model, = read_model_results(root)
    assert model["numerical_engine_version"] == "v1"
    assert "kernel" in model["engine_fallback_reason"]
    status, legacy = run_iv(project, "kernel", estimation_engine="v1")
    assert status == "completed"
    default_packet, legacy_packet = (
        json.loads((run / "model_results/iv_2sls_1.json").read_bytes()) for run in (root, legacy))
    default_packet.pop("estimation_engine_versions")
    assert default_packet == legacy_packet


def test_missing_iv_adapter_cannot_publish_a_complete_iv_result(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "workbench.estimation_v2", ModuleType("workbench.estimation_v2"))
    project = create_project(tmp_path, "iv-hc0").root
    status, root = run_iv(project, "robust", estimation_engine="v2")
    assert status == "failed"
    issue, = [issue for issue in json.loads((root / "errors.json").read_bytes())["issues"]
              if issue["code"] == "ENGINE_VERSION_UNAVAILABLE"]
    assert issue["evidence"]["covariance"] == "robust"
    assert not (root / "model_results/iv_2sls_1.json").exists()


def test_saved_iv_v1_bypasses_v2_request_resolution(tmp_path, monkeypatch):
    from test_v192_engine_versions import _rerun

    project = create_project(tmp_path, "iv-replay").root
    status, parent = run_iv(project, "kernel", estimation_engine="v1")
    assert status == "completed"
    implementation = ModuleType("workbench.estimation_v2")

    def unexpected_resolver(ctx):
        pytest.fail("Saved v1 must bypass v2 admission")

    implementation.FITTER_RESOLVERS = {"iv_2sls": unexpected_resolver}
    monkeypatch.setitem(sys.modules, implementation.__name__, implementation)
    child = _rerun(parent, {})
    assert json.loads((child / "run_manifest.json").read_bytes())["status"] == "completed"
    packet = "model_results/iv_2sls_1.json"
    assert (child / packet).read_bytes() == (parent / packet).read_bytes()

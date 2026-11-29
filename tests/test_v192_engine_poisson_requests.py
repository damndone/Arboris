"""A Poisson engine registration must admit the exact count-model request."""
import json
import sys
from types import ModuleType

from test_v192_estimation_poisson_workflow import fit_workflow


def test_partial_poisson_registration_cannot_publish_robust_result(tmp_path, monkeypatch):
    implementation = ModuleType("workbench.estimation_v2")
    calls = []

    def model_based_fit(ctx, env):
        calls.append(ctx.artifacts["_covariance"])
        raise AssertionError("family-wide registration bypassed Poisson request admission")

    implementation.FITTERS = {"poisson": model_based_fit}
    monkeypatch.setitem(sys.modules, implementation.__name__, implementation)
    result, run = fit_workflow(tmp_path, engine="v2", covariance="robust")
    assert calls == []
    assert result["status"] == "failed"
    issues = json.loads((run / "errors.json").read_bytes())["issues"]
    issue, = [item for item in issues if item["code"] == "ENGINE_VERSION_UNAVAILABLE"]
    assert issue["evidence"]["covariance"] == "robust"
    assert not (run / "model_results/poisson_1.json").exists()


def test_incorrect_model_based_adapter_cannot_satisfy_a_robust_request(tmp_path, monkeypatch):
    from workbench import estimation_v2
    from workbench.estimation_v2.poisson_product import fit_poisson

    def wrong_fit(ctx, env):
        ctx.artifacts["_covariance"] = "unadjusted"
        try:
            return fit_poisson(ctx, env)
        finally:
            ctx.artifacts["_covariance"] = "robust"

    monkeypatch.setitem(estimation_v2.FITTER_RESOLVERS, "poisson", lambda ctx: wrong_fit)
    result, run = fit_workflow(tmp_path, engine="v2", covariance="robust")
    assert result["status"] == "failed"
    issues = json.loads((run / "errors.json").read_bytes())["issues"]
    assert any(item["code"] == "INFERENCE_POLICY_EVIDENCE_MISMATCH" for item in issues)
    assert not (run / "model_results/poisson_1.json").exists()


def test_policy_v2_is_specific_to_a_verified_native_poisson_packet():
    import pytest
    from workbench.contracts.model.result_envelope import project_result_evidence
    from workbench.contracts.model.result_versions import ResultVersions

    receipt = ResultVersions("v2", "v2", "v2").as_dict()
    packet = {"model_id": "poisson_1", "model_type": "poisson", "engine": "arboris-estimation",
              "covariance_estimator": "HC0", "estimation_engine_versions": receipt}
    assert project_result_evidence(packet)["inference_policy_version"] == "v2"
    for change in ({"model_id": "ols_1"}, {"model_type": "poisson_rate"}, {"engine": "statsmodels"},
                   {"covariance_estimator": "nonrobust"}):
        with pytest.raises(ValueError):
            project_result_evidence({**packet, **change})


def test_hc0_public_standard_errors_must_come_from_the_persisted_sandwich():
    import math
    import pytest
    from workbench.contracts.model.inference_kernel import build_inference_kernel
    from workbench.contracts.model.result_versions import ResultVersions
    from workbench.engine.registry import ModelOptionsValidationError
    from workbench.estimation_engine.versions import versions_after_fit

    # Same 60-row R fixture as the native Poisson covariance check.
    covariance = [[.05555215540523107, -.0011317022502931847], [-.0011317022502931847, .006840605586010064]]
    names = ["Intercept", "x"]
    coefficients = [.005723482654912713, -.069359292198620429]
    kernel = build_inference_kernel(model_type="poisson", model_id="poisson_1", param_names=names,
                                    params=coefficients, vcov=covariance, covariance_estimator="HC0",
                                    reference_distribution="z", df_resid=58, loglik=-107.53150846852573, nobs=60)
    result = {"model_type": "poisson", "model_id": "poisson_1", "engine": "arboris-estimation",
              "covariance_estimator": "HC0", "coefficients": {
                  name: {"std_error": math.sqrt(covariance[i][i]), "estimate": coefficients[i]}
                  for i, name in enumerate(names)}}
    args = {"family": "poisson", "covariance": "robust", "kernel": kernel}
    versions = ResultVersions("v2", "v2")
    assert versions_after_fit(versions, result, **args).policy == "v2"
    result["coefficients"]["x"]["std_error"] = .08454820109990376  # model-based SE
    with pytest.raises(ModelOptionsValidationError, match="standard errors"):
        versions_after_fit(versions, result, **args)

"""Dispatch at the public IV workflow boundary, including incomplete v2 registrations.

B31 coverage at the native producer and the existing clustered product boundary.

A Poisson engine registration must admit the exact count-model request."""
import json
import sys
from pathlib import Path
from types import ModuleType
import pytest
from workbench.contracts.model.result_versions import applying_fit_policy
from workbench.engine.registry import ModelOptionsValidationError
from workbench.orchestrator import run_workflow
from workbench.projects import create_project
from workbench.services.results_service import read_model_results
import numpy as np
from workbench.inference import cluster_covariance_qr
from types import SimpleNamespace
import math
from test_v192_estimation_poisson_workflow import fit_workflow
from test_v192_engine_completion_binding import fallback_packet
from workbench.econometrics.normalize import normalize_statsmodels_result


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


def test_partial_iv_has_no_family_wide_default_and_legacy_fit_is_preserved(tmp_path, monkeypatch, fallback_packet):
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
    legacy_packet = fallback_packet(legacy_packet)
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


@pytest.mark.parametrize("method", ["CR2", "CR3"])
def test_b12_contrast_covariance_df_and_effective_counts_share_the_requested_order(method):
    x = np.column_stack([np.ones(8), [-4, 3, -1, 0, -2, 1, 0, 3]])
    labels = np.repeat([9, -5, 88, 21], 2)
    q, r = np.linalg.qr(x)
    y = np.arange(8.)
    residual = y - q @ (q.T @ y)
    c = np.array([[1, 2], [0, 1], [1, 0]])
    contrast_map = c @ np.linalg.inv(r)
    cov, df, diag = cluster_covariance_qr(q, contrast_map, residual, labels, method, return_diagnostics=True)
    assert diag["n_clusters"] == 4 and diag["working_target"] == "identity"
    effective = diag["effective_clusters"]
    assert len(set(effective)) == 3
    assert json.loads(json.dumps(effective, allow_nan=False)) == effective
    for row in range(len(c)):
        solo_cov, solo_df, solo = cluster_covariance_qr(
            q, contrast_map[row:row+1], residual, labels, method, return_diagnostics=True)
        assert solo["effective_clusters"] == [effective[row]]
        assert solo_cov[0, 0] == cov[row, row]
        if method == "CR2":
            assert solo_df[0] == df[row]
        else:
            assert solo_df is None and df is None


def test_saved_clustered_ols_replays_legacy_kernel_without_unmeasured_diagnostics(tmp_path):
    from test_inference_kernel import _kernel, _run, _staggered
    from test_v192_engine_versions import _rerun

    data = _staggered()
    root = _run(tmp_path, data, model_type="ols", y="y", x=["x1"], entity_col="id",
                time_col="year", covariance="clustered", estimation_engine="v1")
    child = _rerun(root, {})
    for run in (root, child):
        packet, = read_model_results(run)
        assert packet["numerical_engine_version"] == packet["inference_policy_version"] == "v1"
        kernel = _kernel(run, "ols_1")
        assert kernel["n_clusters"] == data["id"].nunique()
        assert kernel["df_method"] == "clusters_minus_one"
        for item in (packet, kernel):
            assert "effective_clusters" not in item
            assert "working_target" not in item
    for path in ("model_results/ols_1.json", "model_results/inference_kernels/ols_1.json"):
        assert (child / path).read_bytes() == (root / path).read_bytes()


def test_b12_installation_alone_cannot_publish_a_clustered_v2_ols(tmp_path, monkeypatch):
    from test_inference_kernel import _staggered

    project = create_project(tmp_path, "cluster-admission").root
    source = tmp_path / "input.csv"
    _staggered().to_csv(source, index=False)
    implementation = ModuleType("workbench.estimation_v2")
    monkeypatch.setitem(sys.modules, implementation.__name__, implementation)
    outcome = run_workflow(project, [source], mode="auto", model_type="ols", y="y", x=["x1"],
                           entity_col="id", time_col="year", covariance="clustered", estimation_engine="v2")
    assert outcome["status"] == "failed"
    root = project / "runs" / outcome["run_id"]
    issues = json.loads((root / "errors.json").read_bytes())["issues"]
    issue, = [issue for issue in issues if issue["code"] == "ENGINE_VERSION_UNAVAILABLE"]
    assert issue["evidence"]["requested_engine_version"] == "v2"
    assert issue["evidence"]["model_type"] == "ols"
    assert not (root / "model_results/ols_1.json").exists()
    assert not (root / "model_results/inference_kernels/ols_1.json").exists()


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
    result["coefficients"]["x"]["std_error"] = .08454820109990376
    with pytest.raises(ModelOptionsValidationError, match="standard errors"):
        versions_after_fit(versions, result, **args)


@pytest.mark.parametrize("packet", [
    {"model_type": "poisson"}, {"model_type": "glm", "glm_family": "poisson"},
    {"model_type": "poisson_rate"},
])
def test_pearson_facts_follow_the_selected_model(packet):
    from workbench.contracts.model.presentation import poisson_dispersion

    values = {"pearson_chi2": 90.2, "df_resid": 42, "overdispersion_ratio": 2.1476}
    diagnostics = {"chosen": {"model_id": "chosen", "overdispersion": values},
                   "poisson_1": {"model_id": "poisson_1", "overdispersion": {"df_resid": 900}}}
    assert poisson_dispersion("chosen", packet, diagnostics) == values
    diagnostics["chosen"]["model_id"] = "other"
    assert not poisson_dispersion("chosen", packet, diagnostics)
    assert not poisson_dispersion("missing", packet, diagnostics)
    assert not poisson_dispersion("poisson_1", {"model_type": "glm", "glm_family": "binomial"}, diagnostics)


def test_high_pearson_dispersion_describes_the_variance_assumption():
    import numpy as np
    from types import SimpleNamespace
    from workbench.econometrics.diagnostics import compute_diagnostics

    y = np.array([0., 0., 0., 8.] * 10)
    fitted = SimpleNamespace(model=SimpleNamespace(endog=y), predict=lambda: np.full(len(y), 2.),
                             nobs=len(y), df_resid=len(y)-1, params=[np.log(2.)])
    report = compute_diagnostics(fitted, None, "chosen", "poisson")["overdispersion"]
    assert report["df_resid"] == 39 and report["pearson_chi2"] == 240
    assert "model-based standard errors" in report["warning"]
    assert "Poisson model is unreliable" not in report["warning"]


@pytest.mark.parametrize("slope,old_increment", [(0.009253515, 100), (-0.00009, 1000), (0.000008, 10000)])
@applying_fit_policy({"fit_policy_version": 4})
def test_unit_irr_keeps_point_and_interval_per_unit_and_preserves_default(slope, old_increment):
    lower, upper = sorted((slope * 0.5, slope * 1.5))
    fitted = SimpleNamespace(
        model=SimpleNamespace(exog_names=["age"]), nobs=1000, params=[slope],
        bse=[abs(slope) / 4], pvalues=[0.001], conf_int=lambda: np.array([[lower, upper]]),
    )
    legacy = normalize_statsmodels_result(fitted, "poisson_1")
    per_unit = normalize_statsmodels_result(fitted, "poisson_1", unit_irr=True)
    digits = 4 if old_increment == 100 else 6
    assert legacy["irr"]["age"]["irr"] == round(math.exp(old_increment * slope), digits)
    assert "irr_rescale_hint" in legacy["irr"]["age"]
    expected = dict(irr=round(math.exp(slope), 4), irr_ci_lower=round(math.exp(lower), 4),
                    irr_ci_upper=round(math.exp(upper), 4))
    assert per_unit["irr"]["age"] == expected
    assert {key: per_unit["coefficients"]["age"][key] for key in expected} == expected
    assert legacy == normalize_statsmodels_result(fitted, "poisson_1", unit_irr=False)

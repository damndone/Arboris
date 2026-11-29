"""Public opt-in Poisson with model-based and independent unit-scale HC0 inference."""
import json

import numpy as np
import pytest

from workbench.contracts.model.inference_kernel import estimation_rows_fingerprint
from workbench.orchestrator import run_workflow
from workbench.script_export.builder import build_script_plan
from workbench.script_export.render import export_script
from workbench.projects import create_project


def fit_workflow(tmp_path, *, engine, covariance):
    source = tmp_path / "counts.csv"
    source.write_text("id,x,y\n" + "".join(
        f"{i},{[-2, -1, 0, 0, 1, 3][i % 6]},{[0, 0, 1, 5, 0, 0][i % 6]}\n" for i in range(60)))
    project = create_project(tmp_path, "example")
    result = run_workflow(project.root, [source], mode="auto", model_type="poisson", y="y",
                          x=["x"], estimation_engine=engine, covariance=covariance)
    return result, project.root / "runs" / result["run_id"]


def test_public_poisson_model_covariance_matches_r(tmp_path):
    result, run = fit_workflow(tmp_path, engine="v2", covariance="unadjusted")
    assert result["status"] == "completed", (run / "errors.json").read_text()
    def read(name):
        return json.loads((run / name).read_text())

    model = read("model_results/poisson_1.json")
    kernel = read("model_results/inference_kernels/poisson_1.json")
    assert model["engine"] == "arboris-estimation"
    receipt = {"requested_engine_version": "v2", "numerical_engine_version": "v2",
               "inference_policy_version": "v1"}
    assert model["estimation_engine_versions"] == receipt
    assert read("run_inputs.json")["estimation_engine_versions"]["poisson_1"] == receipt
    assert kernel["covariance_estimator"] == "nonrobust"
    assert kernel["reference_distribution"] == "z"
    assert kernel["param_names"] == ["Intercept", "x"]
    assert kernel["nobs"] == 60
    assert kernel["estimation_sample_fingerprint"] == estimation_rows_fingerprint(range(60))
    assert kernel["vcov_scope"] == "full"
    # Base R glm with fixed Poisson dispersion, 60-row case documented in R04.
    np.testing.assert_allclose(kernel["params"], [.005723482654912713, -.069359292198620429], atol=1e-10, rtol=0)
    np.testing.assert_allclose(kernel["vcov"], [[1/60, 0], [0, .0071483983092297644]], atol=1e-10, rtol=0)
    assert kernel["loglik"] == pytest.approx(-107.53150846852573, abs=1e-10)
    assert model["coefficients"]["x"]["std_error"] == pytest.approx(.08454820109990376, abs=1e-10)
    assert model["irr"]["x"]["irr"] == .933  # public four-place display
    effect, = model["marginal_effects"]
    assert effect["term"] == "x"
    assert effect["dy/dx"] == pytest.approx(-.06935929219862044, abs=1e-10)
    assert effect["Std. Err."] == pytest.approx(.0850210375895362, abs=1e-10)
    diag = read("model_results/diagnostics_poisson_1.json")["overdispersion"]
    assert diag["pearson_chi2"] == 198.5161
    assert diag["deviance_ratio"] == round(160.25697332482054/58, 4)
    checks = read("model_results/checks_poisson_1.json")["checks"]
    ct, = [c for c in checks if c["check_id"] == "fit.overdispersion"]
    assert ct["status"] == "caution"
    assert ct["evidence"]["p_value"] == pytest.approx(1.285012599904149e-5, abs=1e-12)
    html = (run / "reports/report.html").read_text()
    for rendered in ["Poisson regression", "Cameron-Trivedi", "model_results.poisson_1.coefficients.x"]:
        assert rendered in html
    plan = build_script_plan(run.parents[1], run.name, "model:poisson_1").plan
    assert plan.steps[-1].parameters["covariance"] == "unadjusted"
    for language in ("python", "r", "stata"):
        assert export_script(plan, language, require_native=True).fully_native


@pytest.mark.parametrize("engine,covariance,status", [
    ("", "unadjusted", "completed"), ("v2", "HC1", "failed"), ("v2", "", "failed")])
def test_public_poisson_engine_boundary(tmp_path, engine, covariance, status):
    result, run = fit_workflow(tmp_path, engine=engine, covariance=covariance)
    assert result["status"] == status
    if engine == "v2":
        assert "ENGINE_VERSION_UNAVAILABLE" in (run / "errors.json").read_text()
    else:
        model = json.loads((run / "model_results/poisson_1.json").read_text())
        assert model["engine"] == "statsmodels"
        assert model["estimation_engine_versions"]["numerical_engine_version"] == "v1"


def test_public_multivariable_poisson_against_r(tmp_path):
    # R: m <- glm(y ~ z+x, data=d, family=poisson(), control=glm.control(epsilon=1e-14))
    # For numerical z and x: AME(j)=beta(j)*mean(mu) and delta SE from vcov(m).
    source = tmp_path / "count-regression.csv"
    y = [11, 5, 3, 2, 18, 3, 2, 1, 5, 27]
    z = [0, 1, 1, 0, 0, 1, 1, 0, 1, 0]
    x = [-3, -2, -1, 1, 0, 1, 2, 3, 4, 5]
    source.write_text("id,y,z,x\n" + "".join(
        f"{i},{y[i%10]},{z[i%10]},{x[i%10]}\n" for i in range(60)))
    project = create_project(tmp_path, "multivariable")
    result = run_workflow(project.root, [source], mode="auto", model_type="poisson", y="y", x=["z", "x"],
                          estimation_engine="v2", covariance="unadjusted")
    run = project.root / "runs" / result["run_id"]
    assert result["status"] == "completed", (run / "errors.json").read_text()
    model = json.loads((run / "model_results/poisson_1.json").read_text())
    kernel = json.loads((run / "model_results/inference_kernels/poisson_1.json").read_text())
    assert kernel["param_names"] == ["Intercept", "z", "x"]
    np.testing.assert_allclose(kernel["params"], [2.3654573661309608, -1.1522958537975905, .07049055880585758],
                               atol=1e-10, rtol=0)
    assert kernel["vcov"][1][2] == pytest.approx(.0001963481082102827, abs=1e-12)
    np.testing.assert_allclose([model["llf"], model["aic"], model["bic"]],
                               [-240.4310341609032, 486.8620683218063, 493.1451020084726], atol=1e-10, rtol=0)
    effects = [(e["dy/dx"], e["Std. Err."]) for e in model["marginal_effects"]]
    np.testing.assert_allclose(effects, [[-8.87267807424144, .9453446488339633], [.5427773028051031, .1433125280341922]],
                               atol=1e-10, rtol=0)


@pytest.mark.parametrize("field,value", [
    ("_frequency_weight", "frequency"), ("_sampling_weight", "pw"), ("_analysis_weight", "aw"),
    ("_survey_psu_col", "psu"), ("_categorical_vars", {"x"}), ("_by_group_request", {"column": "g"}),
    ("_imputation_request", {"method": "mice"}), ("_model_options", {"family": "poisson"}),
    ("_entity_col", "cluster"), ("_time_col", "period"),
])
@pytest.mark.parametrize("covariance", ["unadjusted", "robust"])
def test_poisson_opt_in_declines_unsupported_design(field, value, covariance):
    from types import SimpleNamespace
    from workbench.estimation_v2 import FITTER_RESOLVERS

    context = SimpleNamespace(requested_model_type="poisson", exposure_col=None, artifacts={
        "_estimation_engine": "v2", "_covariance": covariance, "_poisson_x": ["x"], field: value})
    assert FITTER_RESOLVERS["poisson"](context) is None


def test_public_sample_identity_matches_existing_contract_across_batches():
    import pandas as pd
    from workbench.estimation_v2.poisson_product import _sample_fingerprint

    index = pd.Index([f'井"{i}' for i in range(2060)])
    rows = np.arange(1, 2060, 2)
    assert _sample_fingerprint(index, rows) == estimation_rows_fingerprint(index.take(rows))


def test_explicit_poisson_hc0_packet_and_margins_match_base_r():
    from types import SimpleNamespace

    import pandas as pd
    from workbench.engine.inference_kernels import recorded_inference_kernel
    from workbench.estimation_v2.poisson_product import resolve_poisson

    frame = pd.DataFrame({"x": [-2, -1, 0, 0, 1, 3] * 10, "y": [0, 0, 1, 5, 0, 0] * 10})
    ctx = SimpleNamespace(requested_model_type="poisson", exposure_col=None,
                          data=SimpleNamespace(frame=frame), artifacts={
                              "_covariance": "robust", "_normalized_y": "y", "_poisson_x": ["x"]})
    fitter = resolve_poisson(ctx)
    assert fitter is not None
    model_id, model, _ = fitter(ctx, SimpleNamespace(checkpoint=lambda: None))
    kernel = recorded_inference_kernel(ctx, model_id)
    assert model["covariance_estimator"] == kernel["covariance_estimator"] == "HC0"
    assert kernel["vcov_scope"] == "full"
    # Independent base R glm sandwich from the final fitted means and unscaled observation scores.
    # Delta gradient of beta_x * mean(mu): c(0, mean(mu)) + beta_x * colMeans(X * mu).
    np.testing.assert_allclose(kernel["params"], [.005723482654912713, -.06935929219862043], rtol=0, atol=1e-10)
    np.testing.assert_allclose(kernel["vcov"], [[.05555215540523107, -.0011317022502931847],
                                                [-.0011317022502931847, .006840605586010064]], rtol=0, atol=1e-10)
    np.testing.assert_allclose([model["coefficients"][name]["std_error"] for name in kernel["param_names"]],
                               [.23569504747709713, .08270795358373984], rtol=0, atol=1e-10)
    effect, = model["marginal_effects"]
    np.testing.assert_allclose([effect["dy/dx"], effect["Std. Err."]], [-.06935929219862044, .08523402553104287],
                               rtol=0, atol=1e-10)


def test_public_poisson_robust_persists_hc0_and_versions(tmp_path):
    result, run = fit_workflow(tmp_path, engine="v2", covariance="robust")
    assert result["status"] == "completed", (run / "errors.json").read_text()
    model = json.loads((run / "model_results/poisson_1.json").read_text())
    kernel = json.loads((run / "model_results/inference_kernels/poisson_1.json").read_text())
    receipt = {"requested_engine_version": "v2", "numerical_engine_version": "v2",
               "inference_policy_version": "v2"}
    assert model["estimation_engine_versions"] == receipt
    assert json.loads((run / "run_inputs.json").read_text())["estimation_engine_versions"]["poisson_1"] == receipt
    assert model["engine"] == "arboris-estimation"
    assert model["covariance_estimator"] == kernel["covariance_estimator"] == "HC0"
    assert kernel["estimation_sample_fingerprint"] == estimation_rows_fingerprint(range(60))
    assert kernel["vcov_scope"] == "full"
    assert kernel["vcov"][0][1] == pytest.approx(-.0011317022502931847, rel=0, abs=1e-10)
    assert model["coefficients"]["x"]["std_error"] == pytest.approx(.08270795358373984, rel=0, abs=1e-10)
    effect, = model["marginal_effects"]
    assert effect["Std. Err."] == pytest.approx(.08523402553104287, rel=0, abs=1e-10)

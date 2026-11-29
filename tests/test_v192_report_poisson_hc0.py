"""Versioned Poisson HC0 replication against a fixed independent R oracle."""
import math

import pandas as pd
import pytest

from workbench.script_export.plan import LANGUAGES, ScriptPlan, ScriptStep
from workbench.script_export.render import export_script
from test_script_export_data_oracles import execute, source


@pytest.mark.parametrize("language", LANGUAGES)
def test_poisson_hc0_replicates_full_rank_count_fixture(tmp_path, language):
    frame = pd.DataFrame({
        "y": [11, 5, 3, 2, 18, 3, 2, 1, 5, 27] * 6,
        "z": [0, 1, 1, 0, 0, 1, 1, 0, 1, 0] * 6,
        "x": [-3, -2, -1, 1, 0, 1, 2, 3, 4, 5] * 6,
    })
    data = source(tmp_path, frame, "counts.csv", "counts")
    # R glm(..., family=poisson(), control=glm.control(epsilon=1e-14)),
    # sandwich::vcovHC(fit, type="HC0"). Stata's default robust is N/(N-1) larger.
    beta = dict(Intercept=2.365457366130961, z=-1.1522958537975905, x=.07049055880585758)
    variances = dict(Intercept=.015981622723793488, z=.02243992544221335, x=.0014491754511968612)
    cov_zx = -.0020138139392642633
    strict = {kind: {"abs": 1e-10, "rel": 0} for kind in ("coefficients", "std_errors")}
    fit = ScriptStep("fit", "model", "model.poisson", {"model_type": "poisson", "y": "y",
        "x": ["z", "x"], "covariance": "HC0"}, ("counts",), expected={"nobs": 60,
        "coefficients": beta, "std_errors": {k: math.sqrt(v) for k, v in variances.items()}},
        tolerances=strict)
    contrast = ScriptStep("contrast", "postestimation", "postestimation.lincom",
        {"terms": {"z": 1, "x": 1}, "models": ["fit"]}, ("fit",), expected={
        "coefficients": {"estimate": beta["z"] + beta["x"]},
        "std_errors": {"estimate": math.sqrt(variances["z"] + variances["x"] + 2 * cov_zx)}},
        tolerances=strict)
    plan = ScriptPlan("counts", "hc0", (data,), (fit, contrast), "1.9.2", "1" * 64)
    export = export_script(plan, language, require_native=True)
    code, output = execute(export, tmp_path, plan)
    assert code == 0, output


def test_only_consistent_recorded_poisson_hc0_can_be_exported():
    from workbench.contracts.model.script_results import DEFAULT_SCRIPT_RESULT_LAYOUT
    from workbench.script_export.builder import _export_covariance
    from workbench.script_export.plan import ScriptExportRefusal

    receipt = {"requested_engine_version": "v2", "numerical_engine_version": "v2",
               "inference_policy_version": "v2"}
    packet = {"model_id": "poisson_1", "engine": "arboris-estimation", "model_type": "poisson", "covariance_estimator": "HC0",
              "estimation_engine_versions": receipt}
    kernel = {"model_type": "poisson", "covariance_estimator": "HC0", "vcov_scope": "full",
              "reference_distribution": "z", "weights": "none"}
    form = {"covariance": "robust"}
    def method(record=packet, actual=kernel, request=form, saved=receipt):
        return _export_covariance({}, record, request, actual, DEFAULT_SCRIPT_RESULT_LAYOUT,
                                  version_receipt=saved)
    assert method() == "HC0"
    for args in [
        {"saved": None}, {"request": {}}, {"request": {"covariance": "unadjusted"}},
        {"record": {**packet, "covariance_estimator": "HC1"}},
        {"record": {**packet, "model_id": "ols_1"}},
        {"record": {**packet, "estimation_engine_versions": {**receipt, "inference_policy_version": "v1"}}},
        {"actual": {**kernel, "covariance_estimator": "HC1"}},
        {"actual": {**kernel, "reference_distribution": "t"}},
        {"actual": {**kernel, "weights": "frequency"}},
    ]:
        with pytest.raises(ScriptExportRefusal):
            method(**args)


def test_retained_hc0_report_and_export_use_the_model_receipt(tmp_path):
    from workbench.orchestrator import run_workflow
    from workbench.projects import create_project
    from workbench.script_export.builder import build_script_plan

    project = create_project(tmp_path, "hc0").root
    data = tmp_path / "counts.csv"
    data.write_text("id,x,y\n" + "".join(
        f"{i},{[-2, -1, 0, 0, 1, 3][i % 6]},{[0, 0, 1, 5, 0, 0][i % 6]}\n" for i in range(60)))
    result = run_workflow(project, [data], mode="auto", model_type="poisson", y="y", x=["x"],
                          estimation_engine="v2", covariance="robust")
    run = project / "runs" / result["run_id"]
    assert result["status"] == "completed", (run / "errors.json").read_text()
    html = (run / "reports/report.html").read_text()
    assert "Inference policy: v2" in html
    assert "unit-scale HC0" in html
    built = build_script_plan(project, result["run_id"], "model:poisson_1")
    assert built.plan.steps[-1].parameters["covariance"] == "HC0"

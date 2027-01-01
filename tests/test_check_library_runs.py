"""v1.8.10 step 3: what the check library does to real runs.

The objective's acceptance scenarios, deterministically: a perfect fit is
named and shows no inference; collinearity reaches the run's issues; a factor
gets a GVIF; separated binary data are named, whether the fit completes or not.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from workbench.artifacts import read_json
from workbench.column_types import LOSSY
from workbench.contracts.model.inference_kernel import kernel_relative_path
from workbench.orchestrator import run_workflow
from workbench.postestimation import PostestimationRefusal, wald_test
from workbench.projects import create_project

ROOT = Path(__file__).resolve().parents[1]
CROSS = ROOT / "examples" / "datasets" / "cross_section.csv"
SEPARATION = ROOT / "tests" / "fixtures" / "checks" / "separation.csv"


def _run(tmp_path: Path, name: str, source: Path, **kwargs) -> tuple[dict, Path]:
    project = create_project(tmp_path, name)
    outcome = run_workflow(project.root, [source], mode="auto", **kwargs)
    return outcome, project.root / "runs" / outcome["run_id"]


def _checks(run_root: Path, model_id: str) -> dict[str, dict]:
    payload = read_json(run_root / "model_results" / f"checks_{model_id}.json")
    return {item["check_id"]: item for item in payload["checks"]}


def test_a_perfect_fit_is_named_and_shows_no_inference(tmp_path) -> None:
    outcome, run_root = _run(tmp_path, "perfect", CROSS, model_type="ols", y="wage", x=["education", "experience"])
    assert outcome["status"] == "completed"
    checks = _checks(run_root, "ols_1")
    assert checks["fit.perfect"]["status"] == "fails"
    assert checks["fit.heteroskedasticity"]["status"] == "not_applicable"
    assert checks["collinearity.gvif"]["status"] == "caution" and "VIF 75.7" in checks["collinearity.gvif"]["summary"]

    packet = read_json(run_root / "model_results" / "ols_1.json")
    assert packet["inference_suppressed"]["check_id"] == "fit.perfect"
    assert all(row["p_value"] is None and row["std_error"] is None for row in packet["coefficients"].values())
    kernel = read_json(run_root / kernel_relative_path("ols_1"))
    with pytest.raises(PostestimationRefusal, match="fits the data exactly"):
        wald_test(kernel, [{"terms": {"education": 1}, "value": 0}])

    diag = read_json(run_root / "model_results" / "diagnostics_ols_1.json")
    assert "breusch_pagan" not in diag and "fits the data exactly" in diag["residual_diagnostics_withheld"]

    summary = read_json(run_root / "diagnostic_summary.json")
    codes = {issue["code"] for bucket in ("warnings", "cautions") for issue in summary["diagnostics"][bucket]}
    assert {"CHECK_FIT_PERFECT", "CHECK_COLLINEARITY_GVIF"} <= codes
    assert summary["run_status"]["has_warnings"] is True
    _registered_suppression(run_root, "ols_1")


def test_a_factor_gets_a_generalized_vif(tmp_path) -> None:
    _, run_root = _run(tmp_path, "factor", CROSS, model_type="ols", y="wage", x=["education", "experience", "region"])
    terms = _checks(run_root, "ols_1")["collinearity.gvif"]["evidence"]["terms"]
    assert terms["region"]["df"] == 2 and terms["region"]["gvif"] == pytest.approx(1.04, abs=0.01)


@pytest.mark.parametrize("family", ["logit", "probit", "glm:binomial"])
def test_a_separated_fit_is_refused_by_name(tmp_path, family) -> None:
    outcome, run_root = _run(tmp_path, "refused", SEPARATION, model_type=family, y="complete", x=["x1", "x2"])
    assert outcome["status"] == "failed"
    messages = [issue["message"] for issue in read_json(run_root / "errors.json")["issues"]]
    assert any("separated by x1" in message and "Firth" in message for message in messages), messages


def test_a_separated_probit_under_the_first_rule_keeps_its_result_without_inference(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr("workbench.column_types.run_version", lambda _: LOSSY)
    outcome, run_root = _run(tmp_path, "probit", SEPARATION, model_type="probit", y="complete", x=["x1", "x2"])
    assert outcome["status"] == "completed"
    separation = _checks(run_root, "probit_1")["fit.separation"]
    assert separation["status"] == "fails" and separation["evidence"]["infinite_estimates"] == ["x1 (+inf)"]
    assert read_json(run_root / "model_results" / "probit_1.json")["inference_suppressed"]["check_id"] == "fit.separation"
    _registered_suppression(run_root, "probit_1")


def _registered_suppression(run_root, model_id):
    from workbench.checks.reporting import suppress_inference
    from workbench.services.pinned_run_directory import PinnedRunError
    from workbench.services.server_run_artifacts import read_registered_json
    from workbench.services.results_service import read_verified_model_results

    model, = read_verified_model_results(run_root)
    assert model.get("inference_suppressed"), "Publish the final model digest when a check withdraws inference"
    assert read_registered_json(run_root, f"inference_kernel_{model_id}")[2]["vcov"] is None
    path = run_root / kernel_relative_path(model_id)
    original = (run_root / "artifacts_index.json").read_bytes()
    path.write_bytes(path.read_bytes() + b" ")
    with pytest.raises(PinnedRunError):
        suppress_inference(run_root, model_id, check_id="changed", reason="Untrusted input")
    assert (run_root / "artifacts_index.json").read_bytes() == original
    assert read_verified_model_results(run_root) == [model], "Validate both inputs before publishing either update"


def test_a_logit_that_cannot_be_fitted_names_the_separation(tmp_path) -> None:
    outcome, run_root = _run(tmp_path, "logit", SEPARATION, model_type="logit", y="quasi", x=["x1", "x2"])
    assert outcome["status"] == "failed"
    messages = [issue["message"] for issue in read_json(run_root / "errors.json")["issues"]]
    assert any("separated by x1" in message and "Firth" in message for message in messages), messages


IV = ROOT / "examples" / "datasets" / "iv_returns_to_schooling.csv"


@pytest.mark.parametrize(("case", "instruments"), [("one", ["dist"]), ("two", ["dist", "momeduc"])])
@pytest.mark.parametrize(("covariance", "kind"), [("robust", "robust"), ("unadjusted", "homoskedastic")])
def test_the_anderson_rubin_set_agrees_with_r(tmp_path, case, instruments, covariance, kind) -> None:
    import json

    from workbench.checks import build_context
    from workbench.checks.iv_checks import _arrays, anderson_rubin_homoskedastic, anderson_rubin_robust

    oracle = json.loads((ROOT / "tests" / "fixtures" / "checks" / "oracle.json").read_text())["anderson_rubin"][case]
    outcome, run_root = _run(
        tmp_path, f"iv-{case}-{covariance}", IV, model_type="iv_2sls", y="wage", x=["age"],
        iv_endog=["educ"], iv_instruments=instruments, covariance=covariance,
    )
    assert outcome["status"] == "completed"
    packet = read_json(run_root / "model_results" / "iv_2sls_1.json")
    # The AR set does not depend on the run beyond its data; compute both
    # versions from the fitted arrays of a direct fit of the same model.
    from linearmodels.iv import IV2SLS
    import pandas as pd

    frame = pd.read_csv(IV)
    formula = f"wage ~ 1 + age + [educ ~ {' + '.join(instruments)}]"
    fitted = IV2SLS.from_formula(formula, data=frame).fit(cov_type=covariance)
    arrays = _arrays(fitted)
    if kind == "homoskedastic":
        region = anderson_rubin_homoskedastic(arrays["y"], arrays["x"], arrays["z"], arrays["w"])
    else:
        region = anderson_rubin_robust(
            arrays["y"], arrays["x"], arrays["z"], arrays["w"],
            float(fitted.params["educ"]), float(fitted.std_errors["educ"]),
        )
    assert region["kind"] == "interval"
    assert [region["lower"], region["upper"]] == pytest.approx(oracle[kind], abs=1e-7)
    assert packet["coefficients"]["educ"]["estimate"] == pytest.approx(float(fitted.params["educ"]), abs=5e-7)


def test_robust_relevance_is_not_calibrated_by_f_thresholds_and_defers_ar(tmp_path) -> None:
    outcome, run_root = _run(
        tmp_path, "iv-weakish", IV, model_type="iv_2sls", y="wage", x=["age"], iv_endog=["educ"], iv_instruments=["dist"],
    )
    checks = _checks(run_root, "iv_2sls_1")
    strength = checks["iv.first_stage_strength"]
    assert strength["status"] == "caution"
    assert strength["evidence"]["first_stage_f"] is None
    assert strength["evidence"]["reference_distribution"] == "chi2(1)"
    assert strength["evidence"]["verdict"] == "unassessed"
    region = strength["evidence"]["anderson_rubin_95"]
    assert region == {"kind": "not_computed", "reason": "request_ar_confidence_explicitly"}
    assert "not computed" in strength["summary"]
    assert checks["iv.exclusion_restriction"]["status"] == "needs_reason"


PANEL = ROOT / "examples" / "datasets" / "cs_did_staggered.csv"


def _issue_codes(run_root: Path) -> set[str]:
    return {issue["code"] for issue in read_json(run_root / "errors.json")["issues"]}


def test_a_panel_estimator_is_not_called_pooled(tmp_path) -> None:
    """Found in the step-1 acceptance: CS DID was told it ignored the panel."""
    outcome, run_root = _run(
        tmp_path, "cs", PANEL, model_type="cs_did", y="outcome", x=["policy_intensity"], entity_col="state",
        time_col="year", did_mode="cohort", did_cohort_col="first_treated_year", cs_control_group="never",
        cs_est_method="dr",
    )
    assert outcome["status"] == "completed"
    assert "PANEL_POOLED_MODEL" not in _issue_codes(run_root)


def test_pooled_ols_with_clustered_errors_is_not_called_unclustered(tmp_path) -> None:
    _, run_root = _run(
        tmp_path, "olsc", PANEL, model_type="ols", y="outcome", x=["policy_intensity"], entity_col="state",
        time_col="year", covariance="clustered",
    )
    assert "PANEL_POOLED_MODEL" not in _issue_codes(run_root)


def test_pooled_ols_on_a_panel_without_clustering_is_still_told(tmp_path) -> None:
    _, run_root = _run(
        tmp_path, "ols", PANEL, model_type="ols", y="outcome", x=["policy_intensity"], entity_col="state",
        time_col="year", covariance="robust",
    )
    assert "PANEL_POOLED_MODEL" in _issue_codes(run_root)


def test_a_family_without_a_covariance_option_records_none_and_reports_what_ran(tmp_path) -> None:
    """Found in the step-2 acceptance: a logit run recorded the OLS default
    'robust' and the Agent warned twice that its inference did not match."""
    from workbench.agent.context_tools import _bounded_persisted_model_facts

    _, run_root = _run(tmp_path, "logit", SEPARATION, model_type="logit", y="overlap", x=["x1", "x2"])
    summary = read_json(run_root / "run_inputs.json")["contract_summary"]
    assert summary["covariance"] is None and summary["covariance_applies"] is False
    packet = read_json(run_root / "model_results" / "logit_1.json")
    [facts] = _bounded_persisted_model_facts([packet], run_root)
    assert facts["covariance_executed"] == "nonrobust"

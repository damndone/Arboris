"""Saved analyses retain their evidence and receive read-only guidance."""
from __future__ import annotations

import hashlib
import json

import pytest

from test_v192_engine_versions import _read, _rerun, analysis
from test_v192_results_interpretation import CASES, data_for_reports
from test_v192_results_ratios import samples
from workbench.agent.context_tools_support.summaries_facts import _bounded_persisted_model_facts
from workbench.contracts.model import result_versions
from workbench.contracts.model.result_versions import FIT_POLICY_KEY, VERSIONS_KEY
from workbench.orchestrator import run_workflow
from workbench.projects import create_project
from workbench.services.results_service import read_model_results, read_verified_model_results


def recorded(analysis, monkeypatch, policy, **options):
    with monkeypatch.context() as patch:
        patch.setattr(result_versions, "CURRENT_FIT_POLICY", policy or 1)
        return analysis(**options)


@pytest.mark.parametrize("policy", [None, 2, 3, 4, 5, 6])
def test_replay_preserves_the_entire_fallback_receipt_twice(analysis, policy, monkeypatch):
    source = recorded(analysis, monkeypatch, policy)
    inputs = _read(source, "run_inputs.json")
    if policy is None:
        assert FIT_POLICY_KEY not in inputs["form"]
    else:
        assert inputs["form"][FIT_POLICY_KEY] == policy
    (source / "run_inputs.json").write_text(json.dumps(inputs))
    files = ["run_inputs.json", "model_results/ols_1.json", "reports/report.html"]
    originals = [(source / name).read_bytes() for name in files]
    receipt = inputs[VERSIONS_KEY]["ols_1"]
    assert receipt["requested_engine_version"] != receipt["numerical_engine_version"]
    parent = source
    for _ in range(2):
        child = _rerun(parent, {})
        assert _read(child, "run_manifest.json")["status"] == "completed"
        rerun = _read(child, "run_inputs.json")
        assert rerun["form"].get(FIT_POLICY_KEY) == policy
        assert rerun["form"]["estimation_engine"] == receipt["numerical_engine_version"]
        assert rerun[VERSIONS_KEY]["ols_1"] == receipt
        assert (child / files[1]).read_bytes() == originals[1]
        parent = child
    assert [(source / name).read_bytes() for name in files] == originals


def test_an_explicit_engine_selection_is_a_new_receipt(analysis):
    parent = analysis()
    replay = _rerun(parent, {"numerical_engine_version": "v1"})
    result, = read_model_results(replay)
    assert result["requested_engine_version"] == result["numerical_engine_version"] == "v1"
    assert "engine_fallback_reason" not in result
    assert "source_fit_versions" not in _read(replay, "run_inputs.json").get("contract_metadata", {})


EXAMPLES = {
    "alias": ("alias", "poisson", "visits", ["x", "z", "exposure"], {}),
    "missing": ("postdrop", "poisson", "visits", ["x", "z", "exposure"], {}),
    "constant": ("continuous", "ols", "amount", ["x", "z"], {}),
    "omitted": ("continuous", "ols", "amount", ["z", "twice"], {}),
    "cluster": ("clusters", "ols", "amount", ["x"], {"covariance": "clustered", "entity_col": "firm"}),
}


def saved_run(tmp_path, samples, case, policy, monkeypatch):
    project = create_project(tmp_path, case).root
    source = tmp_path / (case + ".csv")
    name, model, y, x, options = EXAMPLES[case] if case in EXAMPLES else CASES[case][:5]
    data_for_reports(samples)[name].to_csv(source, index=False)
    with monkeypatch.context() as patch:
        patch.setattr(result_versions, "CURRENT_FIT_POLICY", policy)
        record = run_workflow(project, [source], mode="auto", model_type=model, y=y, x=x, **options)
    root = project / "runs" / record["run_id"]
    assert record["status"] == "completed", (root / "errors.json").read_text()
    return root


def review(result):
    return {item["code"]: item["message"] for item in result.get("fit_review", [])}


@pytest.mark.parametrize("case,policy,expected", [
    ("alias", 4, {"rank": "x, z", "likelihood": "BIC"}),
    ("missing", 4, {"rank": "x, z"}),
    ("constant", 4, {"rank": "x"}),
    ("weighted", 1, {"survey": "weight", "odds": "Probit"}),
    ("probit", 4, {"odds": "Probit", "interpretation": "probability"}),
    ("poisson", 4, {"ratio_unit": "small", "interpretation": "count"}),
    ("generalized", 4, {"likelihood": "trials"}),
    ("log", 4, {"likelihood": "fractional"}),
    ("threshold", 4, {"interpretation": "cut points"}),
    ("simple", 4, {"interpretation": "treated", "intervals": "bands"}),
    ("cluster", 4, {"intervals": "table"}),
])
def test_historical_review_names_the_evidence_and_preserves_the_source(tmp_path, samples, case, policy, expected, monkeypatch):
    root = saved_run(tmp_path, samples, case, policy, monkeypatch)
    files = [root / "run_inputs.json", root / "reports/report.html", *root.glob("model_results/*.json")]
    original = [p.read_bytes() for p in files]
    model, = read_model_results(root)
    findings = review(model)
    for code, phrase in expected.items():
        assert phrase in findings.get(code, ""), findings
    assert len(findings) == len(model["fit_review"])
    verified, = read_verified_model_results(root, include_sample_rows=False)
    assert verified["fit_review"] == model["fit_review"]
    facts, = _bounded_persisted_model_facts([verified], root)
    assert facts["fit_review"] == model["fit_review"]
    assert [p.read_bytes() for p in files] == original


@pytest.mark.parametrize("case", ["threshold", "poisson", "probit", "weighted", "simple", "cluster", "constant"])
def test_current_analyses_do_not_receive_legacy_findings(tmp_path, samples, case, monkeypatch):
    root = saved_run(tmp_path, samples, case, 5, monkeypatch)
    assert "fit_review" not in read_verified_model_results(root)[0]


def test_correctly_omitted_terms_and_executed_surveys_are_not_flagged(tmp_path, samples, monkeypatch):
    for case in ("omitted", "weighted"):
        result, = read_model_results(saved_run(tmp_path, samples, case, 4, monkeypatch))
        assert not {"rank", "survey"}.intersection(review(result))


def test_historical_review_reaches_the_manual_result(tmp_path, samples, monkeypatch):
    from fastapi.testclient import TestClient
    from tests.test_report_export import app

    root = saved_run(tmp_path, samples, "alias", 4, monkeypatch)
    response = TestClient(app).get(f"/runs/{root.name}", params={"project_root": str(root.parent.parent)})
    assert response.status_code == 200
    model, = response.json()["model_results"]
    assert "rank" in review(model)
    assert review(model) == review(read_model_results(root)[0])


def substitute_record(root, name, update):
    index = _read(root, "artifacts_index.json")
    entry, = (v for v in index["artifacts"] if v["artifact_id"] == name)
    path = root / entry["path"]
    value = json.loads(path.read_bytes())
    update(value)
    path.write_text(json.dumps(value))
    entry["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    (root / "artifacts_index.json").write_text(json.dumps(index))
    return path


def test_unverified_and_empty_cleaning_logs_never_prove_a_deletion(tmp_path, samples, monkeypatch):
    root = saved_run(tmp_path, samples, "poisson", 4, monkeypatch)
    assert "duplicates" not in review(read_model_results(root)[0])
    drop = dict(action="drop_duplicate_rows", rows_dropped=603)
    path = substitute_record(root, "cleaning_actions", lambda r: r["actions"].append(drop))
    assert "603" in review(read_model_results(root)[0]).get("duplicates", "")
    path.write_text(json.dumps({"actions": [dict(drop, rows_dropped=7)]}))
    assert "duplicates" not in review(read_model_results(root)[0])


def test_profile_is_a_prompt_to_verify_and_never_a_claim_of_sample_rank(tmp_path, samples, monkeypatch):
    root = saved_run(tmp_path, samples, "alias", 4, monkeypatch)
    substitute_record(root, "checks_poisson_1", lambda r: r.update(checks=[]))
    findings = review(read_model_results(root)[0])
    assert "rank" not in findings
    assert "x, z" in findings.get("profile", "") and "verify" in findings["profile"].lower()


def test_covariance_request_is_separate_from_proof_of_execution(analysis, monkeypatch):
    root = recorded(analysis, monkeypatch, 4, covariance="robust")
    inputs = _read(root, "run_inputs.json")
    inputs["form"].update(fit_policy_version=4, covariance="clustered", entity_col="firm")
    (root / "run_inputs.json").write_text(json.dumps(inputs))
    assert "firm" in review(read_model_results(root)[0]).get("covariance", "")
    inputs["form"].pop("covariance")
    (root / "run_inputs.json").write_text(json.dumps(inputs))
    assert "covariance" not in review(read_model_results(root)[0])


@pytest.mark.parametrize("number", [float("nan"), float("inf"), -float("inf")])
def test_nonfinite_marginal_effect_cannot_poison_the_entire_result(number):
    from types import SimpleNamespace
    import pandas as pd
    from workbench.econometrics.fit_support import _attach_average_marginal_effects

    frame = pd.DataFrame({"dy/dx": [0.4, 0.2], "Std. Err.": [0.02, number]}, index=["a", "b"])
    fit = SimpleNamespace(get_margeff=lambda **kw: SimpleNamespace(summary_frame=lambda: frame))
    with result_versions.applying_fit_policy({FIT_POLICY_KEY: 4}):
        old = _attach_average_marginal_effects({}, fit)
    with pytest.raises(ValueError):
        json.dumps(old, allow_nan=False)
    result = _attach_average_marginal_effects({"method_notice": "Units are days."}, fit)
    assert result["marginal_effects"] == []
    assert "b" in result["marginal_effects_unavailable_reason"] and "non-finite" in result["method_notice"]
    assert "Units are days." in result["method_notice"]
    json.dumps(result, allow_nan=False)


def test_an_invalid_old_result_remains_refused_and_explains_recovery(analysis):
    from fastapi.testclient import TestClient
    from tests.test_report_export import app

    root = analysis()
    path = substitute_record(root, "ols_1", lambda m: m.update(marginal_effects=[{"z": float("nan")}]))
    original = path.read_bytes()
    response = TestClient(app).get(f"/runs/{root.name}", params={"project_root": str(root.parent.parent)})
    assert response.status_code == 422 and "PINNED_RUN_JSON_INVALID" in response.text
    assert "non-finite" in response.text and "new analysis" in response.text.lower()
    assert path.read_bytes() == original


def test_old_subpopulation_syntax_is_reviewed_without_evaluating_or_rewriting_it(tmp_path, samples, monkeypatch):
    root = saved_run(tmp_path, samples, "weighted", 4, monkeypatch)
    for expression, warning in (("subpop == 1 and x1 > 0", False), ("x1.mean() > 0", True), ("x1 + 1", True)):
        request = _read(root, "run_inputs.json")
        request["form"]["survey_subpop"] = expression
        data = json.dumps(request)
        (root / "run_inputs.json").write_text(data)
        saved, = read_model_results(root)
        assert ("subpopulation" in review(saved)) is warning
        assert (root / "run_inputs.json").read_text() == data


def test_early_cluster_record_prompts_a_plot_check_without_inventing_a_request(tmp_path, samples, monkeypatch):
    root = saved_run(tmp_path, samples, "cluster", 4, monkeypatch)
    def early(model):
        for field in ("covariance", "covariance_estimator", "covariance_evidence"):
            model.pop(field)
    substitute_record(root, "ols_1", early)
    (root / "run_inputs.json").write_text("{}")
    findings = review(read_model_results(root)[0])
    assert "intervals" in findings
    assert "covariance" not in findings


def test_early_records_have_no_reliable_cluster_request(analysis, monkeypatch):
    root = recorded(analysis, monkeypatch, 1)
    (root / "run_inputs.json").write_text("{}")
    def early(model):
        for field in ("covariance", "covariance_estimator", "covariance_evidence"):
            model.pop(field)
    substitute_record(root, "ols_1", early)
    findings = review(read_model_results(root)[0])
    assert "variance_record" in findings and "covariance" not in findings


@pytest.mark.parametrize("case,scale", [
    ("probit", "probability"), ("logit", "probability"), ("poisson", "expected count"),
    ("rate", "rate per unit of exposure"),
])
def test_readers_distinguish_average_derivatives_from_finite_changes(tmp_path, samples, case, scale, monkeypatch):
    from fastapi.testclient import TestClient
    from tests.test_report_export import app
    from workbench.agent.context_tools_support.summaries_results import _bounded_average_marginal_effects

    root = saved_run(tmp_path, samples, case, 5, monkeypatch)
    record, = read_model_results(root)
    original, = record["marginal_effects"]
    rows, omitted = _bounded_average_marginal_effects([record])
    assert omitted == 0
    derivative, = rows
    assert derivative["estimate"] == original["dy/dx"]
    assert derivative["target"] == scale and derivative["basis"] == "average_derivative"
    for key, raw in [("std_error", "Std. Err."), ("p_value", "Pr(>|z|)"), ("ci_lower", "Conf. Int. Low"),
                     ("ci_upper", "Cont. Int. Hi.")]:
        assert derivative[key] == original[raw]
    if case == "rate":
        assert derivative["estimate"] == pytest.approx(0.00255404749480856, rel=1e-12)
    response = TestClient(app).get(f"/runs/{root.name}", params={"project_root": str(root.parent.parent)})
    assert response.status_code == 200
    assert response.json()["model_results"][0]["average_derivatives"] == rows
    assert "average_derivatives" not in record


def test_readers_do_not_transfer_average_derivatives_to_unknown_scales_or_old_fits(tmp_path, samples, monkeypatch):
    from workbench.agent.context_tools_support.summaries_results import _bounded_average_marginal_effects
    from workbench.narrative.coefficients import presented_result

    root = saved_run(tmp_path, samples, "poisson", 5, monkeypatch)
    record, = read_model_results(root)
    for update in ({"fit_policy_version": 4}, {"coefficient_scale": "unrecognized"},
                   {"coefficient_roles": {}}, {"marginal_effects_basis": "different"}):
        variant = {**record, **update}
        assert "average_derivatives" not in presented_result(variant, {})
        rows, _ = _bounded_average_marginal_effects([variant])
        assert all("estimate" not in row for row in rows)


@pytest.mark.parametrize("case,x,expected", [
    ("probit", "u", [0.1883388815235355, 0.002798263466526443, 0.1828543859098894, 0.1938233771371815]),
    ("probit", "binary", [0.4780276962088135, 0.01067697693269963, 0.4571012059569572, 0.4989541864606697]),
    ("logit", "u", [0.1845171530011677, 0.002902596283247306, 0.1788281688243432, 0.1902061371779923]),
    ("poisson", "u", [0.5107773439019513, 0.03493474352054494, 0.4423065047925392, 0.5792481830113634]),
    ("rate", "u", [0.2554047494808565, 0.0174772607608689, 0.2211499478411384, 0.2896595511205746]),
])
def test_average_derivatives_match_the_independent_delta_method(samples, case, x, expected):
    from test_v192_fitted_values import FITS
    from workbench.contracts.model.presentation import average_derivative

    function, y, _, options = FITS[case]
    packet, _ = function(samples["flags"], y, [x], "measure", **options)
    effect = average_derivative(packet, packet["marginal_effects"][0])
    for name, number in zip(("estimate", "std_error", "ci_lower", "ci_upper"), expected, strict=True):
        assert effect[name] == pytest.approx(number, rel=0, abs=1e-13)
    if x == "binary":
        assert abs(effect["estimate"] - 0.585) > 0.1


@pytest.mark.parametrize("unit", [0.1, 1, 10])
def test_offset_fit_uses_information_at_the_reported_estimate(samples, unit):
    import numpy as np
    from workbench.econometrics.runner import run_poisson

    frame = samples["flags"].copy()
    frame["exposure"] *= unit
    for policy in (4, 5):
        with result_versions.applying_fit_policy({FIT_POLICY_KEY: policy}):
            result, fitted = run_poisson(frame, "visits", ["u"], "fit", exposure_col="exposure")
        x = fitted.model.exog
        theta = fitted.params if policy == 5 else fitted.fit_history["params"][-2]
        mu = np.exp(x @ np.asarray(theta)) * frame.exposure.to_numpy()
        covariance = np.linalg.inv(x.T @ (x * mu[:, None]))
        np.testing.assert_allclose(fitted.cov_params(), covariance, rtol=1e-13, atol=1e-17)
        assert result["fit_policy_version"] == policy
        assert result["coefficients"]["u"]["std_error"] == pytest.approx(covariance[1, 1] ** 0.5, rel=1e-13)
        assert result["marginal_effects"][0]["dy/dx"] * unit == pytest.approx(0.2554047494808565, rel=1e-13)


@pytest.mark.parametrize("model", ["auto", "glm:poisson"])
def test_dispatch_preserves_the_selected_family_receipt(tmp_path, samples, model):
    source = tmp_path / "input.csv"
    samples["units_id"].to_csv(source, index=False)
    project = create_project(tmp_path, "dispatch").root
    result = run_workflow(project, [source], y="visits", x=["u"], model_type=model, mode="auto")
    root = project / "runs" / result["run_id"]
    assert result["status"] == "completed"
    child = _rerun(root, {})
    assert _read(child, "run_manifest.json")["status"] == "completed"
    receipt = _read(root, "run_inputs.json")[VERSIONS_KEY]
    assert _read(child, "run_inputs.json")[VERSIONS_KEY] == receipt
    for key in receipt:
        name = f"model_results/{key}.json"
        assert (root / name).read_bytes() == (child / name).read_bytes()


def test_old_rate_fits_identify_the_scale_and_information_to_verify(tmp_path, samples, monkeypatch):
    root = saved_run(tmp_path, samples, "rate", 4, monkeypatch)
    findings = review(read_model_results(root)[0])
    assert "unit of exposure" in findings["interpretation"]
    assert "standard errors" in findings["likelihood"] and "final" in findings["likelihood"]


def test_a_broken_derivative_interval_is_never_presented_as_inference(tmp_path, samples, monkeypatch):
    from workbench.narrative.coefficients import presented_result

    model, = read_model_results(saved_run(tmp_path, samples, "logit", 5, monkeypatch))
    original, = model["marginal_effects"]
    for field, broken in (("Cont. Int. Hi.", -50.0), ("Std. Err.", -1), ("dy/dx", float("inf")), ("Pr(>|z|)", 3)):
        changed = {**model, "marginal_effects": [{**original, field: broken}]}
        assert "average_derivatives" not in presented_result(changed, {})

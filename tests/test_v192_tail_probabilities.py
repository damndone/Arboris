"""Near-zero tails must keep their magnitude without fabricating exact zeros."""
from contextlib import closing
from io import BytesIO
import json
import math

from fastapi.testclient import TestClient
import numpy as np
from openpyxl import load_workbook
import pandas as pd
from pypdf import PdfReader
import pytest
from scipy import stats

from consistency_cases import analysis
from test_numeric_grounding import _tool
from workbench.agent.context_tools import NodeOperationContextProvider
from workbench.agent.context_tools_support.requests import InspectProjectModelCoefficientsRequest
from workbench.agent.numeric_grounding import check
from workbench.app import app
from workbench.contracts.model import result_versions
from workbench.econometrics.runner import run_iv_2sls
from workbench.exports import export_pdf
from workbench.report_view_model import build_regression_table


def iv_data(target):
    x1, noise, xerr, z = np.random.default_rng(273).normal(size=(4, 300))
    xe = .7*z + .5*xerr + .3*noise
    data = pd.DataFrame(dict(x1=x1, xe=xe, z=z, y=2+.8*xe+noise))
    fit, _ = run_iv_2sls(data, "y", ["x1"], ["xe"], ["z"], "iv", covariance="robust")
    term = fit["coefficients"]["x1"]
    return data.assign(y=data.y + x1*(target*term["std_error"]-term["estimate"]))


def saved_iv(folder, target):
    return analysis(folder, iv_data(target), "iv_2sls", x=["x1"], iv_endog=["xe"], iv_instruments=["z"],
                    mode="auto", covariance="robust")


@pytest.mark.parametrize("z,logp", [(36, -651.81008041323832), (38, -725.86406883826044),
                                    (40, -803.91529483319414), (-40, -803.91529483319414)])
def test_saved_two_sided_probability_uses_distribution_tail_through_underflow(tmp_path, z, logp):
    run, model = saved_iv(tmp_path, z)
    row = model["coefficients"]["x1"]
    assert row["estimate"]/row["std_error"] == pytest.approx(z, abs=1e-12)
    value = row["p_value"]
    if abs(z) <= 38:
        assert value > 0 and math.isclose(value, math.exp(logp), rel_tol=1e-12)
    else:
        assert value is None and row["p_value_display"] == "< 5e-324"
    if abs(z) >= 38:
        assert abs(row["log_p_value"] - logp) < 2e-12
    provider = NodeOperationContextProvider(run.parent.parent)
    packet = provider.inspect_project_model_coefficients(InspectProjectModelCoefficientsRequest(
        run_ids=(run.name,), terms=("x1",)))
    received = packet["models"][0]["coefficients"][0]
    if abs(z) >= 38:
        assert received["log_p_value"] == row["log_p_value"]
    for evidence in (model, packet):
        messages = [_tool(evidence)]
        assert check("x1: p = 0", messages)
        assert not check("x1: p > 0", messages)
        assert not check("x1: p < 0.05", messages)
        for power in (280, 300, 320, 341, 349, 350, 360):
            assert bool(check(f"x1: p < 1e-{power}", messages)) == (logp >= -power*math.log(10))


@pytest.mark.parametrize("z", [38, 40])
def test_underflow_remains_distinct_from_missing_inferred_values_in_tables_and_exports(tmp_path, z):
    run, fit = saved_iv(tmp_path, z)
    table = build_regression_table([("iv_2sls_1", fit)])
    row = next(row for row in table["rows"] if row["term"] == "x1")
    cell = row["models"]["iv_2sls_1"]
    assert cell["significance"] == "***" and cell["p_value"] != 0
    displayed = cell["p_value_display"]
    assert displayed == ("< 5e-324" if z == 40 else "5.770857e-316")
    pdf = export_pdf({"title": "IV", "regression_table": table}, run, filename="extremes.pdf", artifact_id="tail")
    text = " ".join(" ".join(page.extract_text().split()) for page in PdfReader(pdf).pages)
    assert f"p {displayed}" in text
    with TestClient(app, base_url="http://127.0.0.1") as client:
        response = client.post(f"/runs/{run.name}/report/result-table-export",
                               params={"project_root": str(run.parent.parent)},
                               json={"sections": ["coefficients", "regression_table"]})
        assert response.status_code == 200
        with closing(load_workbook(BytesIO(response.content), read_only=True)) as book:
            columns, *rows = book["regression_table"].values
            entry = dict(zip(columns, next(row for row in rows if row[0] == "x1")))
            assert entry["iv_2sls_1 p_value_display"] == displayed
            assert abs(entry["iv_2sls_1 log_p_value"] - cell["log_p_value"]) < 1e-12
            assert entry["iv_2sls_1 p_value"] == (None if z == 40 else str(cell["p_value"]))


def log_rank(folder, n):
    i = np.arange(n)
    data = pd.DataFrame(dict(time=i+1, event=1, group=(i < n//2).astype(int), x=(i*7)%11-5))
    run, _ = analysis(folder, data, "survival_cox", y="time",
                      model_options=dict(event_column="event", group_column="group", ties="efron"))
    return json.loads((run / "survival/evidence.json").read_bytes())["log_rank"]


@pytest.mark.parametrize("n,stat,p", [(48,56.457327283298369,5.7431311756802859e-14),
                                      (96,116.07819217340317,4.5692143587829929e-27),
                                      (160,195.64550750887699,1.8626481837441216e-44)])
def test_logrank_evidence_keeps_small_positive_upper_tail_without_cancellation(tmp_path, n, stat, p):
    rank = log_rank(tmp_path, n)
    assert rank["status"] == "computed"
    assert abs(rank["statistic"] - stat) < 1e-12
    assert math.isclose(rank["p_value"], p, rel_tol=1e-12)
    assert rank["p_value"] == stats.chi2.sf(rank["statistic"], 1)


def test_tail_compatibility_does_not_backfill_or_claim_unsupported_precision(tmp_path, monkeypatch):
    monkeypatch.setattr(result_versions, "CURRENT_FIT_POLICY", 6)
    _, fit = saved_iv(tmp_path, 38)
    row = fit["coefficients"]["x1"]
    assert row["p_value"] == 0 and "log_p_value" not in row
    assert check("x1: p < 1e-320", [_tool(fit)])
    other = tmp_path / "other"
    other.mkdir()
    assert log_rank(other, 96)["p_value"] == 0


def test_underflow_in_a_group_contrast_still_has_log_evidence(tmp_path):
    row = log_rank(tmp_path, 1400)
    assert row["p_value"] is None and row["p_value_display"] == "< 5e-324"
    assert abs(row["log_p_value"] - (math.log(2) + stats.norm.logsf(math.sqrt(row["statistic"])))) < 1e-12


@pytest.mark.parametrize("t,df,lp", [
    (100_000, 100, -923.56491409669331), (2000, 300, -1427.793094913854),
    (100, 999, -1201.8349366585858), (-38.5, None, -745.0021231098514),
])
def test_the_reported_law_owns_the_log_tail_without_falling_back_to_normal(t, df, lp):
    from types import SimpleNamespace
    from workbench.engine.packs.v186_model_families.runtime import _fit_stats
    from workbench.econometrics.normalize import refresh_inference

    fitted = SimpleNamespace(params=[t], bse=[1.], pvalues=[0.], use_t=df is not None,
                             df_resid=2, df_resid_inference=df)
    row = _fit_stats(fitted, ["effect"])["effect"]
    assert abs(row["log_p_value"] - lp) < 2e-12
    assert row["p_value"] == (None if df else 5e-324)
    row.update(p_value=.3, estimate=1., std_error=1.)
    refresh_inference(row)
    assert "log_p_value" not in row and "p_value_display" not in row


def test_missing_or_suppressed_tests_do_not_gain_stars_from_unsupported_logs():
    from workbench.checks.reporting import _suppress_coefficients

    model = {"model_id":"fit", "coefficients":{"effect":{"p_value":None, "log_p_value":-850.,
             "std_error":.1, "estimate":4., "p_value_display":"< 5e-324"}}}
    _suppress_coefficients(model, "diagnostic", "Inference unavailable")
    row = model["coefficients"]["effect"]
    assert row.get("log_p_value") is None and row.get("p_value_display") is None
    assert not build_regression_table([("fit", model)])["rows"][0]["models"]["fit"]["significance"]
    assert check("effect: p < 0.05", [_tool(model)])


@pytest.mark.parametrize("z", [38, 38.5, 40])
def test_subnormals_are_displayed_and_compared_at_their_supported_precision(z):
    from workbench.engine.packs.v186_model_families.runtime import _fit_stats
    from types import SimpleNamespace

    logged = math.log(2) + stats.norm.logsf(abs(z))
    entry = _fit_stats(SimpleNamespace(params=[z], bse=[1.], pvalues=[0.]), ["a"])["a"]
    if z == 38.5:
        assert entry["p_value_display"].startswith("2.81")
        assert not check("a: p < 4e-324", [_tool(dict(term="a", **entry))])
        assert check("a: p < 2e-324", [_tool(dict(term="a", **entry))])
    assert not check("a: p > 1e-360", [_tool(dict(term="a", **entry))])
    assert abs(logged - entry["log_p_value"]) < 1e-12


def test_bounded_statistical_readers_project_only_verifiable_tail_metadata():
    from workbench.services.family_evidence import _bounded_cross_quantile_comparisons, bounded_quantile_fits
    from workbench.agent.context_tools_support.summaries_results import _bounded_regression_table
    from workbench.agent.context_tools_support.coefficients import _public_requested_model_coefficients

    raw = dict(p_value=None, log_p_value=-803.915294833194, p_value_display="untrusted text")
    model = dict(model_id="saved", model_type="estimate", nobs=150, coefficients=dict(amount=raw))
    target = _public_requested_model_coefficients(run_id="current",result=model,requested_terms=("amount",))
    rows = [
        _bounded_cross_quantile_comparisons([dict(raw, term="amount")]).value[0],
        bounded_quantile_fits({"0.5": model}).value["0.5"]["coefficients"]["amount"],
        _bounded_regression_table([model])["rows"][0]["models"]["saved"],
        target["coefficients"][0],
    ]
    for row in rows:
        assert row["p_value"] is None and row["log_p_value"] == raw["log_p_value"]
        assert row["p_value_display"] == "< 5e-324"
        assert not check("amount: p < 1e-320", [_tool(dict(row, term="amount"))])
    for invalid in (-.02, 1e40, "arbitrary", None):
        raw.update(log_p_value=invalid)
        packet = _public_requested_model_coefficients(run_id="current",result=model,requested_terms=("amount",))
        assert "log_p_value" not in packet["coefficients"][0] and "untrusted text" not in str(packet)


def test_the_same_panel_or_iv_test_cannot_be_zero_in_the_att_projection():
    from types import SimpleNamespace
    from workbench.engine.did_diagnostics import _att_from_fitted
    from workbench.econometrics.panel_inference import coefficient_probabilities

    role = "_did_D"
    item = pd.Series({role:38.})
    result = SimpleNamespace(params=item, tstats=item, std_errors=pd.Series({role:1.}),
                             conf_int=lambda: pd.DataFrame([[36.,40.]], index=[role]))
    entry = _att_from_fitted(result)
    assert entry["pvalue"] == coefficient_probabilities(result)[role] == 5.7708567e-316
    assert math.isclose(entry["log_p_value"], -725.86406883826044, abs_tol=1e-12)


def _recorded_iv_kernel(folder, z):
    path, _ = saved_iv(folder, z)
    return json.loads((path / "model_results/inference_kernels/iv_2sls_1.json").read_bytes())


@pytest.mark.parametrize("z", [38, 40, -40])
@pytest.mark.parametrize("operation,spec", [
    ("lincom", {"terms": {"x1": 1}}), ("nlcom", {"expression": "x1"}),
    ("wald", {"constraints": [{"terms": {"x1": 1}}]}),
])
def test_a_saved_coefficient_and_any_equivalent_single_test_use_the_same_tail(tmp_path, z, operation, spec):
    from workbench.postestimation.registry import run_operation

    kernel = _recorded_iv_kernel(tmp_path, z)
    result = run_operation(operation, [kernel], spec)
    observed = result["statistic"]
    value = math.sqrt(observed) if result["distribution"] == "chi2" else abs(observed)
    assert value == pytest.approx(abs(z), abs=1e-8)
    assert result["p_value"] != 0, "Do not turn a stored nonzero coefficient tail into zero in postestimation"
    assert result["fit_policy_version"] == kernel["fit_policy_version"] == 7
    assert abs(result["log_p_value"] - (math.log(2)+stats.norm.logsf(value))) < 2e-12
    assert result["p_value"] == (math.exp(result["log_p_value"]) or None)


def test_unversioned_saved_kernel_keeps_legacy_zeros_and_unknown_versions_are_rejected(tmp_path, monkeypatch):
    from workbench.contracts.model.inference_kernel import validate_inference_kernel, InferenceKernelError
    from workbench.postestimation.core import lincom

    with monkeypatch.context() as change:
        change.setattr(result_versions, "CURRENT_FIT_POLICY", 6)
        kernel = _recorded_iv_kernel(tmp_path, 38)
    assert "fit_policy_version" not in kernel
    assert lincom(kernel, {"x1": 1})["p_value"] == 0
    for invalid in (None, 6, True, "7", 7., 8):
        with pytest.raises(InferenceKernelError):
            validate_inference_kernel(dict(kernel, fit_policy_version=invalid))


def _contrast_kernel(q, x, df=None):
    from workbench.contracts.model.inference_kernel import build_inference_kernel
    names = [f"u{i}" for i in range(q)]
    kernel = build_inference_kernel(model_id="model", model_type="ols", param_names=names,
        params=[math.sqrt(x * (q if df else 1))]+[0.]*(q-1), vcov=np.eye(q), nobs=1000,
        reference_distribution="t" if df else "z", df_resid=df, loglik=-100.,
        covariance_estimator="nonrobust", estimation_sample_fingerprint="one")
    return dict(kernel, fit_policy_version=7)


@pytest.mark.parametrize("q,x,df,expected", [
    (1, 1444, None, -725.8640688382601), (2, 1444, None, -722.),
    (3, 1600, None, -796.53628748341339), (7, 10000, None, -4979.9074905988236),
    (1, 1e6, 500, -1903.6839301059483), (2, 1e6, 500, -2073.5749022143091),
    (3, 1e6, 500, -2172.0374225422011), (7, 1e6, 500, -2374.1010774102574),
])
def test_joint_restrictions_keep_their_own_probability_law(q, x, df, expected):
    from workbench.postestimation.core import wald_test

    kernel = _contrast_kernel(q, x, df)
    result = wald_test(kernel, [{"terms": {name: 1.}} for name in kernel["param_names"]])
    assert result["distribution"] == ("F" if df else "chi2")
    assert result["p_value"] != 0
    assert abs(result["log_p_value"]-expected) < 2e-12
    assert result["p_value"] == (math.exp(result["log_p_value"]) or None)


def test_likelihood_ratio_and_marginal_effects_also_retain_the_tail():
    from workbench.postestimation.core import lr_test
    from workbench.postestimation.margins import marginal_effects
    from workbench.services.results_service import valid_marginal_effects

    full = _contrast_kernel(4, 1600)
    restricted = dict(_contrast_kernel(1, 1600), loglik=-900., model_id="reduced")
    ratio = lr_test(full, restricted)
    assert ratio["p_value"] is None and abs(ratio["log_p_value"]+796.53628748341339) < 2e-12
    design = {name: np.arange(4) for name in full["param_names"]}
    result = marginal_effects(full, design, inverse_link="identity", variables=["u0"])
    row = result["effects"][0]
    assert row["p_value"] is None and abs(row["log_p_value"]+803.91529483319414) < 2e-12
    spec = {"variables": ["u0"]}
    assert valid_marginal_effects(spec, result)
    for damage in ({"log_p_value": -805.}, {"p_value": 0}, {"p_value_display": "< 0.001"},
                   {"fit_policy_version": 7.}, {"std_error": 0, "statistic": None}):
        assert not valid_marginal_effects(spec, dict(result, effects=[dict(row, **damage)]))


def recorded_post(run, model, operation, options):
    from workbench.agent.workflow import compile_workflow, WorkflowExecutor
    from workbench.agent.workflow_runtime import build_workflow_step_executor

    root = run.parent.parent
    draft = compile_workflow(workflow_id="wf-check-"+operation, target={
        "run_id": run.name, "node_ref": "stage:cleaned", "artifact_id": "cleaned_dataset"},
        preconditions={"context_version": "node-operation-context/v1", "context_fingerprint": "sha256:tails",
                       "active_head_run_id": run.name, "owner_resolution": "single_candidate"},
        available_columns=["y","x1","xe","z","distance","outcome"],
        steps=[{"step_id": "contrast", "operation_id": "postestimation."+operation,
                "spec": {"model_ref": "model:"+model["model_id"],
                         **options}}])
    state = WorkflowExecutor(root).execute(draft, build_workflow_step_executor(root, draft))
    assert state.status == "completed", state
    return "artifact:"+state.steps["contrast"].artifact_ids[0]


@pytest.mark.parametrize("law", ["z","t","chi2","F"])
@pytest.mark.parametrize("language", ["r","stata","python"])
def test_recorded_postestimation_and_native_script_keep_the_same_logged_tail(tmp_path, law, language):
    from test_v192_script_coordinates import bundle, source_values, execute

    if law in ("z","chi2"):
        run, model = saved_iv(tmp_path, 40)
        term = "x1"
    else:
        run, model = analysis(tmp_path, source_values(0, 10**12, 1), y="outcome", x=["distance"])
        term = "Intercept"
    operation = "wald" if law in ("chi2","F") else "lincom"
    options = {"terms": {term: 1}}
    if operation == "wald":
        options = {"constraints": [options]}
    target = recorded_post(run, model, operation, options)
    directory, plan, script = bundle(run, language, target)
    step = plan.steps[-1]
    expected = model["coefficients"][term]["log_p_value"]
    assert step.parameters["log_probabilities"]["test"] == pytest.approx(expected, abs=2e-12)
    assert execute(script, directory)[0] == 0, directory
    checks = json.loads((directory/"numeric_pairs.json").read_bytes())
    assert sum(abs(check["expected"] - expected) < 1e-10 and abs(check["actual"] - expected) < 1e-8
               for check in checks) >= 2, "Check the model and its downstream test separately"


@pytest.mark.parametrize("z,shown", [(38,"5.770857e-316"), (40,"< 5e-324")])
def test_manual_report_binds_a_tail_display_to_the_same_numeric_fact(tmp_path,z,shown):
    from workbench.services.manual_reports import build_manual_report_draft
    from workbench.services.manual_report_text import render_values, draft_text

    run, model = saved_iv(tmp_path, z)
    recorded_post(run, model, "lincom", {"terms":{"x1":1}})
    draft = build_manual_report_draft(run)
    facts = draft["facts"]
    by_id = {f["id"]:f for f in facts}
    fields = {f["field"]:f["value"] for f in facts}
    for prefix in ("coefficient/x1", "post_estimation"):
        assert fields[prefix+"/p_value"] == model["coefficients"]["x1"]["p_value"]
        assert fields[prefix+"/p_value_display"] == shown
        assert math.isclose(fields[prefix+"/log_p_value"], model["coefficients"]["x1"]["log_p_value"], abs_tol=2e-12)
    assert shown in render_values(draft["text"], by_id)
    assert render_values(draft_text(facts, []), by_id).count(shown) >= 2
    forged = [dict(f, value="wrong probability") if f["field"].endswith("/p_value_display") else f for f in facts]
    assert "wrong probability" not in render_values(draft_text(forged, []), {f["id"]: f for f in forged})


def test_saved_marginal_effect_export_retains_the_supported_bound():
    from workbench.postestimation.margins import marginal_effects
    from workbench.report_view_model import marginal_effect_table

    kernel = _contrast_kernel(2, 1600)
    design = {name:np.arange(10) for name in kernel["param_names"]}
    result = marginal_effects(kernel, design, inverse_link="identity", variables=["u0"])
    table = marginal_effect_table(dict(result, model_run_id="saved"), {}, {})
    assert table["rows"][0][-1] == "< 5e-324"


def test_pooled_group_tests_cannot_lose_a_verified_tail(tmp_path):
    from test_by_group_invariance import _run

    rng = np.random.default_rng(94513)
    x1,x2,noise = rng.normal(size=(3,600))
    group = np.arange(600)%2
    path = tmp_path/"groups.csv"
    pd.DataFrame(dict(x1=x1,x2=x2,y=(1+200*group)*x1 + x2 + noise,region=group)).to_csv(path,index=False)
    response, run = _run(tmp_path, "Grouped", path, "ols", "y", by_group={"column":"region"})
    assert response["status"] == "completed"
    comparisons = json.loads((run/"model_results/collections/by_group_differences.json").read_bytes())
    tests = {test["name"]:test for test in comparisons["tests"]}
    for key in ("x1","all"):
        assert tests[key]["p_value"] is None
        assert tests[key]["p_value_display"] == "< 5e-324" and tests[key]["log_p_value"] < -745


@pytest.mark.parametrize("dist", ["chi2", "F"])
@pytest.mark.parametrize("language", ["r","stata","python"])
def test_joint_native_tail_uses_both_degrees_of_freedom(tmp_path, dist, language):
    from test_v192_script_coordinates import bundle, source_values, execute

    if dist == "chi2":
        run, model = saved_iv(tmp_path, 40)
        terms = ("x1", "xe")
    else:
        run, model = analysis(tmp_path, source_values(0, 10**12, 1), y="outcome", x=["distance"])
        terms = ("Intercept", "distance")
    target = recorded_post(run, model, "wald", {"constraints": [{"terms": {term:1}} for term in terms]})
    directory, plan, script = bundle(run, language, target)
    step = plan.steps[-1]
    stat = step.expected["statistics"]["test"]
    assert stat["df"] == 2 and stat["distribution"] == dist
    den = stat["df_denominator"]
    logged = -stat["value"]/2 if den is None else -den*math.log1p(2*stat["value"]/den)/2
    assert abs(step.parameters["log_probabilities"]["test"]-logged) < 2e-12
    assert execute(script, directory)[0] == 0, directory
    checks = json.loads((directory/"numeric_pairs.json").read_bytes())
    assert any(abs(c["expected"]-logged) < 2e-12 and abs(c["actual"]-logged) < 1e-8 for c in checks)


def three_group_log_tail(q, df):
    from scipy.integrate import quad

    center = math.log1p(q*q/(2*df))
    def integrand(angle):
        return math.exp(-.5*df*(math.log1p(q*q/(2*df*math.cos(angle)**2))-center))

    area, error = quad(integrand, 0, math.pi/6, epsabs=0, epsrel=2e-13)
    assert error < 1e-12*area
    return math.log(6*area/math.pi) - .5*df*center


@pytest.mark.parametrize("n,gap", [(3, .83456789), (12, 2.), (30, 10.), (120, 500.), (6, 1e-6), (9, 0.)])
def test_tukey_keeps_unrounded_pairs_and_stable_finite_sample_tails(n, gap):
    from workbench.statistical_tests import posthoc_anova

    base = np.arange(n) % 3 - 1
    groups = {"A": base, "B": base + gap, "C": base + 1/3}
    df = 3*(n-1)
    result = posthoc_anova(groups, correction="tukey")
    for row in result["comparisons"]:
        left, right = (np.mean(groups[row[key]]) for key in ("group1", "group2"))
        qse = math.sqrt(2/df)
        expected = three_group_log_tail(abs(left-right)/qse, df)
        assert row["mean_difference"] == pytest.approx(right-left, abs=1e-15, rel=1e-14)
        assert row["ci_high"]+row["ci_low"] == pytest.approx(2*(right-left), rel=1e-14, abs=1e-14)
        assert row["reject"] is (expected < math.log(.05))
        if math.exp(expected):
            assert row["p_value"] == pytest.approx(math.exp(expected), rel=1e-11, abs=0)
        else:
            assert row["p_value"] is None
            assert row["log_p_value"] == pytest.approx(expected, abs=1e-10, rel=0)
            assert row["p_value_display"].startswith("<")


@pytest.mark.parametrize("prior", [1, 6])
def test_older_tukey_results_keep_the_exact_original_table_rounding(prior):
    from workbench.statistical_tests import posthoc_anova

    base = np.arange(12) % 3 - 1
    with result_versions.applying_fit_policy({"fit_policy_version": prior}):
        rows = posthoc_anova({"A": base, "B": base + 2, "C": base + 1/3}, correction="tukey")["comparisons"]
    assert rows[0]["p_value"] == 0
    assert rows[1]["mean_difference"] == .3333
    assert "log_p_value" not in rows[0]


def test_ordinary_supplements_do_not_convert_undefined_tests_to_certain_rejection(tmp_path):
    from consistency_cases import wide_data

    folder, model = analysis(tmp_path, wide_data(), covariance="unadjusted")
    assert model["coefficients"]["x"]["estimate"] == pytest.approx(1.5, abs=1e-12)
    folder = folder / "statistical_tests"
    rows = {r["test_id"]: r for key in ("evidence", "anova")
            for r in json.loads((folder/f"{key}.json").read_bytes())["results"]}
    for family in ("anova", "anova_posthoc", "eta_squared", "omega_squared"):
        row = rows[family + ":x:y"]
        assert row["statistic"] is None and row["p_value"] is None
        assert "within" in " ".join(row["warnings"]).lower()
        assert not row.get("comparisons")
    for pair in rows["anova_posthoc:y:x"]["comparisons"]:
        assert 0 < pair["p_value"] < .05
        assert len(pair["group1"]) == len(pair["group2"]) == 16
    assert rows["eta_squared:x:y"]["effect_size"]["value"] == 1


@pytest.mark.filterwarnings("error::RuntimeWarning")
def test_pairwise_correction_keeps_only_defined_comparisons():
    from workbench.statistical_tests import posthoc_anova

    rows = posthoc_anova({"A": [0]*5, "B": [3]*5, "C": [1, 2, 1, 2, 3]}, correction="bonferroni")
    invalid, *valid = rows["comparisons"]
    assert invalid["statistic"] is None and invalid["p_value"] is None and invalid["warnings"]
    assert all(0 < item["p_value"] <= 1 for item in valid)
    for row, t, p in zip(valid, [-4.810702354423639, 3.207134902949092], [.02574275616577434, .09803377001040904], strict=True):
        assert row["statistic"] == pytest.approx(t, rel=1e-14)
        assert row["p_value"] == pytest.approx(p, rel=1e-14, abs=0)


@pytest.mark.parametrize("k,p", [
    (2, .20220879109830903), (4, .3596606305374265), (5, .2947081861165375),
    (9, .41860024920336936), (20, .8528153233585343),
])
def test_studentized_range_compares_all_unequal_groups_with_their_own_means(k, p):
    from workbench.statistical_tests import posthoc_anova

    groups = {str(j): np.tile([-1., 0., 1.], 2 + j%4)+j/k for j in range(1, k+1)}
    result = posthoc_anova(groups, correction="tukey")
    assert len(result["comparisons"]) == math.comb(k, 2)
    pair = next(row for row in result["comparisons"] if {row["group1"], row["group2"]} == {"1", str(k)})
    assert pair["p_value"] == pytest.approx(p, rel=1e-12, abs=0)
    assert pair["mean_difference"] == pytest.approx(1-1/k, rel=1e-13, abs=0)
    assert pair["reject"] is False


@pytest.mark.parametrize("df,restrictions,z,expected", [
    (100000, 1, 38, -720.6937079590731), (100000, 9, 38, -696.2986220928741),
    (1000000, 1, 38, -725.3425648875492), (1000000, 1, 40, -803.2751775697822),
    (1000000, 2, 40, -799.3606818485139), (1000000, 3, 40, -795.8977679438565),
    (1000000, 9, 40, -778.4194780608506), (10000000, 9, 40, -778.98978163566),
])
def test_large_residual_df_does_not_drop_a_representable_t_or_f_tail(df, restrictions, z, expected):
    from workbench.econometrics.normalize import log_joint_tail, log_tail, store_log_tail

    lp = log_joint_tail(z**2/restrictions, restrictions, df)
    assert abs(lp-expected) < 2e-12
    if restrictions == 1:
        assert lp == log_tail(z, df)
    row = {}
    store_log_tail(row, lp)
    assert row["p_value"] == (math.exp(lp) or None)
    if expected < -710:
        assert row["log_p_value"] == lp


def test_agent_pairwise_evidence_keeps_only_supported_bound_and_undefined_test_reason(tmp_path):
    from workbench.agent.context_tools_support.summaries_results import _bounded_statistics_evidence

    directory = tmp_path/"statistical_tests"
    directory.mkdir()
    tiny = dict(p_value=None, log_p_value=-804., p_value_display="< 5e-324")
    first = dict(test_type="anova_posthoc", test_id="anova_posthoc:y:x", **tiny,
                 comparisons=[dict(group1="a", group2="b", correction="tukey", **tiny),
                              dict(tiny, group1="b", group2="c", log_p_value=-5.)])
    second = dict(test_type="anova_posthoc", test_id="anova_posthoc:x:y", p_value=None, warnings=["No within-group variation."])
    data = dict(payload_schema="workbench.statistics.evidence-packet", schema_version=1, results=[first, second])
    (directory/"evidence.json").write_text(json.dumps(data))
    row, unavailable = _bounded_statistics_evidence(tmp_path)["results"]
    assert unavailable["warnings"] == second["warnings"]
    good, bad = row["comparisons"]
    for key, value in tiny.items():
        assert row[key] == good[key] == value
    assert "p_value_display" not in bad and "log_p_value" not in bad

@pytest.mark.parametrize("logged,adjusted", [(-746., None), (-745.5, math.ulp(0.))])
def test_extreme_comparisons_keep_their_place_in_the_corrected_family(logged, adjusted):
    from workbench.statistical_tests import posthoc_anova
    from workbench.statistical_test_pairs import _apply_multiple_testing_correction

    data = np.tile([-1., 0., 1.], 40)
    extreme = posthoc_anova({"A": data, "B": data+500, "C": data+1/3}, correction="tukey")
    assert extreme["p_value"] is None and extreme["log_p_value"] < -1000
    alternate = dict(p_value=None, log_p_value=logged, p_value_display="< 5e-324")
    unavailable = dict(p_value=None, statistic=None)
    ordinary = dict(p_value=.04)
    remaining = dict(p_value=.6)
    assert _apply_multiple_testing_correction({"part": dict(results=[ordinary, extreme, unavailable, alternate, remaining])})
    assert ordinary["p_value_corrected"] == pytest.approx(.04 * 4/3, rel=1e-15)
    assert "p_value_corrected" not in unavailable
    assert extreme["p_value_corrected"] is None
    assert extreme["log_p_value_corrected"] == extreme["log_p_value"]+math.log(4)
    assert extreme["p_value_corrected_display"] == "< 5e-324"
    assert alternate["p_value_corrected"] == adjusted == (math.exp(logged+math.log(2.)) or None)
    assert alternate["log_p_value_corrected"] == logged+math.log(2.)
    if adjusted is not None:
        assert alternate["p_value_corrected"] > 0


@pytest.mark.parametrize("value", [0., 2., -0.3])
def test_zero_variance_location_tests_cannot_claim_perfect_significance(value):
    from workbench.statistical_test_kernels import paired_t_test, one_sample_t_test

    for row in (paired_t_test([value]*10, [0.]*10), one_sample_t_test([value]*10, population_mean=1)):
        assert row["statistic"] is None and row["p_value"] is None
        assert row["warnings"] and row["inference_unavailable_reason"]
    with result_versions.applying_fit_policy({"fit_policy_version": 6}):
        legacy = paired_t_test([value]*10, [0.]*10)
        assert legacy["p_value"] == (0 if value else None)
        assert "inference_unavailable_reason" not in legacy


def test_scaling_a_nonconstant_paired_difference_cannot_change_its_significance():
    from workbench.statistical_test_kernels import paired_t_test

    values = np.array([1., 3., 2., 1., 2.])
    expected = paired_t_test(values, np.zeros(5))
    for scale in [1.e-20, 1., 1.e20]:
        current = paired_t_test(values*scale, np.zeros(5))
        assert current["p_value"] == pytest.approx(expected["p_value"], rel=1.e-13, abs=0)
        assert current["statistic"] == pytest.approx(expected["statistic"], rel=1.e-13, abs=0)


def test_parametric_evidence_uses_the_same_tail_receipts_for_equivalent_contrasts():
    from workbench.statistical_test_kernels import paired_t_test, one_sample_t_test, posthoc_anova
    from workbench.statistical_test_evidence import _cohens_d_evidence
    from workbench.statistical_test_pairs import _welch_t_test, _pearson, _rank_correlations

    n = 240
    varying, zeros = np.tile([-1., 0., 1.], n//3)+500, np.zeros(n)
    groups = pd.DataFrame({"x": np.r_[varying, zeros], "by": np.repeat(["a", "b"], n)})
    welch = _welch_t_test(groups, "x", "by")
    effect = _cohens_d_evidence(varying, zeros, test_id="d", labels=["a", "b"])
    posthoc = posthoc_anova({"a": varying, "b": zeros}, correction="bonferroni")
    one = one_sample_t_test(varying, population_mean=0)
    for row in [one, paired_t_test(varying, zeros), welch, effect, posthoc["comparisons"][0]]:
        assert row["p_value"] is None and row["p_value_display"] == "< 5e-324"
        assert abs(row["log_p_value"]-one["log_p_value"]) < 2e-12
    x = np.arange(1200)
    frame = pd.DataFrame(dict(a=x, b=x+(x%13)*2))
    for row in (_pearson(frame, "a", "b"), _rank_correlations(frame, "a", "b")[0]):
        assert abs(row["statistic"]) < 1
        assert row["p_value"] is None and row["log_p_value"] < -1000
        assert row["p_value_display"] == "< 5e-324"

@pytest.mark.parametrize("method,size,gap,expected,digest", [
    ("games_howell", 30, 10., -107.01813457538859, "eb21ff1533847928f58dc2ccacae6187c85ccbcb7d74652a79ce08f03518f87a"),
    ("games_howell", 240, 500., -2738.379531027052, "91514131c2a5da92ed1cf279a6ec69d3bf55cd192bc474535796cb52c26f9b4e"),
    ("scheffe", 30, 10., -141.72719940393446, "bf649cb4b973616e3c2331d084c5ca015bdc18b2f5e4d520b81331a13d8dc29b"),
    ("scheffe", 240, 500., -3958.893214061343, "beeca2c64330eebfa82e14817794e39d7386e1a14052bc401ccc844511744087"),
])
def test_new_comparison_steps_pin_the_tail_rule_and_read_unversioned_plans_unchanged(method, size, gap, expected, digest):
    from workbench.agent.operations import _normalize_steps
    from workbench.research_contracts import input_request
    from workbench.services.pack_registry import p7_pack_registry

    op = "multiple_comparisons." + method
    spec = dict(input_mode="typed", column_bindings=dict(group="k", value="x"), options={})
    step = dict(step_id="comparison", operation_id=op, spec=spec)
    operation = p7_pack_registry.get(op)
    frame = pd.DataFrame(dict(k=np.repeat(["a", "b", "c"], size),
                              x=np.tile([-1., 0., 1.], size)+np.repeat([0., gap, 1/3], size)))

    def execute(specification):
        request = operation.preflight(frame, input_request(op, specification))
        payload = operation.execute(frame, request)
        operation.validate_result(payload)
        return payload

    assert execute(spec)["evidence_digest"] == digest
    updated, = _normalize_steps(dict(changes=dict(steps=[step])))["changes"]["steps"]
    payload = execute(updated["spec"])["result"]
    pair = payload["comparisons"][0]
    log_p = pair.get("log_p_value") if not pair["p_value"] else math.log(pair["p_value"])
    assert log_p == pytest.approx(expected, abs=2e-12, rel=0)
    assert updated["spec"]["options"]["fit_policy_version"] == payload["fit_policy_version"] == 7
    assert spec["options"] == {} and execute(spec)["evidence_digest"] == digest
    if method == "games_howell" and size == 240:
        assert pair["welch_p_value"] is None
        assert abs(pair["welch_log_p_value"]+2739.47814331572) < 2e-12
    if method == "scheffe" and size == 240:
        assert payload["pooled_mean_square_error"] == 480/717
        assert log_p == -717/2 * math.log1p(gap**2/4)
        assert payload["omnibus"]["p_value"] is None
        assert payload["omnibus"]["log_p_value"] < -740
    if expected < -740:
        assert pair["p_value_display"] == "< 5e-324" and pair["reject"]
    with pytest.raises(ValueError, match="fit_policy_version"):
        execute(dict(spec, options={"fit_policy_version": 99}))

@pytest.mark.parametrize("k,df,q", [(80, 7, .1), (100, 1.5, .0001), (100, 99, .1), (100, 1_000_000, .0001)])
def test_large_families_respect_the_analytic_upper_bound_on_the_range_cdf(k, df, q):
    from scipy.special import gammaln
    from workbench.native_studentized_range import studentized_log_tail

    power = (k-1)/2
    log_bound = math.log(k) + (k-1)*math.log(q/math.sqrt(math.pi*df)) + gammaln(df/2+power)-gammaln(df/2)
    assert log_bound < math.log(math.ulp(1.)/4)
    assert abs(studentized_log_tail(q, k, df)) < 1e-12

@pytest.mark.parametrize("language", ["python", "r", "stata"])
def test_native_script_rechecks_large_df_tails_without_relying_on_the_f_cdf(language):
    from test_script_export_data_oracles import execute, fresh_directory
    from workbench.script_export import runtime
    from workbench.script_export.log_probabilities import check_tail
    from workbench.script_export.plan import ScriptStep, ScriptExport

    samples = [
        (1, 1000000, 38, -725.3425648875492),
        (3, 10000000, 40, -796.4723742279863),
        (9, 10000000, 40, -778.98978163566),
        (9, 10000000, 100, -4970.1480223898825),
    ]
    directory = fresh_directory()
    context = runtime.RenderContext(language)
    filename, start, finish = {
        "python": ("large.py", "record = {}", 'np.savetxt("actual.tsv",checks,fmt="%.17g")'),
        "r": ("large.R", "record <- list(log_p=list())", 'writeLines(sprintf("%.17g",unlist(checks)),"actual.tsv")'),
        "stata": ("large.do", 'file open measured using "actual.tsv", write text', "file close measured"),
    }[language]
    lines = [getattr(runtime, language.upper()+"_PRELUDE"), start]
    for i, (q, d, z, target) in enumerate(samples):
        key = f"test{i}"
        step = ScriptStep(key, "postestimation", "postestimation.wald", {"fit_policy_version": 7}, (),
                          expected={"statistics": {key: {"p_value": math.exp(target) or None}}})
        expressions = dict(value=str(z if q == 1 else z**2/q), df=str(d if q == 1 else q), p_value="computed")
        if q > 1:
            expressions["df_denominator"] = str(d)
        lines += check_tail(step, context, "record", key, target, "t" if q == 1 else "F", expressions)
        if language == "stata":
            lines.append("file write measured %26.17g (wb_log_p) _n")
    script = ScriptExport(language, filename, "\n".join([*lines, finish, ""]), (), (), ())
    code, _ = execute(script, directory)
    assert code == 0
    actual = np.loadtxt(directory/"actual.tsv")
    assert actual == pytest.approx([row[-1] for row in samples], abs=1e-10, rel=0)

def test_test_summary_distinguishes_an_established_bound_from_unavailable_results():
    from workbench.statistical_tests import summarize_statistical_tests

    def test_info(label, **tail):
        return dict(test_type="pearson_correlation", variables=["x", label], statistic=.9999,
                    source_id=label, **tail)

    rows = [test_info("no_information", p_value=None),
            test_info("test", p_value=.04),
            test_info("inconsistent", p_value=None, log_p_value=-4., p_value_display="< 5e-324"),
            test_info("bounded", p_value=None, log_p_value=-820., p_value_display="< 5e-324"),
            test_info("smaller", p_value=None, log_p_value=-1234., p_value_display="< 5e-324")]
    result = summarize_statistical_tests({"correlations": {"results": rows}}, "x")["y_related"]
    assert [t["source_id"] for t in result] == ["smaller", "bounded", "test", "no_information", "inconsistent"]
    assert all("p < 5e-324" in row["interpretation"] and row["p_value"] is None for row in result[:2])
    assert all("unavailable" in row["interpretation"] for row in result[-2:])


@pytest.mark.parametrize("correction", ["tukey", "bonferroni"])
@pytest.mark.parametrize("offset", [2**50, 2**53, -2**60])
def test_posthoc_is_invariant_to_a_representable_common_origin(correction, offset):
    from workbench.statistical_test_kernels import posthoc_anova

    groups = {"a": [1, 3, 1, 2, 4], "b": [3, 3, 4, 2, 4], "c": [2, 1, 2, 3, 5]}
    left = posthoc_anova(groups, correction=correction)
    moved = posthoc_anova({k: np.array(g)+offset for k,g in groups.items()}, correction=correction)
    keys = ("p_value", "statistic", "mean_difference", "ci_low", "ci_high")
    for a,b in zip([left, *left["comparisons"]], [moved, *moved["comparisons"]], strict=True):
        for key in keys:
            if key in a:
                assert b[key] == pytest.approx(a[key], rel=1e-13, abs=0)
        if "effect_size" in a:
            assert b["effect_size"]["value"] == pytest.approx(a["effect_size"]["value"], rel=1e-13, abs=0)

@pytest.mark.parametrize("method", ["games_howell", "scheffe"])
def test_pack_adjustments_preserve_integer_differences_before_the_first_cast(method):
    from workbench.agent.operations import _normalize_steps
    from workbench.research_contracts import input_request
    from workbench.services.pack_registry import p7_pack_registry

    op = "multiple_comparisons." + method
    spec = dict(input_mode="typed", column_bindings=dict(group="k", value="x"), options={})
    step = dict(step_id="comparison", operation_id=op, spec=spec)
    operation = p7_pack_registry.get(op)
    updated, = _normalize_steps(dict(changes=dict(steps=[step])))["changes"]["steps"]
    request = input_request(op, updated["spec"])
    frame = pd.DataFrame(dict(k=np.repeat(["a", "b", "c"], 5), x=[1, 3, 1, 2, 4, 3, 3, 4, 2, 4, 2, 1, 2, 3, 5]))

    def first(data):
        result = operation.execute(data, operation.preflight(data, request))
        return result["result"]["comparisons"][0]

    ref = first(frame)
    for shift in (2**50, 2**53, -2**60):
        row = first(frame.assign(x=frame.x+shift))
        assert row["mean_difference"] == pytest.approx(-1., abs=1e-14, rel=0)
        assert row["p_value"] == pytest.approx(ref["p_value"], abs=0, rel=1e-13)
        assert row["confidence_interval"] == pytest.approx(ref["confidence_interval"], abs=0, rel=1e-13)


def test_manual_test_report_preserves_bound_support_for_raw_adjusted_and_pairwise_probabilities(tmp_path):
    from workbench.report_research import research_draft
    from workbench.services.manual_reports import build_manual_report_draft
    from workbench.services.manual_report_text import render_values

    frame = pd.DataFrame(dict(x=np.repeat([1, 2, 3], 240),
                              y=np.tile([-1., 0., 1.], 240)+np.repeat([0., 500., 1/3], 240)))
    run, _ = analysis(tmp_path, frame, covariance="unadjusted")
    draft = build_manual_report_draft(run)
    facts = draft["facts"]
    shown = "< 5e-324"
    bounded = [f for f in facts if f["field"].startswith("statistical_evidence/") and f["value"] == shown]
    assert len(bounded) == 12
    assert any("comparisons/" in f["field"] for f in bounded)
    assert any("p_value_corrected_display" in f["field"] for f in bounded)
    text = render_values(draft["text"], {f["id"]: f for f in facts})
    assert text.count(shown) == len(bounded)
    assert "No usable within-group variation" in text
    for field in ["log_p_value", "log_p_value_corrected"]:
        forged = [dict(f, value=-2.) if f["field"].endswith("/"+field) else f for f in facts]
        repaired = research_draft(forged, draft["limitations"], draft["figures"])
        remaining = sum(f["field"].endswith("/"+field.removeprefix("log_")+"_display") for f in bounded)
        assert render_values(repaired, {f["id"]: f for f in forged}).count(shown) == len(bounded)-remaining

def test_composed_statistical_requests_pin_the_rule_but_earlier_named_tests_keep_legacy_rounding():
    from workbench.agent.operations import _normalize_steps
    from workbench.services.workflow_capability_registry import workflow_capability_registry

    op = "test.evidence"
    spec = dict(input_mode="frame", column_bindings={"columns": ["x", "y"]}, options={})
    step = dict(step_id="comparisons", operation_id=op, spec=spec)
    operation = workflow_capability_registry().require(op)
    frame = pd.DataFrame(dict(x=np.repeat([1, 2, 3], 30), y=np.tile([-1., 0., 1.], 30)+np.repeat([0., 10., 1/3], 30)))

    def payload(specification):
        _, execution = operation.execute_with_context(frame, dict(specification, operation_id=op))
        return execution.payload["result"]

    def pair(result):
        return next(row for row in result["results"] if row["test_id"] == "anova_posthoc:y:x")["comparisons"][0]

    old = payload(spec)
    assert pair(old)["p_value"] == 0. and "fit_policy_version" not in old
    current, = _normalize_steps(dict(changes=dict(steps=[step])))["changes"]["steps"]
    saved = payload(current["spec"])
    assert current["spec"]["options"]["fit_policy_version"] == saved["fit_policy_version"] == 7
    assert pair(saved)["p_value"] > 0
    assert payload(spec) == old
    with pytest.raises(ValueError, match="fit_policy_version"):
        payload(dict(spec, options={"fit_policy_version": False}))


def test_across_group_holm_and_bh_count_bounded_probabilities_but_not_missing_tests():
    from workbench.combinators.by_group import adjust_across_groups

    tests = [dict(test_id="effect", p_value=p) for p in [None, .026, .6, None]]
    tests[0].update(log_p_value=-810., p_value_display="< 5e-324")
    adjust_across_groups(tests)
    for row in tests:
        assert row["groups_in_adjustment"] == 3
    for method in ("holm", "bh"):
        key = "p_value_" + method + "_across_groups"
        assert tests[0][key] is None and tests[0][key+"_display"] == "< 5e-324"
        assert tests[0]["log_"+key] == -810.+math.log(3)
        assert tests[3][key] is None and key+"_display" not in tests[3]
    assert tests[1]["p_value_holm_across_groups"] == pytest.approx(.052, abs=0, rel=1e-14)
    assert tests[1]["p_value_bh_across_groups"] == pytest.approx(.039, abs=0, rel=1e-14)

def test_distinct_levels_with_the_same_display_text_keep_every_observation_and_pair():
    from workbench.statistical_test_kernels import posthoc_anova
    from workbench.statistical_test_pairs import _anova
    from workbench.statistical_test_evidence import _finite_groups
    from workbench.services.pack_registry import p7_pack_registry

    groups = {7: [1., 3., 1., 2., 4.], "7": [3., 3., 4., 2., 4.], '"7"': [2., 1., 2., 3., 5.]}
    labels = [key for key in groups for _ in groups[key]]
    frame = pd.DataFrame({"label": labels, "amount": np.concatenate(list(groups.values()))})
    row = posthoc_anova(groups, correction="tukey")
    assert row["nobs"] == 15 and len(row["comparisons"]) == 3
    assert row["statistic"] == pytest.approx(.8085106382978716, rel=1e-14)
    prepared, samples = _finite_groups(frame, "amount", "label")
    assert len(set(prepared)) == len(samples) == 3
    row = _anova(frame, "amount", "label")
    assert set(row["groups"]) == set(prepared)
    assert row["statistic"] == pytest.approx(.8085106382978716, rel=1e-14)
    request = dict(operation_id="multiple_comparisons.scheffe", input_mode="typed",
                   column_bindings=dict(group="label",value="amount"), options=dict(fit_policy_version=7))
    op = p7_pack_registry.get(request["operation_id"])
    result = op.execute(frame, op.preflight(frame, request))
    assert result["n_observations"] == 15
    assert set(result["group_names"]) == set(prepared)
    assert len(result["result"]["comparisons"]) == 3

@pytest.mark.parametrize("bad", [[99.], [1., np.inf]])
def test_an_omitted_group_cannot_be_published_as_the_complete_anova(bad):
    from workbench.statistical_test_pairs import _anova
    from workbench.statistical_test_evidence import _build_advanced_evidence_results

    values = [1., 3., 2., 8., 7., 9., 4., 6., 5., *bad]
    frame = pd.DataFrame({"outcome": values, "site": list("aaabbbccc")+["last"]*len(bad)})
    row = _anova(frame, "outcome", "site")
    evidence = _build_advanced_evidence_results(frame, numeric=["outcome"], categorical=["site"],
                                                 reference_means=None, paired_columns=None)
    comparison = next(r for r in evidence if r["test_type"] == "anova_posthoc")
    for result in (row, comparison):
        assert result["p_value"] is None and result["statistic"] is None
        assert result["nobs"] == len(values)
        assert all(s in result["inference_unavailable_reason"] for s in ("site", "outcome", "last"))
        json.dumps(result, allow_nan=False)
    assert not comparison.get("comparisons")
    from workbench.engine.packs.anova.estimation import _posthoc
    with pytest.raises(ValueError, match="outcome.*site.*last"):
        _posthoc(frame, y="outcome", categorical=["site"], correction="tukey")
    assert not any(r["test_type"] in {"eta_squared","omega_squared","levene","bartlett"} for r in evidence)

@pytest.mark.parametrize("path", ["model", "groups", "kernel", "pack"])
def test_group_statistics_refuse_complex_measurements_before_float_conversion(path):
    from workbench.engine.packs.anova.estimation import _posthoc
    from workbench.services.pack_registry import p7_pack_registry
    from workbench.statistical_test_kernels import posthoc_anova
    from workbench.statistical_test_pairs import _anova

    frame = pd.DataFrame({"site": list("aaabbb"), "amount": np.arange(6) + 2j})
    request = dict(operation_id="multiple_comparisons.scheffe", input_mode="typed",
                   column_bindings=dict(group="site", value="amount"), options=dict(fit_policy_version=7))
    op = p7_pack_registry.get(request["operation_id"])
    with pytest.raises((ValueError, TypeError), match="(amount|group a).*complex.*real"):
        if path == "model":
            _posthoc(frame, y="amount", categorical=["site"], correction="tukey")
        elif path == "groups":
            _anova(frame, "amount", "site")
        elif path == "kernel":
            posthoc_anova({k: v.to_numpy() for k, v in frame.groupby("site").amount}, correction="bonferroni")
        else:
            op.execute(frame, op.preflight(frame, request))

def _check_tail_magnitude(row, expected):
    probability = math.exp(expected)
    if probability:
        assert row["p_value"] == pytest.approx(probability, abs=math.ulp(probability), rel=1e-11)
    else:
        assert row["p_value"] is None and row["p_value_display"] == "< 5e-324"
    assert row["log_p_value"] == pytest.approx(expected, rel=0, abs=1e-10)
    json.dumps(row, allow_nan=False)


@pytest.mark.parametrize("gap", [10**5, 10**8, 10**9, 10**12])
def test_group_decomposition_keeps_small_within_group_spread(gap):
    from workbench.statistical_test_kernels import posthoc_anova
    from workbench.statistical_test_pairs import _anova

    base = np.tile([-1., 0., 1.], 10)
    groups = dict(a=base, b=base+gap, c=base-gap)
    frame = pd.DataFrame(dict(y=np.concatenate(list(groups.values())), arm=np.repeat(list(groups), 30)))
    expected = 43.5*gap**2
    for row in [_anova(frame, "y", "arm"), posthoc_anova(groups, correction="tukey"),
                posthoc_anova(groups, correction="bonferroni")]:
        assert row["statistic"] == pytest.approx(expected, rel=1e-14)
        _check_tail_magnitude(row, -43.5*math.log1p(gap**2))


@pytest.mark.parametrize("offset", [0, 2**53, -2**60])
def test_standalone_effects_share_the_membership_and_units_of_the_omnibus(offset):
    from workbench.statistical_test_kernels import eta_squared, omega_squared

    groups = {k: np.array(x)+offset for k, x in zip([2, "2", '"2"'],
              [[1,3,1,2,4], [3,3,4,2,4], [2,1,2,3,5]], strict=True)}
    for effect, expected in [(eta_squared(groups), .11875), (omega_squared(groups), -6/229)]:
        assert effect["nobs"] == 15
        assert effect["value"] == pytest.approx(expected, rel=1e-13, abs=0)


@pytest.mark.parametrize("power", [-900, -300, 300, 900])
@pytest.mark.parametrize("case", ["one", "paired", "two", "effect", "tukey", "bonferroni", "games_howell"])
def test_group_inference_keeps_statistics_and_restores_units_across_exponents(power, case):
    from workbench.statistical_test_kernels import one_sample_t_test, paired_t_test, cohens_d, posthoc_anova
    from workbench.statistical_test_pairs import _welch_t_test
    from workbench.engine.packs.multiple_comparisons import run_games_howell

    def result(unit):
        left = np.array([1., 3., 2., 1., 2.])*unit
        right = left + 2*unit
        if case == "one":
            return one_sample_t_test(left, population_mean=0)
        if case == "paired":
            return paired_t_test(left, np.zeros_like(left))
        if case == "two":
            return _welch_t_test(pd.DataFrame(dict(x=np.r_[left, right], g=list("aaaaabbbbb"))), "x", "g")
        if case == "effect":
            return cohens_d(left, right)
        groups = dict(a=left, b=right, c=left+unit)
        if case == "games_howell":
            return run_games_howell(groups, fit_policy_version=7)["result"]["comparisons"][0]
        return posthoc_anova(groups, correction=case)

    unit = math.ldexp(1., power)
    base, moved = result(1.), result(unit)
    json.dumps(moved, allow_nan=False)
    for a, b in zip([base, *base.get("comparisons", [])], [moved, *moved.get("comparisons", [])], strict=True):
        for key in ("value", "statistic", "p_value", "degrees_of_freedom", "welch_p_value"):
            if key in a:
                assert b[key] == pytest.approx(a[key], rel=1e-13, abs=0)
        for key in ("mean_difference", "ci_low", "ci_high", "pooled_sd", "standard_error"):
            if key in a:
                assert b[key]/unit == pytest.approx(a[key], rel=1e-13, abs=0)
        if "confidence_interval" in a:
            interval = a["confidence_interval"]
            for key in (("estimate","lower","upper","std_error") if isinstance(interval, dict) else (0,1)):
                assert b["confidence_interval"][key]/unit == pytest.approx(interval[key], rel=1e-13, abs=0)


@pytest.mark.parametrize("n", [1900, 3000])
def test_large_signed_rank_retains_the_asymptotic_probability(n):
    from workbench.statistical_test_kernels import wilcoxon_signed_rank

    row = wilcoxon_signed_rank(np.arange(1., n+1.), np.zeros(n))
    z = math.sqrt(1.5*n*(n+1)/(2*n+1))
    _check_tail_magnitude(row, math.log(2)+stats.norm.logsf(z))


@pytest.mark.parametrize("n", [960, 1300])
@pytest.mark.parametrize("native", [False, True])
def test_large_rank_groups_retain_continuity_and_tail_support(n, native):
    from workbench.statistical_test_pairs import _mann_whitney_u, _kruskal_wallis
    from workbench.stats_v2 import rank_test

    split = pd.DataFrame(dict(value=np.arange(2*n), group=np.repeat(["a","b"],n)))
    kernel = rank_test if native else None
    u = _mann_whitney_u(split, "value", "group", rank_kernel=kernel)
    z = (n*n-1)/2/math.sqrt(n*n*(2*n+1)/12)
    _check_tail_magnitude(u, math.log(2)+stats.norm.logsf(z))
    k = _kruskal_wallis(split, "value", "group", rank_kernel=kernel)
    _check_tail_magnitude(k, math.log(2)+stats.norm.logsf(math.sqrt(3*n*n/(2*n+1))))


@pytest.mark.parametrize("n", [172, 200])
@pytest.mark.parametrize("reversals", [0, 1])
@pytest.mark.parametrize("native", [False, True])
def test_nearly_concordant_orders_keep_the_exact_permutation_tail(n, reversals, native):
    from workbench.statistical_test_pairs import _rank_correlations
    from workbench.stats_v2 import rank_correlations

    x = np.arange(n)
    y = x.copy()
    if reversals:
        y[:2] = y[1::-1]
    row = _rank_correlations(pd.DataFrame(dict(a=x,b=y)), "a", "b",
                             rank_kernel=rank_correlations if native else None)[1]
    _check_tail_magnitude(row, math.log(2*(n if reversals else 1))-math.lgamma(n+1))


@pytest.mark.parametrize("n", [1700, 2100])
@pytest.mark.parametrize("native", [False, True])
def test_tied_concordant_orders_use_the_tie_adjusted_normal_tail(n, native):
    from workbench.statistical_test_pairs import _rank_correlations
    from workbench.stats_v2 import rank_correlations

    x = np.repeat(np.arange(n), 2)
    row = _rank_correlations(pd.DataFrame(dict(a=x,b=-x)), "a", "b",
                             rank_kernel=rank_correlations if native else None)[1]
    m = 2*n*(2*n-1)
    variance = (m*(4*n+5)-36*n)/18+2*n*n/m
    z = (m/2-n)/math.sqrt(variance)
    _check_tail_magnitude(row, math.log(2)+stats.norm.logsf(z))


@pytest.mark.parametrize("n", [720, 1000])
def test_contingency_tables_keep_the_corrected_chi_square_probability(n):
    from workbench.statistical_test_pairs import _chi_square
    from workbench.stats_v2 import chi_square

    table = pd.DataFrame([[n,1],[1,n]])
    z = math.sqrt(2*(n-2)**2/(n+1))
    for kernel in [None, chi_square]:
        row = _chi_square(table, "a", "b", kernel=kernel)
        _check_tail_magnitude(row, math.log(2)+stats.norm.logsf(z))


@pytest.mark.parametrize("n", [522, 702])
@pytest.mark.parametrize("extra", [0, 1])
def test_fisher_keeps_probability_ordering_in_both_extreme_tails(n, extra):
    from workbench.statistical_test_pairs import _fisher_exact

    table = pd.DataFrame([[n,1],[1,n+extra]])
    a, b = n+1, n+1+extra
    support = [math.comb(a, k)*math.comb(b, a-k) for k in range(a+1)]
    expected = math.log(sum(value for value in support if value <= support[n]))-math.log(math.comb(a+b, a))
    for shifted in (table, table.iloc[::-1], table.iloc[:,::-1]):
        _check_tail_magnitude(_fisher_exact(shifted, "a", "b"), expected)

@pytest.mark.parametrize("n", [600, 1200])
def test_variance_tests_keep_supported_tails_and_rescale_before_squaring(n):
    from workbench.statistical_test_kernels import variance_and_normality_tests

    values = np.tile([-1., 1., -.5, .5], n//4)
    groups = {"x": values, "y": 10*values}
    for unit in [1., 2.**-900, 2.**900]:
        levene, bartlett, _ = variance_and_normality_tests({k: v*unit for k,v in groups.items()})
        f = 9*(n-1)*81/101
        chi = (n-1)*(2*math.log(101/2)-math.log(100))/(1+.5/(n-1))
        assert levene["statistic"] == pytest.approx(f, rel=1e-13)
        assert bartlett["statistic"] == pytest.approx(chi, rel=1e-13)
        for row, logged in [(levene, math.log(2)+stats.t.logsf(math.sqrt(f),2*n-2)),
                            (bartlett, math.log(2)+stats.norm.logsf(math.sqrt(chi)))]:
            if math.isfinite(logged) and logged > -700:
                assert row["p_value"] == pytest.approx(math.exp(logged), rel=1e-11, abs=0)
            else:
                assert row["p_value"] is None and row["log_p_value"] < -700
                assert row["p_value_display"] == "< 5e-324"


@pytest.mark.parametrize("power", [-900, 900])
def test_scheffe_rejects_unrepresentable_original_mse_with_a_remedy(power):
    from workbench.engine.packs.multiple_comparisons import run_scheffe

    values = np.arange(6)*math.ldexp(1., power)
    with pytest.raises(ValueError, match="baseline.*variant.*[Rr]escale"):
        run_scheffe({"baseline": values, "variant": values*2}, fit_policy_version=7)

def test_parallel_rank_completion_never_uses_a_new_policy_for_old_runs():
    from concurrent.futures import ThreadPoolExecutor
    from workbench.statistical_test_pairs import _rank_correlations

    x = np.arange(200)
    frame = pd.DataFrame(dict(a=x, b=x))
    for policy in (1, 6, 7):
        with result_versions.applying_fit_policy(dict(fit_policy_version=policy)):
            direct = _rank_correlations(frame, "a", "b")[1]
            with ThreadPoolExecutor(max_workers=1) as pool:
                job = _rank_correlations(frame, "a", "b", kendall_pool=pool)[1]
                assert job.result() == direct
        if policy < 7:
            assert direct["p_value"] == 0. and "log_p_value" not in direct
        else:
            _check_tail_magnitude(direct, math.log(2)-math.lgamma(len(x)+1))


def _rank_step(operation, frame, columns, *, new=True, **settings):
    from workbench.agent.operations import _normalize_steps
    from workbench.research_contracts import input_request
    from workbench.services.pack_registry import p7_pack_registry

    operation_id = "nonparametric." + operation
    spec = dict(input_mode="typed", column_bindings=columns, options=settings)
    op = p7_pack_registry.get(operation_id)
    if new:
        step = dict(step_id="compare", operation_id=operation_id, spec=spec)
        updated, = _normalize_steps(dict(changes=dict(steps=[step])))["changes"]["steps"]
        spec = updated["spec"]
        assert "fit_policy_version" not in settings
    request = op.preflight(frame, input_request(operation_id, spec))
    payload = op.execute(frame, request)
    op.validate_result(payload)
    return payload


@pytest.mark.parametrize("n", [12, 720, 1000])
def test_repeated_conditions_keep_one_block_per_row_and_a_chi_square_tail(n):
    import hashlib

    x = np.arange(n)
    frame = pd.DataFrame(dict(x=x, y=x+1, z=x+2))
    bindings = dict(columns=list(frame))
    if n == 12:
        legacy = _rank_step("friedman", frame, bindings, new=False)
        assert hashlib.sha256(json.dumps(legacy, sort_keys=True).encode()).hexdigest() == (
            "1f1f93f0a6b6bcdc77aa7abbf6dde574c9891bd0d926b72c8a4701093ab1a250")
    row = _rank_step("friedman", frame, bindings)["result"]
    assert row["shape"] == dict(blocks=n, conditions=3)
    assert row["inference"]["degrees_of_freedom"] == 2
    assert row["fit_policy_version"] == 7 and row["statistic"] == 2*n
    if n == 12:
        assert row["p_value"] == pytest.approx(math.exp(-n), rel=1e-14, abs=0)
    else:
        _check_tail_magnitude(row, -n)


@pytest.mark.parametrize("method,n,digest", [
    ("mann_whitney", 960, "f56cca847bde1b2721bf051f446eaf1f75ab37cbe115f4d3c9747044c80bf6db"),
    ("kruskal_wallis", 960, "2ed61540f1727f0370a55cec7c005340a06d5c109aa0cee890af7746cb64e67e"),
    ("wilcoxon_signed_rank", 1900, "95914056383c00c1b0c006ff6a1a494cfd446d1245a04d3b50fef9d43ae43c65"),
    ("spearman", 1200, "958d5c4eff9902a6139eddb5ad88c334ce3520d0ab4d28290f901f2b110d89d4"),
    ("kendall", 172, "69e29b5335c176aaef80c36bff0486c5b3c535bddba373afadc79902e8f3bbef"),
])
def test_rank_steps_and_automatic_tests_keep_their_declared_probability_laws(method, n, digest):
    import hashlib

    x = np.arange(n)
    bindings = dict(x="x", y="y")
    if method == "mann_whitney":
        frame = pd.DataFrame(dict(x=x, y=n+x))
        z = (n*n-1)/2/math.sqrt(n*n*(2*n+1)/12)
        logged = math.log(2)+stats.norm.logsf(z)
    elif method == "kruskal_wallis":
        frame = pd.DataFrame(dict(x=np.arange(2*n), g=np.repeat(["a", "b"], n)))
        bindings = dict(value="x", group="g")
        logged = math.log(2)+stats.norm.logsf(math.sqrt(3*n*n/(2*n+1)))
    elif method == "wilcoxon_signed_rank":
        frame = pd.DataFrame(dict(x=x+1., y=np.zeros(n)))
        z = (n*(n+1)/4-.5)/math.sqrt(n*(n+1)*(2*n+1)/24)
        logged = math.log(2)+stats.norm.logsf(z)
    elif method == "spearman":
        from workbench.statistical_test_pairs import _rank_correlations

        frame = pd.DataFrame(dict(x=x, y=x+2*(x%13)))
        logged = _rank_correlations(frame, "x", "y")[0]["log_p_value"]
    else:
        frame = pd.DataFrame(dict(x=x, y=-x))
        logged = math.log(2)-math.lgamma(n+1)
    old = _rank_step(method, frame, bindings, new=False)
    assert hashlib.sha256(json.dumps(old, sort_keys=True).encode()).hexdigest() == digest
    row = _rank_step(method, frame, bindings)["result"]
    _check_tail_magnitude(row, logged)
    assert row["fit_policy_version"] == 7


@pytest.mark.parametrize("alternative", ["less", "greater"])
@pytest.mark.parametrize("method", ["mann_whitney", "wilcoxon_signed_rank"])
def test_directed_rank_comparisons_use_the_supported_one_sided_tail(method, alternative):
    n = 1900
    x = np.arange(1., n+1)
    if method == "wilcoxon_signed_rank":
        y = np.zeros(n)
        z = (n*(n+1)/4-.5)/math.sqrt(n*(n+1)*(2*n+1)/24)
    else:
        y = x-n
        z = (n*n-1)/2/math.sqrt(n*n*(2*n+1)/12)
    left, right = (x, y) if alternative == "greater" else (y, x)
    row = _rank_step(method, pd.DataFrame(dict(x=left, y=right)), dict(x="x", y="y"),
                     alternative=alternative)["result"]
    _check_tail_magnitude(row, stats.norm.logsf(z))


def test_group_residuals_are_not_rounded_through_sample_variance():
    from workbench.statistical_test_kernels import posthoc_anova

    groups = {str(i): np.tile(np.arange(4.), 3)+i for i in range(3)}
    result = posthoc_anova(groups, correction="bonferroni")
    assert result["statistic"] == (24/2)/(45/33) == 8.8
    assert result["p_value"] == 0.0008649609084088763


@pytest.mark.parametrize("method,n", [("mann_whitney", 520), ("wilcoxon_signed_rank", 1030)])
@pytest.mark.parametrize("alternative", ["two-sided", "less", "greater"])
def test_exact_rank_endpoints_have_positive_permutation_mass(method, n, alternative):
    x = np.arange(1., n+1)
    if method == "mann_whitney":
        y = x+n
        count = math.comb(n*2, n)
    else:
        y = 2*x
        count = 2**n
    row = _rank_step(method, pd.DataFrame(dict(x=x, y=y)), dict(x="x", y="y"),
                     method="exact", alternative=alternative)["result"]
    assert row["inference"]["method"] == "exact"
    if alternative == "greater":
        assert row["p_value"] == 1
    else:
        _check_tail_magnitude(row, math.log(2 if alternative == "two-sided" else 1)-math.log(count))


@pytest.mark.parametrize("method", ["kendall", "spearman", "kruskal_wallis", "mann_whitney",
                                    "wilcoxon_signed_rank", "friedman"])
def test_rank_adapters_use_exact_measurement_order_before_double_conversion(method):
    x = np.arange(20)
    bindings = dict(x="x", y="y")
    frame = pd.DataFrame(dict(x=x, y=(x*3)%8))
    if method == "kruskal_wallis":
        frame = pd.DataFrame(dict(x=x, label=np.tile(np.array([1, "1", "01", 2], dtype=object), 5)))
        bindings = dict(value="x", group="label")
    elif method == "friedman":
        frame["z"] = (x+2)%7
        bindings = dict(columns=list(frame))
    def sample(origin):
        value = frame.copy()
        for column in frame.columns:
            if column != "label":
                value[column] += origin
        return _rank_step(method, value, bindings)["result"]
    base = sample(0)
    assert sample(2**55) == base
    assert base["fit_policy_version"] == 7


def test_tied_kendall_variants_share_the_permutation_score_for_the_normal_tail():
    n = 1700
    x = np.repeat(np.arange(n), 2)
    y = -(x//2)
    frame = pd.DataFrame(dict(x=x, y=y))
    b, c = [_rank_step("kendall", frame, dict(x="x", y="y"), variant=v)["result"] for v in ("b", "c")]
    assert b["statistic"] != c["statistic"]
    m = len(x)*(len(x)-1)
    variance = (m*(2*len(x)+5)-18*n-12*13*n/2)/18+2*n*(3*n)/m
    score = m//2-3*n
    for row in (b, c):
        _check_tail_magnitude(row, math.log(2)+stats.norm.logsf(score/math.sqrt(variance)))


@pytest.mark.parametrize("pairs", [False, True])
def test_friedman_rejects_too_few_conditions_and_lists_the_selected_columns(pairs):
    frame = pd.DataFrame(dict(baseline=np.arange(8), visit=np.arange(8)+1))
    if not pairs:
        frame["final"] = frame.baseline
        frame["visit"] = frame.baseline
    with pytest.raises(ValueError, match="baseline.*visit.*(condition|variation)"):
        _rank_step("friedman", frame, dict(columns=list(frame)))


@pytest.mark.parametrize("zero", ["wilcox", "pratt", "zsplit"])
def test_signed_rank_scale_is_independent_of_absolute_zero_thresholds(zero):
    x = np.arange(0., 3000.)
    def run(unit):
        frame = pd.DataFrame(dict(x=x*unit, y=np.zeros_like(x)))
        return _rank_step("wilcoxon_signed_rank", frame, dict(x="x", y="y"), zero_method=zero)["result"]
    raw = run(1.)
    assert run(2.**-900) == raw == run(2.**900)
    assert raw["p_value"] is None and raw["log_p_value"] < -1000


@pytest.mark.parametrize("method,n", [("mann_whitney", 520), ("wilcoxon_signed_rank", 1030)])
def test_unverifiable_large_exact_allocations_refuse_before_returning_a_false_zero(method, n):
    x = np.arange(1., n+1)
    y = x+n if method == "mann_whitney" else x*2
    if method == "mann_whitney":
        x[-1], y[0] = y[0], x[-1]
    else:
        y[0] = 0
    with pytest.raises(ValueError, match="x.*y.*asymptotic"):
        _rank_step(method, pd.DataFrame(dict(x=x, y=y)), dict(x="x", y="y"), method="exact")


@pytest.mark.parametrize("n", [12, 720, 1000])
@pytest.mark.parametrize("tied", [False, True])
def test_repeated_rank_sums_keep_ties_and_near_balance_without_cancellation(n, tied):
    x = np.arange(n)
    frame = pd.DataFrame({str(j): (x+j)//2 if tied else 3*x+(x+j)%3 for j in range(3)})
    expected = 1.5*n if tied else (2/n if n%3 else 0.)
    for sample in (frame, frame.iloc[::-1, ::-1]):
        row = _rank_step("friedman", sample, dict(columns=list(sample)))["result"]
        assert row["statistic"] == expected
        assert row["shape"] == dict(blocks=n, conditions=3)
        if expected >= 1500:
            _check_tail_magnitude(row, -expected/2)
        else:
            assert row["p_value"] == pytest.approx(math.exp(-expected/2), abs=0, rel=1e-13)


@pytest.mark.filterwarnings("error::RuntimeWarning")
@pytest.mark.parametrize("kind", ["empty", "constant", "missing", "complex"])
@pytest.mark.parametrize("method", ["mann_whitney", "kruskal_wallis", "friedman", "wilcoxon_signed_rank", "kendall", "spearman"])
def test_unusable_rank_inputs_name_the_measurement_and_do_not_publish_results(method, kind):
    x = np.arange(8.)
    if kind == "empty":
        x = x[:0]
    elif kind == "constant":
        x[:] = 1
    elif kind == "missing":
        x[0] = np.nan
    else:
        x = x+2j
    frame = pd.DataFrame(dict(height=x, weight=x))
    bindings = dict(x="height", y="weight")
    if method == "friedman":
        frame["depth"] = x
        bindings = dict(columns=list(frame))
    if method == "kruskal_wallis":
        frame["arm"] = np.tile(["a", "b"], len(x)//2)
        bindings = dict(group="arm", value="height")
    if method == "mann_whitney" and kind == "constant":
        row = _rank_step(method, frame, bindings, method="permutation", n_resamples=199, seed=17)["result"]
        assert row["p_value"] == 1. and row["statistic"] == 32
        assert row["inference"]["method"] == "permutation_plus_one"
    with pytest.raises(ValueError, match="height"):
        _rank_step(method, frame, bindings)

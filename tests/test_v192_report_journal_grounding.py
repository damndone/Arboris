import json
import pytest
from test_report_quality import _complete_report, _journal_packet
from workbench.report_contract import validate_report_packet
from workbench.report_quality import validate_report_response_quality
from workbench.orchestrator import run_workflow
from workbench.projects import create_project
from copy import deepcopy
from pathlib import Path
from test_manual_reports import draft, post, report_case, request_for
from workbench.artifacts import register_artifact, write_json
from workbench.projects import create_run
from workbench.report_research import research_draft
from workbench.services.manual_report_text import render_values


@pytest.fixture
def packet():
    packet = _journal_packet()
    packet["fact_table"][0].update(field="coefficient/x/estimate",value=1.25)
    packet["fact_table"][1].update(field="coefficient/x/p_value",value=.004)
    packet["fact_table"].append({"id":"c3","field":"model/nobs","value":24})
    return validate_report_packet(packet)


def check(text, packet):
    return validate_report_response_quality(text, packet)


def control():
    return _complete_report().replace("2.0 [[c:c1]]","1.25 [[c:c1]]").replace("0.01 [[c:c2]]","0.004 [[c:c2]]")


def test_journal_requires_number_from_its_own_source(packet):
    valid = control()
    assert check(valid,packet).is_exportable
    for bad in ["976.54 [[c:c1]]", "0.004 [[c:c1]]", "-1.25 [[c:c1]]", "24 [[c:c1]]"]:
        result = check(valid.replace("1.25 [[c:c1]]",bad),packet)
        assert "numeric_value_mismatch" in [v.code for v in result.violations]
    assert check(valid.replace("p 0.004 [[c:c2]]","p < 0.01 [[c:c2]]"),packet).is_exportable
    assert not check(valid.replace("p 0.004 [[c:c2]]","p < 0.001 [[c:c2]]"),packet).is_exportable


def test_journal_requires_displayed_estimate_in_results_and_no_raw_hash(packet):
    valid = control()
    weak = valid.replace("estimate 1.25 [[c:c1]]","sample size 24 [[c:c3]]")
    assert "principal_result_missing" in [v.code for v in check(weak,packet).violations]
    weak += "\n\nCitation with no displayed estimate [[c:c1]]."
    assert not check(weak,packet).is_exportable
    polluted = valid + "\n\n## Evidence index\n- sha256:"+"a1"*32
    assert "raw_digest_in_prose" in [v.code for v in check(polluted,packet).violations]


def test_journal_binding_applies_to_chinese_adjacent_text_and_headings(packet):
    for extra in ["\n\n估计值976.54 [[c:c1]]。","\n\n### Coefficient 976.54 [[c:c1]]"]:
        assert not check(control()+extra,packet).is_exportable


def test_direct_save_and_archived_export_use_the_same_evidence_gate(tmp_path):
    from fastapi.testclient import TestClient
    from workbench.app import app
    from workbench.projects import create_project, create_run
    from workbench.report_store import save_ai_report

    client = TestClient(app, base_url="http://localhost")
    project = create_project(tmp_path, "journal")
    run = create_run(project.root, mode="auto")
    route = f"/runs/{run.run_id}"
    params = {"project_root":str(project.root)}
    facts = [{"id":"c1","field":"coef:x","value":1.25},{"id":"c2","field":"coef_p:x","value":.004}]
    false = control().replace("1.25 [[c:c1]]","976.54 [[c:c1]]").replace("[[fig:coef_plot]]","")
    payload = {"id":"rpt_preserved","generatedAt":"2026-11-28T00:00:00Z","instruction":"Report",
               "text":false,"scope":{"run_id":run.run_id},"figures":[],"excluded_fact_ids":[],"facts":facts,
               "report_standard":"journal_full_v1"}
    saved = client.post(route+"/ai-reports",params=params,json=payload)
    assert saved.status_code == 422
    save_ai_report(run.root, payload)
    original = (run.root/"reports/ai_report_rpt_preserved.json").read_bytes()
    history = client.get(route+"/ai-reports",params=params)
    assert history.json()["reports"][0]["text"] == false
    export = client.post(route+"/report/export",params={**params,"format":"html"},
                         json={"report_id":payload["id"],"markdown":false,"figures":[]})
    assert export.status_code == 422 and "numeric_value_mismatch" in export.text
    assert original == (run.root/"reports/ai_report_rpt_preserved.json").read_bytes()


def test_principal_results_keep_input_order_and_prefer_estimates():
    from workbench.report_quality import principal_result_facts
    estimate = {"id":"slope","field":"coef:x","value":0.25}
    second = {"id":"second","field":"coefficient/y/estimate","value":-0.5}
    stat = {"id":"test","field":"statistical_evidence/results/0/statistic","value":3.2}
    forecast = {"id":"forecast","field":"ts:forecast:conditional_variance","value":.04}
    missing = {"id":"unavailable","field":"coef:z","value":None}
    sample = {"id":"size","field":"model/nobs","value":24}
    assert principal_result_facts(iter([forecast, second, missing, stat, sample, estimate])) == (second, estimate)
    assert principal_result_facts(iter([forecast, missing, sample, stat])) == (forecast, stat)
    assert principal_result_facts([sample]) == ()


def test_journal_requires_selected_post_estimation_estimate_in_results():
    selected = _journal_packet()
    selected["fact_table"] = [
        {"id": "c1", "field": "post_estimation:compare:estimate", "value": 0.05},
        {"id": "c2", "field": "post_estimation:compare:std_error", "value": 0.01},
    ]
    contract = validate_report_packet(selected)
    valid = _complete_report().replace("2.0 [[c:c1]]", "0.05 [[c:c1]]")
    assert check(valid, contract).is_exportable
    omitted = valid.replace("estimate 0.05 [[c:c1]]", "uncertainty 0.01 [[c:c2]]")
    assert "principal_result_missing" in [v.code for v in check(omitted, contract).violations]


@pytest.mark.parametrize("family,engine", [("poisson","v2"), ("poisson","v1"), ("ols",None)])
def test_retained_report_shows_the_receipt_of_the_fitted_model(tmp_path, family, engine):
    project = create_project(tmp_path, "report").root
    csv = tmp_path / "counts.csv"
    counts = [0, 0, 1, 5, 0, 0]
    x = [-2, -1, 0, 0, 1, 3]
    csv.write_text("id,x,y\n" + "".join(f"{i},{x[i % 6]},{counts[i % 6]}\n" for i in range(60)))
    options = {"estimation_engine": engine} if engine else {}
    fit = run_workflow(project, [csv], mode="auto", model_type=family, y="y", x=["x"],
                       covariance="unadjusted", **options)
    assert fit["status"] == "completed", fit
    run = project / "runs" / fit["run_id"]
    model_id = family + "_1"
    inputs = json.loads((run / "run_inputs.json").read_bytes())
    receipt = inputs["estimation_engine_versions"][model_id]
    html = (run / "reports/report.html").read_text()
    assert f"Engine requested: {receipt['requested_engine_version']}" in html
    assert f"Numerical engine used: {receipt['numerical_engine_version']}" in html
    assert f"Inference policy: {receipt['inference_policy_version']}" in html
    if "engine_fallback_reason" in receipt:
        assert receipt["engine_fallback_reason"] in html
    else:
        assert "Fallback reason:" not in html


def test_unversioned_report_has_no_implied_version(tmp_path):
    from workbench.report_view_model import build_report_view_model
    from workbench.reporting import render_html_report
    from workbench.projects import create_run
    tmp_path = create_run(create_project(tmp_path, "old").root, mode="auto").root
    model = {"id": "legacy", "label": "OLS"}
    table = {"models": [model], "rows": [], "significance": {"legend": ""}}
    view = build_report_view_model({}, tmp_path, regression_table=table)
    html = render_html_report(view, tmp_path).read_text()
    assert "Numerical engine used:" not in html


def test_registered_post_average_sensitivity_in_offline_report(report_case):
    client, project, _, _ = report_case
    run = create_run(project.root, mode="auto")
    case = client, project, run, None
    model = {"model_id": "cs_did_1", "model_type": "cs_did", "coefficients": {"ATT": {"estimate": .12, "std_error": .04}}}
    model_path = run.root / "model_results/cs_did_1.json"
    write_json(model_path, model)
    register_artifact(run.root, "cs_did_1", model_path, "model_result", "econometrics", ["cleaned_dataset"])
    oracle = json.loads((Path(__file__).parent / "fixtures/honest_did/honest_rm.json").read_text())
    path = run.root / "cs_did.json"
    packet = {"aggregations": {"simple": {"overall": .12, "overall_se": .04}}, "honest_did": {
        "rm": {"status": "ok", "mbar_grid": oracle["mbar_grid"], "post_average": {"results": oracle["rm_avg"]}},
        "sd": {"status": "not_available", "reason": "HONEST_DEGENERATE_SIGMA"}}}
    write_json(path, packet)
    assert "HonestDiD" not in draft(case)["text"]
    register_artifact(run.root, "cs_did", path, "model_diagnostic", "econometrics", ["cleaned_dataset"])
    snapshot = draft(case)
    assert "### HonestDiD sensitivity" in snapshot["text"]
    saved = post(case, request_for(snapshot, text=snapshot["text"]))
    assert saved.status_code == 200, saved.text
    export = client.get(f"/runs/{run.run_id}/manual-reports/mrpt_first/export",
                        params={"project_root": str(project.root), "format": "html"})
    assert export.status_code == 200
    for expected in ("post-treatment average", "Relative magnitude", "Smoothness", "HONEST_DEGENERATE_SIGMA",
                     "-0.358", "0.5837", "cs_did.json", "parallel trends"):
        assert expected in export.text
    assert "reported endpoints span zero at Mbar = 0, 0.5, 1, 1.5, 2" in export.text
    mismatched = deepcopy(snapshot["facts"])
    next(fact for fact in mismatched if fact["field"] == "family/evidence_ref/model_id")["value"] = "other"
    assert "### HonestDiD sensitivity" not in research_draft(mismatched, [], [])

    incompatible = deepcopy(snapshot["facts"])
    next(fact for fact in incompatible if fact["field"] == "family/overall/estimate")["value"] = .99
    assert "### HonestDiD sensitivity" not in research_draft(incompatible, [], [])
    write_json(path, {})
    changed = client.get(f"/runs/{run.run_id}/manual-reports/draft", params={"project_root": str(project.root)})
    assert changed.status_code == 409

    run = create_run(project.root, mode="auto")
    case = client, project, run, None
    model_path = run.root / "model_results/cs_did_1.json"
    write_json(model_path, model)
    register_artifact(run.root, "cs_did_1", model_path, "model_result", "econometrics", ["cleaned_dataset"])
    path = run.root / "cs_did.json"
    sd = json.loads((Path(__file__).parent / "fixtures/honest_did/flci_sd.json").read_text())
    packet["honest_did"]["sd"] = {"status": "ok", "method": "FLCI", "m_grid": sd["Mvec"],
                                  "post_average": {"results": sd["results"]}}
    packet["honest_did"]["rm"]["post_average"]["results"][0].update(lb=None, ub=None)
    rm_rows = packet["honest_did"]["rm"]["post_average"]["results"]
    rm_rows[1].update(lb=.09744, ub=2.95)
    rm_rows[2].update(lb=-1.781, ub=2.95)
    rm_rows[3].update(lb=-2, ub=-.25)
    rm_rows[4].update(lb=0, ub=.5)
    write_json(path, packet)
    register_artifact(run.root, "cs_did", path, "model_diagnostic", "econometrics", ["cleaned_dataset"])
    updated = draft(case)
    text = render_values(updated["text"], {f["id"]: f for f in updated["facts"]})
    assert "Endpoints unavailable" in text and "-0.9337 to 1.176" in text
    assert "reported bounds exclude zero at Mbar = 0.5, 1.5" in text
    assert "reported endpoints span zero at Mbar = 1" in text
    assert "zero is a reported endpoint at Mbar = 2" in text
    assert "interval includes zero at M = 0, 0.3753" in text
    assert "interval includes zero at Mbar" not in text

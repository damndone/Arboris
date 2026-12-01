import pytest

from test_report_quality import _complete_report, _journal_packet
from workbench.report_contract import validate_report_packet
from workbench.report_quality import validate_report_response_quality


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
    # Materialize an immutable pre-gate snapshot, without letting the new public
    # save route create it. History must retain the original; export rechecks.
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

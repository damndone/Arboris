from pathlib import Path

import pandas as pd
from fastapi.testclient import TestClient
from fastapi import FastAPI
import pytest
from test_report_quality import _complete_report, _journal_packet

from workbench.agent.workflow import WorkflowExecutor, compile_workflow
from workbench.agent.workflow_runtime import build_workflow_step_executor
from workbench.api_errors import register_error_handlers
from workbench.http.manual_report_routes import router
from workbench.orchestrator import run_workflow
from workbench.projects import create_project
from workbench.report_contract import validate_report_packet
from workbench.report_quality import validate_report_response_quality


def report_example(directory):
    project = create_project(directory, "temperature_degc").root
    frame = pd.read_csv(Path(__file__).parent / "fixtures/postestimation/data.csv")
    frame = frame.rename(columns={"x1": "temperature_degc", "yb": "event"})
    source = directory / "example.dta"
    frame.to_stata(source, write_index=False,
                   variable_labels={"temperature_degc": "Temperature (degrees C)", "event": "Event observed"})
    fit = run_workflow(project, [source], mode="auto", model_type="logit", y="event", x=["temperature_degc","x2","x3"])
    run_id = fit["run_id"]
    plan = compile_workflow(workflow_id="wf-report-change",
        target={"run_id": run_id, "node_ref": "stage:cleaned", "artifact_id": "cleaned_dataset"},
        preconditions={"context_version":"node-operation-context/v1", "context_fingerprint":"sha256:report-change",
                       "active_head_run_id":run_id, "owner_resolution":"single_candidate"},
        available_columns=list(frame.columns), steps=[{"step_id":"change","operation_id":"postestimation.discrete_change",
                    "spec":{"model_ref":"model:logit_1","variable":"temperature_degc","delta":1}}])
    state = WorkflowExecutor(project).execute(plan, build_workflow_step_executor(project, plan))
    assert state.status == "completed", state.steps["change"].error
    route = f"/runs/{run_id}/manual-reports"
    params = {"project_root":str(project)}
    app = FastAPI()
    register_error_handlers(app)
    app.include_router(router)
    with TestClient(app) as client:
        response = client.get(route+"/draft", params=params)
        assert response.status_code == 200, response.text
        draft = response.json()
        from workbench.services.manual_reports import _digest
        legacy = {key: draft[key] for key in ("run_id", "facts", "figures", "limitations")}
        legacy["facts"] = [f for f in draft["facts"] if not f["field"].endswith("_percentage_points")]
        legacy["facts"] = [f for f in legacy["facts"] if f["field"] != "post_estimation/level_percent"]
        old_fingerprint = _digest({"project": str(project.resolve()), **legacy})
        assert old_fingerprint == draft["source_fingerprint"]
        old_request = {"id": "mrpt_legacy", "source_fingerprint": old_fingerprint,
                       "title": "Legacy draft", "text": "Original interpretation.",
                       "fact_ids": [f["id"] for f in legacy["facts"]], "figure_ids": []}
        assert client.post(route, params=params, json=old_request).status_code == 200
        revision = {**old_request, "id": "mrpt_legacy_edit", "parent_report_id": "mrpt_legacy",
                    "text": "Updated interpretation."}
        assert client.post(route, params=params, json=revision).status_code == 200
        for item in (old_request, revision):
            old_html = client.get(route + "/" + item["id"] + "/export", params={**params, "format": "html"})
            assert old_html.status_code == 200 and item["text"] in old_html.text
        record = client.post(route, params=params, json={"id":"mrpt_contrast","title":"Registered finite change",
            "source_fingerprint":draft["source_fingerprint"],"text":draft["text"],
            "fact_ids":[f["id"] for f in draft["facts"]],"figure_ids":[]})
        assert record.status_code == 200, record.text
        export = client.get(route+"/mrpt_contrast/export", params={**params,"format":"html"})
        assert export.status_code == 200, export.text
    (directory / "report.html").write_bytes(export.content)
    return draft, export.text


def test_registered_change_leads_manual_report(tmp_path):
    draft, html = report_example(tmp_path)
    abstract = html.split("Research question and design")[0]
    assert "percentage points" in abstract and "14.3" in abstract
    assert "temperature_degc" in abstract and "300 observations" in abstract
    assert "units recorded in the data" in abstract and "degrees C" not in abstract
    assert "1.917" in html and "Average probability change" in html

    from workbench.report_research import research_draft
    from workbench.services.manual_report_text import render_values
    from hashlib import sha256

    other_source = {"run_id": draft["run_id"], "node_key": "model:ols_two", "result_ref": "model_results:ols_two"}
    other = [{"id": "f_" + sha256(key.encode()).hexdigest(), "field": key, "source": other_source,
              "value": value, "label": key} for key, value in
             [("model/id", "ols_two"), ("model/model_type", "OLS"), ("model/nobs", 240)]]
    facts = draft["facts"] + other
    text = research_draft(facts, [], []).split("## Research question")[0]
    body = render_values(text, {f["id"]: f for f in facts})
    assert "ols_two" in body and "240 observations" in body
    assert "log-odds" not in body


def test_scale_conversion_requires_observed_probability_contrast():
    from workbench.report_research import probability_change_display_facts
    source = {"node_key": "workflow:contrast", "result_ref": "workflow:fit",
              "artifact_ids": ["change"], "run_id": "demo"}
    values = {"operation": "discrete_change", "model_type": "logit", "scale": "response_probability",
              "at": "observed_average", "estimate": -0.1, "std_error": 0.0}
    facts = [{"id": key, "field": "post_estimation/" + key, "label": key, "source": source,
              "value": value} for key, value in values.items()]
    assert [f["value"] for f in probability_change_display_facts(facts, capacity=2)] == [-10, 0]
    assert probability_change_display_facts(facts, capacity=1) == []
    facts[2]["value"] = "log_odds"
    assert probability_change_display_facts(facts, capacity=2) == []


def test_registered_currency_and_outcome_describe_the_signed_change():
    from workbench.report_research import probability_change_display_facts, research_draft
    from workbench.services.manual_report_text import render_values

    source = {"run_id": "run", "node_key": "workflow:change", "result_ref": "workflow:contrast",
              "artifact_ids": ["verified-contrast"]}
    values = dict(operation="discrete_change", model_type="logit", scale="response_probability",
                  at="observed_average", model_id="logit_1", variable="spend_k", delta=10.0,
                  outcome="renew_flag", outcome_label="合同是否续约", variable_label="年度服务投入（千元人民币）",
                  estimate=0.0494783, std_error=0.0178374, nobs=384)

    def report():
        facts = [{"id": f"f_{i:010x}", "field": "post_estimation/" + key,
                  "label": key, "value": value, "source": source} for i, (key, value) in enumerate(values.items())]
        facts.extend(probability_change_display_facts(facts, capacity=10))
        return render_values(research_draft(facts, [], []), {f["id"]: f for f in facts})

    body = report()
    abstract = body.split("## Research question")[0]
    table = body.split("### Average probability change")[1].split("\n\n")[1]
    for section in (abstract, table):
        assert "10,000 yuan" in section and "合同是否续约" in section
        assert "4.948" in section and "1.784" in section and "384" in section
    assert "higher" in abstract and "causal" in abstract
    values.update(delta=-10, estimate=-0.04)
    assert "-10,000 yuan" in report() and "lower" in report()
    values.update(variable_label="年度服务投入（预算）", outcome_label=None)
    body = report()
    assert "units recorded in the data" in body and "yuan" not in body


def test_compose_selected_probability_change_is_first_in_abstract_and_tables(tmp_path):
    from workbench.reporting import render_html_report

    (tmp_path / "artifacts_index.json").write_text('{"artifacts": []}')
    change = dict(schema_version="workbench.postestimation.result/v1", operation="discrete_change",
                  model_type="logit", scale="response_probability", at="observed_average",
                  model_id="logit_1", model_run_id="fit", source_run_id="contrast-run",
                  source_artifact_id="change", variable="spend_k", variable_label="支出（千元人民币）",
                  outcome="flag", outcome_label="是否续约", outcome_event_label="续约",
                  estimate=.0494783, std_error=.0178374, delta=10., nobs=384)
    table = {"models": [{"id": "fit", "label": "Selected model", "model_type": "logit"}],
             "rows": [{"term": "x", "label": "x", "models": {"fit": {"estimate": .03}}}],
             "significance": {"legend": ""}}

    def html(**overrides):
        data = {"observed_probability_changes": [{**change, **overrides}], "regression_table": table}
        return render_html_report(data, tmp_path).read_text()

    result = html()
    before_coefficients = result.split('<section id="regression-table"')[0]
    abstract, contrast = before_coefficients.split('<section id="observed-probability-changes"')
    for part in [abstract, contrast]:
        for value in ["+10,000 yuan", "+4.948", "1.784", "384", "续约", "flag = 1"]:
            assert value in part
    assert "higher" in abstract and "causal effect" in abstract
    assert "<td>+4.948</td>" in contrast and "<td>1.784</td>" in contrast
    assert "fitted coefficient" not in abstract and "Selected model" in result
    assert "lower" in html(estimate=-.01, outcome_event_label=None)
    legacy = html(outcome_event_label=None)
    assert "flag = 1" in legacy and "是否续约" not in legacy
    assert "recorded units" in html(variable_label="expense")
    for overrides in ({"scale": "log_odds"}, {"estimate": True}, {"std_error": -1},
                      {"nobs": 0}, {"delta": float("nan")}, {"source_artifact_id": ""}):
        fallback = html(**overrides)
        assert "fitted coefficient" in fallback and 'id="observed-probability-changes"' not in fallback


def test_composed_contrast_table_precedes_collapsed_source_details(tmp_path):
    from workbench.reporting import render_html_report

    (tmp_path / "artifacts_index.json").write_text('{"artifacts": []}')
    change = dict(schema_version="workbench.postestimation.result/v1", operation="discrete_change",
                  model_type="logit", scale="response_probability", at="observed_average",
                  model_id="logit_1", model_run_id="source-fit-one", source_run_id="run",
                  source_artifact_id="change", variable="x", outcome="y",
                  estimate=.02, std_error=.01, delta=1., nobs=20)
    data = {"facts": ["Verified source detail"], "observed_probability_changes":
            [change, {**change, "model_run_id": "source-fit-two", "source_artifact_id": "second"}]}
    html = render_html_report(data, tmp_path).read_text()
    abstract, following = html.split('<section id="observed-probability-changes">')
    assert "Verified source detail" not in abstract
    assert abstract.count("fitted observations") == 1
    table, details = following.split('<details id="facts">')
    assert "<td>1</td><td>20</td>" in table
    for ordinal in (1, 2):
        assert f"Source {ordinal}" in table and f"Source {ordinal}" in details
    for text in ("source-fit-one", "source-fit-two", "Verified source detail"):
        assert text not in table and text in details.split("</details>")[0]
    generic = render_html_report({"facts": data["facts"]}, tmp_path).read_text()
    assert '<section id="facts">' in generic and '<details id="facts">' not in generic


def test_manual_and_composed_contrast_use_only_complete_registered_intervals(tmp_path):
    from workbench.report_research import probability_change_display_facts, research_draft
    from workbench.reporting import render_html_report
    from workbench.services.manual_report_text import render_values

    (tmp_path / "artifacts_index.json").write_text('{"artifacts":[]}')
    source = {"node_key": "workflow:change", "result_ref": "workflow:contrast",
              "artifact_ids": ["change"], "run_id": "run"}
    change = dict(schema_version="workbench.postestimation.result/v1", operation="discrete_change",
                  model_type="logit", scale="response_probability", at="observed_average",
                  model_id="logit_1", model_run_id="run", source_run_id="run", source_artifact_id="change",
                  variable="x", outcome="y", delta=10, estimate=.0494783, std_error=.0178374, nobs=384)
    interval = dict(ci_lower=.014518, ci_upper=.084439, level=.95,
                    interval_method="pointwise_delta_wald", distribution="z")

    def sections(**fields):
        raw = {**change, **fields}
        facts = [{"id": f"f_{i:010x}", "field": "post_estimation/" + key, "label": key,
                  "source": source, "value": value} for i, (key, value) in enumerate(raw.items())]
        facts.extend(probability_change_display_facts(facts, capacity=20))
        manual = render_values(research_draft(facts, [], []), {f["id"]: f for f in facts})
        html = render_html_report({"observed_probability_changes": [raw]}, tmp_path).read_text()
        abstract, table = html.split('<section id="observed-probability-changes">')
        return (manual.split("## Research question")[0],
                manual.split("### Average probability change")[1].split("\n\n")[1],
                abstract, table.split("</table>")[0])

    for section in sections(**interval):
        assert "95%" in section and "1.452 to 8.444" in section and "pointwise delta-Wald" in section
    for section in sections(**{**interval, "ci_lower": -.003, "ci_upper": .085,
                               "distribution": "t", "df": 7, "level": .90}):
        assert "90%" in section and "-0.3 to 8.5" in section and "t, df 7" in section
        assert "95%" not in section
    for fields in ({}, {"ci_lower": None}, {"ci_upper": -0.2}, {"distribution": "t"},
                   {"interval_method": "unknown"}, {"level": True}, {"df": 10}, {"distribution": None}):
        data = {**interval, **fields} if fields else {}
        for section in sections(**data):
            assert "pointwise delta-Wald" not in section
            assert "1.784" in section


def quality(claim, *, estimate=.05, delta=10, extra=None, omit=(), variable="spend_k", outcome="renew_flag"):
    values = {"operation": "discrete_change", "scale": "response_probability",
              "at": "observed_average", "estimate": estimate, "delta": delta,
              "outcome": outcome, "variable": variable, "std_error": .01}
    facts = [{"id": key, "field": f"post_estimation:compare:{key}", "value": value}
             for key, value in values.items() if key not in omit]
    packet = _journal_packet()
    packet["fact_table"] = facts + (extra or [])
    text = (_complete_report().replace("2.0 [[c:c1]]", f"{estimate} [[c:estimate]]")
            .replace("[[c:c1]]", "[[c:estimate]]").replace("[[c:c2]]", "[[c:std_error]]")
            .replace("The question, data", claim + " The question, data"))
    return validate_report_response_quality(text, validate_report_packet(packet))


@pytest.mark.parametrize(("claim", "estimate", "delta"), [
    ("The spending increase reduces renewal probability.", .05, 10),
    ("The spending increase raises renewal probability.", -.05, 10),
    ("The spending decrease raises renewal probability.", -.05, -10),
])
def test_opposite_direction(claim, estimate, delta):
    result = quality(claim, estimate=estimate, delta=delta)
    assert "contrast_direction_mismatch" in {v.code for v in result.violations}


def test_future_guarantee_is_rejected_independently_of_sign():
    result = quality("The spending increase guarantees that every future contract will renew more often.")
    assert "contrast_extrapolation" in {v.code for v in result.violations}


@pytest.mark.parametrize("claim", [
    "The spending increase raises renewal probability.",
    "The spending increase reduces expense volatility.",
    "This study cannot conclude that the spending increase reduces renewal probability.",
    "The spending increase does not guarantee that every future contract will renew more often.",
    "Whether the spending increase reduces renewal probability remains unknown.",
    "Does the spending increase reduce renewal probability?",
    "The price increase reduces renewal probability.",
    "The spending increase reduces renewal probability only in a hypothetical stress scenario.",
])
def test_other_claims_and_qualified_language(claim):
    assert quality(claim).is_exportable


def test_missing_contrast_basis_and_conflicting_selections():
    claim = "The spending increase reduces renewal probability."
    assert quality(claim, omit=("scale",)).is_exportable
    other = [{"id": "other", "field": "post_estimation:second:estimate", "value": -.08}]
    assert quality(claim, extra=other).is_exportable


def test_different_registered_variables_and_zero_difference():
    result = quality("The training increase raises graduation probability.",
                     variable="training_hours", outcome="graduation_flag", estimate=0)
    assert "contrast_direction_mismatch" in {v.code for v in result.violations}

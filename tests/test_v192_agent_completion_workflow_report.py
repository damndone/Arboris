import json

import pytest
from openpyxl import load_workbook

from tests.workflow_fixtures import workflow_step
from tests.test_data_column_cast import _source_project
from tests.test_workflow_runtime import _compile, _frame
from workbench.agent.workflow import execute_workflow
from workbench.lineage.run_inputs import write_run_inputs
from workbench.lineage.upload_store import store_upload_bytes


def survey_project(tmp_path, rows=48):
    frame = _frame(rows)
    project, run_id, artifact_id = _source_project(tmp_path, frame)
    run = project / "runs" / run_id
    upload = store_upload_bytes(project, frame.to_csv(index=False).encode(), filename="survey.csv")
    write_run_inputs(run, form={"model_type": "auto", "y": "", "x": ""},
                     upload={"sha256": upload, "filename": "survey.csv"}, rerun_of=None,
                     from_node=None, rerun_reason="initial", override_hash=None, dag_hash="survey")
    return frame, project, run_id, artifact_id


def test_required_fit_and_exploration_receipts_reach_exports_in_plan_order(tmp_path):
    frame, project, run_id, artifact_id = survey_project(tmp_path)
    run = project / "runs" / run_id
    steps = [
        workflow_step(step, "statistical.explore",
            {"operation": "summarize", "selected_columns": [column], "options": {"group_by": "wave"}})
        for step, column in (("summary", "size"), ("unselected", "rate_a"))
    ]
    for column in ("rate_a", "rate_b"):
        steps.append(workflow_step(column, "model.genesis", {
            "model_family": "ols", "branches": [{"branch_id": column, "outcome": "outcome", "predictors": [column]}]}))
    steps.append(workflow_step("report", "report.compose", {"required_steps": ["summary", "rate_a", "rate_b"]}))
    draft = _compile((run_id, artifact_id), frame, workflow_id="survey-report", steps=steps)
    state = execute_workflow(project, draft)
    assert state.status == "completed", state.to_dict()
    html = (run / "reports/survey-report.html").read_text()
    assert "No model coefficient" not in html
    assert "Cox coefficients" not in html and "AR global certification" not in html
    collection = json.loads((run / "artifacts/statistical_exploration/survey-report.json").read_text())
    pins = collection["result_sources"]
    assert pins[0]["artifact_id"] in state.steps["summary"].artifact_ids
    assert len(pins) == 3
    assert not any(pin["artifact_id"] in state.steps["unselected"].artifact_ids for pin in pins)
    book = load_workbook(run / "exports/survey-report.xlsx", read_only=True, data_only=True)
    rows = list(book["regression_table"].values)
    for pin, term in zip(pins[1:], ("rate_a", "rate_b"), strict=True):
        assert pin["role"] == "model"
        branch = state.steps[term].model_branches[0]
        assert (pin["run_id"], pin["artifact_id"]) == (branch["run_id"], branch["model_id"])
        model = json.loads((project / "runs" / pin["run_id"] / "model_results" / f'{pin["artifact_id"]}.json').read_text())
        col = rows[0].index(f'{pin["run_id"]}:{pin["artifact_id"]} estimate')
        assert next(row[col] for row in rows if row[0] == term) == float(format(model["coefficients"][term]["estimate"], ".16g"))
        assert term in html
    summary = list(book["Exploration 1"].values)
    assert summary[0] == ("wave", "Variable", "N", "Mean", "SD", "Min", "Max")
    assert next(row for row in summary[1:] if row[0] == 1)[3] == frame.loc[frame.wave == 1, "size"].mean()
    assert pins[0]["sha256"] in list(book["Exploration sources"].values)[1]
    assert "wave = 1 / size.mean" not in html
    assert "size" in (run / "reports/survey-report.pdf").read_bytes().decode("latin1")
    explicit_ref = {key: pins[-1][key] for key in ("run_id", "artifact_id")}
    explicit = _compile((run_id, artifact_id), frame, workflow_id="selected-report", steps=[
        steps[0], workflow_step("report", "report.compose",
            {"required_steps": ["summary"], "result_refs": [{**explicit_ref, "role": "sensitivity"}]})])
    assert execute_workflow(project, explicit).status == "completed"
    explicitly_selected = json.loads((run / "artifacts/statistical_exploration/selected-report.json").read_text())
    assert explicitly_selected["result_sources"] == [{**explicit_ref, "role": "sensitivity", "sha256": pins[-1]["sha256"]}]
    assert (run / "reports/survey-report.html").read_text() == html


def test_required_sources_reject_foreign_lineage_and_damaged_registered_bytes(tmp_path):
    from tests.test_agent_completion import artifact, fixture
    from workbench.agent.report_sources import collect_report_sources
    from workbench.agent.workflow import WorkflowExecutionError

    contract, evidence = fixture(tmp_path)
    fitted = {**evidence["models"][0], "role": "model", "step_id": "fit", "branch_id": "spec"}
    foreign, _ = artifact(tmp_path, "other", "data", "raw_data", {"rows": "another table"})
    with pytest.raises(WorkflowExecutionError, match="another source"):
        collect_report_sources(tmp_path, foreign, [fitted])
    fake, _ = artifact(tmp_path, "r", "fit.completion", "analysis_completion_evidence",
                       {"model_id": "fit", "diagnostics": {"invented": 9001}}, ["fit"])
    with pytest.raises(WorkflowExecutionError, match="registered model evidence"):
        collect_report_sources(tmp_path, contract["source"], [{**fake, "role": "diagnostic"}])
    (tmp_path / "runs/r/fit.json").write_text("{}")
    with pytest.raises(WorkflowExecutionError, match="unavailable, changed"):
        collect_report_sources(tmp_path, contract["source"], [fitted])


def test_internal_sources_preserve_more_than_24_verified_results(tmp_path):
    from tests.test_agent_completion import artifact
    from workbench.agent.report_sources import collect_report_sources

    source, _ = artifact(tmp_path, "study", "data", "raw_data", {"rows": "fixture"})
    refs = []
    for index in range(25):
        name = f"fit_{index}"
        ref, _ = artifact(tmp_path, "study", name, "model_result", {
            "model_type": "ols", "model_id": name, "nobs": 50,
            "coefficients": {"slope": {"estimate": index, "std_error": 1.0}}}, ["data"])
        refs.append({**ref, "role": "model", "step_id": name, "branch_id": name})
    selected = collect_report_sources(tmp_path, source, refs)
    assert [model["coefficients"]["slope"]["estimate"] for _, model in selected["models"]] == list(range(25))
    assert len(selected["references"]) == 25

def test_grouped_fit_reports_each_registered_member(tmp_path):
    frame, project, run_id, artifact_id = survey_project(tmp_path, rows=96)
    steps = [workflow_step("grouped", "model.genesis", {
        "model_family": "ols", "by_group": "wave", "branches": [
            {"branch_id": "adjusted", "outcome": "outcome", "predictors": ["rate_a"]}]}),
        workflow_step("report", "report.compose", {"required_steps": ["grouped"]})]
    draft = _compile((run_id, artifact_id), frame, workflow_id="group-report", steps=steps)
    state = execute_workflow(project, draft)
    assert state.status == "completed", state.to_dict()
    run = project / "runs" / run_id
    html = (run / "reports/group-report.html").read_text()
    collection = json.loads((run / "artifacts/statistical_exploration/group-report.json").read_text())
    assert len(collection["result_sources"]) == frame.wave.nunique()
    for group in frame.wave.unique():
        assert f"wave = {group}" in html
    from workbench.contracts.common.errors import WorkflowExecutionError

    assert execute_workflow(project, draft).to_dict() == state.to_dict()
    ref = collection["result_sources"][-1]
    owner = project / "runs" / ref["run_id"]
    last = owner / "model_results" / (ref["artifact_id"] + ".json")
    last.write_bytes(last.read_bytes() + b" ")
    with pytest.raises(WorkflowExecutionError, match="evidence"):
        execute_workflow(project, draft)


def test_report_resolves_the_declared_packet_without_a_legacy_duplicate(tmp_path):
    from types import SimpleNamespace
    from tests.test_agent_completion_lmm import native_run
    from workbench.contracts.model.family import model_family_contract
    from workbench.services.workflow_runtime_parts.models import branch_evidence
    from workbench.services.model_evidence import primary_result_artifact
    from workbench.services.workflow_runtime_parts.reports import _required_result_refs

    owner, _, result, _ = native_run(tmp_path)
    (owner / "run_manifest.json").write_text(json.dumps({"run_id": owner.name, "status": "completed"}))
    spec = {"model_family": result["payload"]["model_type"]}
    family = model_family_contract(spec["model_family"])
    _, ids, _ = branch_evidence(owner, family, spec, [], "packet")
    fit = SimpleNamespace(step_id="fit", operation_id="model.genesis", spec=spec)
    draft = SimpleNamespace(target={"run_id": owner.name}, steps=[fit])
    branch = {"model_id": result["payload"]["model_id"], "run_id": owner.name, "branch_id": "b",
              "branch_spec": spec, "artifact_ids": ids}
    previous = {"fit": SimpleNamespace(payload={"branches": [branch]}, artifact_ids=[f"{owner.name}:{k}" for k in ids])}
    [ref] = _required_result_refs(tmp_path, draft, previous, ["fit"])
    assert ref["artifact_id"] == primary_result_artifact(family) != branch["model_id"]
    from workbench.services.report_sources import collect_report_sources

    sources = collect_report_sources(tmp_path, {"run_id": owner.name, "artifact_id": "data"}, [ref])
    assert sources["models"][0][1]["coefficients"] == result["payload"]["coefficients"]



def test_approved_report_pins_bind_the_read_bytes_and_preserve_the_producing_operation(tmp_path):
    from tests.test_agent_completion import exploration_result, fixture
    from workbench.agent.report_sources import collect_report_sources
    from workbench.agent.workflow import WorkflowExecutionError

    contract, evidence = fixture(tmp_path)
    fitted = evidence["models"][0]
    summary, digest = exploration_result(tmp_path, contract["source"], ('x',), {"operation": "summarize", "variables": {"x": {"mean": 3.25}}})
    from workbench.artifacts import sha256_file
    fit_sha = sha256_file(tmp_path / "runs/r/fit.json")
    refs = [
        {**summary, "step_id": "explore", "operation_record_id": "oprec_summary", "role": "descriptive",
         "artifact_type": "statistical_exploration", "sha256": digest},
        {**fitted, "step_id": "fit", "operation_record_id": "oprec_fit", "role": "model",
         "artifact_type": "model_result", "sha256": fit_sha}]
    selected = collect_report_sources(tmp_path, contract["source"], refs)
    assert [ref["role"] for ref in selected["references"]] == ["descriptive", "model"]
    assert [ref["operation_record_id"] for ref in selected["references"]] == ["oprec_summary", "oprec_fit"]
    assert selected["diagnostic_rows"][-1]["value"] == 3.25
    assert selected["models"][0][1]["coefficients"]["x"]["estimate"] == 1.2
    for tampered in ({"sha256": "f" * 64}, {"artifact_type": "model_result"}):
        with pytest.raises(WorkflowExecutionError, match="approved receipt"):
            collect_report_sources(tmp_path, contract["source"], [{**refs[0], **tampered}])

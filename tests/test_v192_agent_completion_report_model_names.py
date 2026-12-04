from tests.test_agent_completion import artifact
from workbench.agent.report_sources import collect_report_sources
from workbench.report_view_model import build_regression_table


def test_models_use_public_names_group_labels_and_neutral_specification_order(tmp_path):
    source, _ = artifact(tmp_path, "study", "dataset", "raw_data", {"rows": "fixture"})
    refs = []
    for i, (family, group, role) in enumerate([
        ("ols", None, "model"), ("ols", None, "model"), ("ols", "A", "model"),
        ("sa_did", None, "model"), ("cs_did", None, "model"), ("ols", None, "primary"),
    ]):
        name = f"internal_{i}"
        fit = {"model_type": family, "model_id": name, "nobs": 20,
               "coefficients": {"effect": {"estimate": i, "std_error": 1.0}}}
        if group:
            fit["by_group"] = {"column": "region", "key": group, "value": group}
        ref, _ = artifact(tmp_path, "study", name, "model_result", fit, ["dataset"])
        refs.append({**ref, "role": role, "step_id": f"s_{i}"})
    selected = collect_report_sources(tmp_path, source, refs)
    assert [row["label"] for row in build_regression_table(selected["models"])["models"]] == [
        "OLS (linear) — specification 1", "OLS (linear) — specification 2", "OLS (linear) [region = A]",
        "Sun-Abraham DID", "Callaway-Sant'Anna DID", "Primary — OLS (linear)",
    ]
    assert [row["artifact_id"] for row in selected["references"]] == [ref["artifact_id"] for ref in refs]


def test_one_report_workflow_counts_its_steps_and_previously_registered_results(tmp_path):
    from tests.test_v192_agent_completion_workflow_report import survey_project
    from tests.test_workflow_runtime import _compile
    from workbench.agent.workflow import execute_workflow

    frame, project, run_id, artifact_id = survey_project(tmp_path)
    target = run_id, artifact_id
    steps = [{"step_id": f"describe_{column}", "operation_id": "statistical.explore",
              "spec": {"operation": "summarize", "selected_columns": [column]}}
             for column in ("rate_a", "rate_b")]
    prior = execute_workflow(project, _compile(target, frame, workflow_id="descriptions", steps=steps))
    assert prior.status == "completed"
    refs = [{"run_id": run_id, "artifact_id": prior.steps[step["step_id"]].artifact_ids[0], "role": "diagnostic"}
            for step in steps]
    draft = _compile(target, frame, workflow_id="write-report", steps=[{
        "step_id": "report", "operation_id": "report.compose", "spec": {"result_refs": refs}}])
    state = execute_workflow(project, draft)
    assert state.status == "completed", state.to_dict()
    html = (project / "runs" / run_id / "reports/write-report.html").read_text()
    assert "Steps completed in this workflow, including report generation: 1." in html
    assert "Verified result artifacts cited: 2." in html

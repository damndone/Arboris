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


def _fit_packet(estimate, nobs, estimator="HC3"):
    return {
        "model_id": "slope", "model_type": "linear", "y_column": "cost", "nobs": nobs,
        "inference_config": {"covariance_estimator": estimator, "confidence_level": 0.90},
        "estimation_engine_versions": {"requested_engine_version": "v2", "numerical_engine_version": "v1",
                                       "inference_policy_version": "v1", "engine_fallback_reason": "Recorded fallback"},
        "coefficients": {"x": {"estimate": estimate, "std_error": 0.2,
                               "ci_lower": estimate - 0.3, "ci_upper": estimate + 0.3,
                               "source_id": "model_results.slope.coefficients.x"}},
    }


def test_the_same_two_fit_receipts_reach_html_and_the_workbook_without_reversing_order(tmp_path):
    from contextlib import closing
    from openpyxl import load_workbook

    from workbench.exports import export_xlsx
    from workbench.projects import create_project, create_run
    from workbench.reporting import render_html_report
    from workbench.report_view_model import regression_table_export_rows

    run = create_run(create_project(tmp_path, "results").root, mode="auto")
    first, second = _fit_packet(-3, 88), _fit_packet(2, 71, "HC1")
    for a, b, direction, magnitude in [(first, second, "higher", "smaller"), (second, first, "lower", "larger")]:
        table = build_regression_table([("before:slope", a), ("after:slope", b)])
        html = render_html_report({"regression_table": table}, run.root, filename=direction + ".html",
                                  artifact_id="report_" + direction).read_text()
        comparison = f"Model 2 vs Model 1 · {direction} estimate, {magnitude} absolute value, opposite signs"
        assert comparison in html, "Use one ordered pair of fitted estimates for both views"
        for text in ["HC3", "HC1", "88 observations", "71 observations", "90% CI",
                     "Numerical engine used: v1", "Inference policy: v1"]:
            assert text in html
        export = export_xlsx({"regression_table": regression_table_export_rows(table)}, run.root,
                             filename=direction + ".xlsx", artifact_id="table_" + direction)
        with closing(load_workbook(export, read_only=True)) as book:
            header, values = list(book["regression_table"].values)
        row = dict(zip(header, values))
        assert row["comparison"] == comparison
        for key, fit in [("before:slope", a), ("after:slope", b)]:
            for field in ("nobs", "covariance_estimator", "confidence_level", "numerical_engine_version",
                          "inference_policy_version", "requested_engine_version", "std_error", "ci_lower", "ci_upper"):
                facts = {**fit, **fit["inference_config"], **fit["estimation_engine_versions"], **fit["coefficients"]["x"]}
                assert row[key + " " + field] == facts[field]


def test_no_substitute_model_default_or_comparison_when_facts_are_missing_or_incompatible():
    import pytest

    from workbench.report_view_model import regression_table_export_rows

    one = _fit_packet(-2, 88)
    missing = {"model_id": "slope", "model_type": "linear", "y_column": "cost", "coefficients": {}}
    for other in [missing, {**one, "y_column": "revenue"}, {**one, "model_type": "different"},
                  {**one, "coefficients": {"x": {"estimate": float("nan")}}},
                  {**one, "coefficients": {"x": {"estimate": True}}}]:
        table = build_regression_table([("a:slope", one), ("b:slope", other)])
        [row] = regression_table_export_rows(table)
        assert not row.get("comparison")
        if other is missing:
            assert not any(row["b:slope " + key] for key in (
                "nobs", "covariance_estimator", "confidence_level", "numerical_engine_version", "inference_policy_version"))
    with pytest.raises(ValueError, match="distinct"):
        build_regression_table([("slope", one), ("slope", one)])


def test_a_stale_or_tampered_fit_cannot_supply_confirmation_settings_or_an_identical_result(tmp_path):
    import json

    from workbench.agent.operation_outcome import outcome, outcome_text
    from workbench.artifacts import initialize_artifact_index, register_artifact

    for run_id in ("first", "rerun"):
        root = tmp_path / "runs" / run_id
        path = root / "model_results/slope.json"
        path.parent.mkdir(parents=True)
        initialize_artifact_index(root)
        (root / "node_index.json").write_text(json.dumps({"model:slope": {"node_hash": "same"}}))
        path.write_text(json.dumps(_fit_packet(-3, 88)))
        register_artifact(root, "slope", path, "model_result", "estimation", [])
    record = {"record_id": "op", "operation_id": "model.rerun", "status": "completed",
              "outputs": {"target_run_id": "rerun"}}
    facts = outcome(tmp_path, record)
    node = facts["model_nodes"]["model:slope"]
    assert (node["nobs"], node["covariance_estimator"], node["confidence_level"]) == (88, "HC3", .90)
    assert node["numerical_engine_version"] == node["inference_policy_version"] == "v1"
    assert facts["identical_runs"] == {"model:slope": ["first"]}
    path.write_text(json.dumps(_fit_packet(7, 600, "HC2")))
    changed = outcome(tmp_path, record)
    assert not changed["identical_runs"] and not changed["model_nodes"]
    assert "HC2" not in outcome_text(changed)
    for status in ("failed", "cancelled", "running"):
        failed = outcome(tmp_path, {**record, "status": status})
        assert not failed.get("model_nodes") and "It produced run" not in outcome_text(failed)


def test_disagreeing_settings_and_invalid_receipts_are_not_guessed_from_the_model_name():
    from workbench.report_view_model import fit_settings

    fit = _fit_packet(1, 25)
    versions = fit.pop("estimation_engine_versions")
    flattened = {**fit, **versions}
    assert fit_settings(flattened)["numerical_engine_version"] == "v1"
    conflicting = fit_settings({**fit, "confidence_level": .95, "covariance_estimator": "HC1",
                                "estimation_engine_versions": {"numerical_engine_version": "v2"}})
    assert conflicting == {"nobs": 25}


def test_pdf_and_standalone_coefficients_consume_the_ordered_report_packet(tmp_path):
    import json
    from contextlib import closing
    from io import BytesIO

    from fastapi.testclient import TestClient
    from openpyxl import load_workbook
    from pypdf import PdfReader

    from tests.test_report_export import _fixture, app
    from workbench.exports import export_pdf

    root, run_id = _fixture(tmp_path)
    run = root / "runs" / run_id
    (run / "model_results").mkdir(exist_ok=True)
    (run / "diagnostic_summary.json").write_text("{}")
    pairs = []
    for key, fit in [("a", _fit_packet(-3, 88)), ("b", _fit_packet(2, 71, "HC1"))]:
        fit["model_id"] = key
        fit["coefficients"]["x"]["source_id"] = f"model_results.{key}.coefficients.x"
        (run / "model_results" / f"{key}.json").write_text(json.dumps(fit))
        pairs.append((key, fit))
    table = build_regression_table(pairs)
    rendered = export_pdf({"title": "Estimates", "regression_table": table}, run)
    content = " ".join(" ".join(page.extract_text().split()) for page in PdfReader(rendered).pages)
    for phrase in ("HC3", "HC1", "88 observations", "71 observations", "90% CI", "Engine v1",
                   "Policy v1", table["rows"][0]["comparison"], "model_results.b.coefficients.x"):
        assert phrase in content, "Render the ordered table fields and evidence references in the PDF"
    url = f"/runs/{run_id}/report/result-table-export"
    params = {"project_root": str(root)}
    client = TestClient(app)

    def fetch():
        response = client.post(url, params=params, json={"sections": ["coefficients", "regression_table"]})
        assert response.status_code == 200, response.text
        with closing(load_workbook(BytesIO(response.content), read_only=True)) as book:
            header, *values = list(book["coefficients"].values)
            coef = [dict(zip(header, row)) for row in values]
            header, row = list(book["regression_table"].values)
            return coef, dict(zip(header, row))

    coef, grid = fetch()
    assert [(row["model_id"], row["nobs"], row["covariance_estimator"]) for row in coef] == [
        ("a", 88, "HC3"), ("b", 71, "HC1")]
    assert all(row["comparison"] == grid["comparison"] == table["rows"][0]["comparison"] for row in coef)
    assert all(row["numerical_engine_version"] == row["inference_policy_version"] == "v1" for row in coef)
    assert fetch() == (coef, grid)
    old, = (run / "exports").glob("result-table-coefficients-regression_table-*.xlsx")
    old.write_bytes(b"corrupt")
    rejected = client.post(url, params=params, json={"sections": ["coefficients", "regression_table"]})
    assert rejected.status_code == 422 and old.read_bytes() == b"corrupt"
    replacement = {**_fit_packet(-4, 73), "model_id": "b"}
    (run / "model_results/b.json").write_text(json.dumps(replacement))
    updated, grid = fetch()
    assert updated[1]["nobs"] == 73 and "lower estimate" in grid["comparison"], "Do not reuse stale workbook data"

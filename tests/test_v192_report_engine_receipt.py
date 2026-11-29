import json

import pytest

from workbench.orchestrator import run_workflow
from workbench.projects import create_project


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

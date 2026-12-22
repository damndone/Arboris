"""Reports present observation counts and evidence tables consistently."""

import pytest

from tests.test_agent_report_tools import project, run
from tests.test_manual_reports import report_case
from workbench.agent import report_tools
from workbench.agent.numeric_grounding import report_sample_size_literal
from workbench.services.manual_report_text import agent_sample_size_error


EXCLUDED = "剔除 Cook's D > 0.0067 的 25 个观测（4.2%）后重估："


def test_refusal_quotes_the_line_that_writes_a_count():
    issue = agent_sample_size_error("", "- 样本量：[[v:f_1]]\n" + EXCLUDED, {}, "run", {}, require_model_id=False)
    assert f'"{EXCLUDED}"' in issue and "model/nobs value marker" in issue


def test_no_count_line_means_no_quote():
    assert report_sample_size_literal("- 观测/参数 = 150，充分\n- 样本量：") is None
    assert report_sample_size_literal("x" * 200 + " 25 个观测").endswith("...")


def test_rectangular_evidence_table_is_saved(project):
    text = "| Estimate | Term |\n|:---|---:|\n| [[v:fact_1]] | education \\| training |"
    result = run(report_tools.report_save_tool(project.root, session_id="s"), {"run_id": "run_1", "title": "T", "text": text})
    assert result["saved"] and project.saved[0]["text"] == text


def test_summary_exposes_effect_and_fit_before_long_graph_details(project):
    draft = report_tools._report_store().manual.build_manual_report_draft(None)
    detail = [{"id": f"detail_{i}", "field": f"param/graph/{i}", "value": i} for i in range(350)]
    fields = ["model/id", "model/nobs", "post_estimation/estimate_percentage_points",
              "post_estimation/std_error_percentage_points", "coefficient/education/estimate"]
    preferred = [{"id": f"f_{i}", "field": field, "value": i} for i, field in enumerate(fields)]
    draft["facts"] = detail + preferred
    result = run(report_tools.report_read_tool(project.root, session_id="s"), {"run_id": "run_1"})
    assert {f["id"] for f in preferred} <= {f["id"] for f in result["facts"]}
    assert result["facts_omitted"] == len(draft["facts"]) - len(result["facts"])
    assert len(result["facts"]) <= 64


def test_single_integer_table_estimate_needs_evidence(project):
    from workbench.agent.tools import ToolVisibleError
    with pytest.raises(ToolVisibleError, match="REPORT_NUMBER_UNVERIFIED"):
        run(report_tools.report_save_tool(project.root, session_id="s"),
            {"run_id": "run_1", "title": "T", "text": "| Estimate |\n|---|\n| 17 |"})


def test_read_revision_keeps_the_parents_selected_facts(project):
    draft = report_tools._report_store().manual.build_manual_report_draft(None)
    save = report_tools.report_save_tool(project.root, session_id="s")
    run(save, {"run_id": "run_1", "title": "T", "text": "Education [[v:fact_1]]."})
    draft["facts"].append({"id": "outside_selection", "field": "model/nobs", "value": 200})
    read = run(report_tools.report_read_tool(project.root, session_id="s"), {"run_id": "run_1"})
    assert [f["id"] for f in read["facts"]] == ["fact_1"]


def test_each_model_row_owns_its_sample_count(report_case):
    from tests.test_v192_agent_completion_report_intent import registry
    from workbench.artifacts import register_artifact, write_json

    _, _, fitted, model = report_case
    second = fitted.root / "model_results/ols_2.json"
    write_json(second, {**model, "model_id": "ols_2", "nobs": 22})
    register_artifact(fitted.root, "ols_2", second, "model_result", "econometrics", [])
    call = registry(report_case)
    facts = call("read_reports", None).output["facts"]
    markers = {(f["source"]["node_key"], f["field"]): "[[v:" + f["id"] + "]]"
               for f in facts if f.get("field") in {"model/id", "model/nobs"}}
    header = "| Model | N |\n| --- | --- |\n"
    model_id = markers["model:ols_1", "model/id"]
    wrong = header + f"| {model_id} | {markers['model:ols_2', 'model/nobs']} |"
    result = call("save_report_version", None, title="Results", text=wrong)
    assert not result.ok and "REPORT_SAMPLE_SIZE_UNBOUND" in str(result.error_details)
    right = header + f"| {model_id} | {markers['model:ols_1', 'model/nobs']} |"
    assert call("save_report_version", None, title="Results", text=right).ok

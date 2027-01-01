"""The Agent writes a run's report through the versioned store, under the rule for numbers."""
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from workbench.agent import report_tools
from workbench.agent.session import JsonlSessionRepository
from workbench.agent.tools import ToolVisibleError
from workbench.services import manual_reports

FACT = {"id": "fact_1", "label": "education", "value": 0.1721}


@pytest.fixture
def project(tmp_path, monkeypatch):
    run_root = tmp_path / "runs" / "run_1"
    run_root.mkdir(parents=True)
    draft = {"source_fingerprint": "sha256:" + "a" * 64, "title": "Analysis report", "text": "Draft [[v:fact_1]].",
             "facts": [FACT], "figures": [], "limitations": ["limit"]}
    saved = []

    def select(fields):
        source = dict(run_id="run_1", node_key="model:fit", result_ref="model_results:fit")
        for field, value in fields.items():
            draft["facts"].append(dict(id=f"selected_{len(draft['facts'])}", field=field, value=value, source=source))

    def save(root, request, *, author="user"):
        record = {**request.model_dump(), "author": author, "created_at": f"2026-11-0{len(saved) + 1}", "run_id": root.name,
                  "revision_number": len(saved) + 1, "facts": draft["facts"].copy(), "figures": []}
        saved.insert(0, record)
        return {"record": record}

    monkeypatch.setattr(report_tools, "_report_store", lambda: SimpleNamespace(
        resolve=lambda root, run: Path(root) / "runs" / run, list_ai_reports=lambda root: [],
        manual=SimpleNamespace(build_manual_report_draft=lambda root: draft, list_manual_reports=lambda root: saved,
                               save_manual_report=save, ManualReportRequest=manual_reports.ManualReportRequest)))
    repository = JsonlSessionRepository(tmp_path / "workbench")
    repository.create_session("s", chain_id="c", role="chain")
    repository.append("s", "message", {"role": "tool", "name": "read_reports", "content": '{"r2": 0.3711}'})
    return SimpleNamespace(root=tmp_path, saved=saved, select=select)


def run(tool, arguments, session="s"):
    return tool.handler(arguments, SimpleNamespace(session_id=session))


def test_loading_the_tools_leaves_the_workflow_steps_complete():
    """Importing the report service with the tools once dropped imputation.mice from the step registry."""
    code = ("from workbench.agent.context_tools_support import registration; "
            "from workbench.agent.workflow_contracts import workflow_step_vocabulary as v; "
            "assert 'imputation.mice' in v()['step_operations']")
    env = {**os.environ, "PYTHONPATH": str(Path(__file__).resolve().parents[1] / "backend")}
    subprocess.run([sys.executable, "-B", "-c", code], env=env, check=True, capture_output=True)


def test_with_no_report_it_reads_the_draft_and_the_facts(project):
    result = run(report_tools.report_read_tool(project.root, session_id="s"), {"run_id": "run_1"})
    assert result["versions"] == [] and result["text"] == "Draft [[v:fact_1]]."
    assert result["facts"] == [FACT] and result["report_id"] is None


def test_a_saved_version_is_the_agents_and_the_next_one_revises_it(project):
    project.select({"model/r_squared": .3711})
    save = report_tools.report_save_tool(project.root, session_id="s")
    first = run(save, {"run_id": "run_1", "title": "T", "text": "R squared 0.3711; education [[v:fact_1]]."})
    second = run(save, {"run_id": "run_1", "title": "T", "text": "Education [[v:fact_1]]."})
    assert first["revision_number"] == 1 and second["revision_number"] == 2
    assert project.saved[0]["author"] == "agent" and project.saved[0]["parent_report_id"] == first["report_id"]
    read = run(report_tools.report_read_tool(project.root, session_id="s"), {"run_id": "run_1"})
    assert [item["revision_number"] for item in read["versions"]] == [2, 1] and read["text"] == "Education [[v:fact_1]]."


def test_a_number_from_nowhere_is_refused_and_nothing_is_saved(project):
    save = report_tools.report_save_tool(project.root, session_id="s")
    with pytest.raises(ToolVisibleError, match="REPORT_NUMBER_UNVERIFIED.*0.9876"):
        run(save, {"run_id": "run_1", "title": "T", "text": "The effect is 0.9876."})
    assert project.saved == []


@pytest.mark.parametrize("text,code", [
    ("Effect [v:fact_1].", "REPORT_MARKER_MALFORMED"),
    ("| a |\n|---|\n| [[v:fact_1]]] |", "REPORT_MARKER_MALFORMED"),
    ("| a | b |\n|---|---|\n| [[v:fact_1]] |", "REPORT_TABLE_UNSUPPORTED"),
    ("| a | b |\n|---|---|\n| 0.9876 | x |", "REPORT_NUMBER_UNVERIFIED"),
    ("| N | b |\n|---|---|\n| [[v:fact_1]] | x |", "REPORT_SAMPLE_SIZE_UNBOUND"),
    ("| a | b |\n|---|---|\n| Sample size | 17 |", "REPORT_SAMPLE_SIZE_UNBOUND")])
def test_what_the_reader_would_see_as_raw_text_is_refused(project, text, code):
    with pytest.raises(ToolVisibleError, match=code):
        run(report_tools.report_save_tool(project.root, session_id="s"), {"run_id": "run_1", "title": "T", "text": text})
    assert project.saved == []


def test_another_sessions_tool_is_refused(project):
    with pytest.raises(ToolVisibleError, match="SESSION_MISMATCH"):
        run(report_tools.report_read_tool(project.root, session_id="s"), {"run_id": "run_1"}, session="other")


def test_an_unknown_version_names_the_saved_ones_and_the_draft(project):
    read = report_tools.report_read_tool(project.root, session_id="s")
    with pytest.raises(ToolVisibleError, match=r"no version html in this run\. Saved versions: none\. Omit report_id"):
        run(read, {"run_id": "run_1", "report_id": "html"})
    first = run(report_tools.report_save_tool(project.root, session_id="s"),
                {"run_id": "run_1", "title": "T", "text": "Education [[v:fact_1]]."})
    with pytest.raises(ToolVisibleError, match=f'Saved versions: \\["{first["report_id"]}"\\]'):
        run(read, {"run_id": "run_1", "report_id": "workflow_report_html"})


def test_every_problem_of_a_draft_is_named_in_one_refusal(project):
    save = report_tools.report_save_tool(project.root, session_id="s")
    text = "Slope 0.9876.\n\n| a | b |\n|---|---|\n| Sample size | 17 |"
    with pytest.raises(ToolVisibleError) as error:
        run(save, {"run_id": "run_1", "title": "T", "text": text})
    message = str(error.value)
    assert message.startswith("REPORT_NUMBER_UNVERIFIED") and "0.9876" in message
    assert "REPORT_SAMPLE_SIZE_UNBOUND" in message and "in one revision" in message
    assert project.saved == []


def test_exact_integer_statistics_do_not_substitute_for_observation_counts(project):
    project.select({"inference/df_resid": 31, "model/nobs": 33})
    repository = JsonlSessionRepository(project.root / "workbench")
    repository.append("s", "message", {"role": "tool", "name": "inspect_operation_artifact",
                                         "content": {"df_resid": 31, "nobs": 33}})
    save = report_tools.report_save_tool(project.root, session_id="s")
    row = "| Statistic | Value |\n|---|---|\n| Residual degrees of freedom | 31 |"
    assert run(save, {"run_id": "run_1", "title": "T", "text": row})["saved"]
    with pytest.raises(ToolVisibleError, match="REPORT_SAMPLE_SIZE_UNBOUND"):
        run(save, {"run_id": "run_1", "title": "T", "text": "There are 31 observations."})
    assert len(project.saved) == 1

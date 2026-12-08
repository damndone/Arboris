"""Two failures the recorded runs logged as "Unexpected tool failure" now reach the model as refusals with a fix.

Traceback census of every run.log under local/agent-eval* (2026-12-08): 28 internal failures in four classes. The
`branch_id` KeyError (12) and ChainHeadConflict (6) are fixed at the lane tip; these two remained.
"""
from pathlib import Path
from types import SimpleNamespace

import pytest

from workbench.agent import report_tools
from workbench.agent.tools import ToolVisibleError
from workbench.api_errors import WorkbenchAPIError


def _limit(root):
    raise WorkbenchAPIError(status_code=422, code="MANUAL_REPORT_EVIDENCE_LIMIT",
                            message="Evidence exceeds the 5000-fact report limit.")


def test_a_draft_over_the_fact_limit_is_a_refusal_that_names_the_direct_reads(tmp_path, monkeypatch):
    """bisect-9311c875 cs_hetero.open.2: read_reports raised the limit 7 times as an unexpected failure."""
    (tmp_path / "runs" / "run_1").mkdir(parents=True)
    saved = [{"id": "mrpt_1", "created_at": "2026-12-01", "title": "T", "revision_number": 1, "author": "agent",
              "text": "Saved report."}]
    monkeypatch.setattr(report_tools, "_report_store", lambda: SimpleNamespace(
        resolve=lambda root, run: Path(root) / "runs" / run, list_ai_reports=lambda root: [],
        manual=SimpleNamespace(build_manual_report_draft=_limit, list_manual_reports=lambda root: saved)))
    tool = report_tools.report_read_tool(tmp_path, session_id="s")
    with pytest.raises(ToolVisibleError) as refused:
        tool.handler({"run_id": "run_1"}, SimpleNamespace(session_id="s"))
    message = str(refused.value)
    assert "MANUAL_REPORT_EVIDENCE_LIMIT" in message and "5000-fact" in message
    assert "inspect_result_summary" in message and '"mrpt_1"' in message
    assert "same refusal" in message


@pytest.mark.parametrize("existing", [[], ["nb_wages"]])
def test_an_unknown_notebook_is_a_refusal_that_lists_the_notebooks(tmp_path, existing):
    """v1.9.1 qrdata.343/.356 and bisect-58a63bd4 quantile.open.2: plan_analysis with an invented notebook id."""
    from workbench.agent.notebook import NotebookService
    from workbench.agent.planning.agent_phase import create_phase

    service = NotebookService(tmp_path)
    for notebook_id in existing:
        service.create_notebook(title="Wages", created_by="user", notebook_id=notebook_id)
    orchestrator = SimpleNamespace(notebook_service=service, repository=SimpleNamespace(root=tmp_path / "workbench"))
    with pytest.raises(ToolVisibleError) as refused:
        create_phase(core=None, orchestrator=orchestrator, chain_id="c",
                     arguments={"notebook_id": "nsw_att_analysis", "question": "q"})
    message = str(refused.value)
    assert message.startswith("NOTEBOOK_NOT_FOUND: no notebook nsw_att_analysis")
    assert ('"nb_wages"' in message) is bool(existing) and ("has none" in message) is (not existing)
    assert "update_plan" in message

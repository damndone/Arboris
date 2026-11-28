"""Journal intent uses the server's registered evidence and the real Agent save tool."""
import asyncio

import pytest

from tests.test_manual_reports import draft, report_case
from tests.test_report_quality import _complete_report
from workbench.agent.context_tools import NodeOperationContextProvider
from workbench.agent.session import JsonlSessionRepository
from workbench.agent.tools import ToolRegistry
from workbench.services.manual_reports import list_manual_reports


def registry(case):
    _, project, run, _ = case
    repo = JsonlSessionRepository(project.root / "workbench")
    repo.create_session("writer", chain_id="chain", role="chain")
    reg = ToolRegistry()
    for tool in NodeOperationContextProvider(project.root).tool_definitions(chain_id="chain", session_id="writer"):
        reg.register(tool)
    def call(name, intent, **args):
        return asyncio.run(reg.execute({"tool_id": name, "tool_call_id": name,
            "arguments": {"run_id": run.run_id, **args}}, session_id="writer",
            metadata={"report_intent": intent} if intent else {}))
    return call


def full_report(count, effect):
    return (_complete_report().replace("[[fig:coef_plot]]", "").replace("2.0 [[c:c1]]", f"[[v:{effect}]]")
            .replace("0.01 [[c:c2]]", f"[[v:{count}]]").replace("and p ", "and a fitted sample size of ")
            .replace("[[c:c1]]", f"[[c:{effect}]]"))


def test_journal_selection_and_validation_precede_publication(report_case):
    data = draft(report_case)
    _, _, run, _ = report_case
    call = registry(report_case)
    ids = {f["field"]: f["id"] for f in data["facts"]}
    count, effect = ids["model/nobs"], ids["coefficient/x/estimate"]
    intent = {"report_standard": "journal_full_v1", "run_id": run.run_id, "report_id": None,
              "source_fingerprint": data["source_fingerprint"], "fact_ids": [count, effect], "figure_ids": []}
    read = call("read_reports", intent)
    assert read.ok and read.output["report_standard"] == "journal_full_v1"
    assert {f["id"] for f in read.output["facts"]} == {count, effect}
    assert read.output["figures"] == []
    short = f"The fit used [[v:{count}]] observations."
    weak = call("save_report_version", intent, title="Results", text=short)
    assert not weak.ok and "report_too_short" in str(weak.error_details)
    assert list_manual_reports(run.root) == []
    body = full_report(count, effect)
    saved = call("save_report_version", intent, title="Results", text=body)
    assert saved.ok, saved.error_details
    [record] = list_manual_reports(run.root)
    assert [f["id"] for f in record["facts"]] == [count, effect]
    assert record["figures"] == []


@pytest.mark.parametrize("valid", [False, True])
def test_public_report_turn_binds_selection_and_restores_it_without_trusting_prompt(report_case, monkeypatch, valid):
    from fastapi.testclient import TestClient
    from tests.test_agent_routes import _config
    from workbench.agent.model import ModelStreamEvent
    from workbench.agent.turn_store import TurnStore
    from workbench.app import app
    from workbench.http import agent_route_runtime, agent_turn_routes
    from workbench.http.agent_route_requests import AgentContinueRequest

    _, project, run, _ = report_case
    data = draft(report_case)
    count = next(f["id"] for f in data["facts"] if f["field"] == "model/nobs")
    intent = {"report_standard": "journal_full_v1", "run_id": run.run_id, "report_id": None,
              "source_fingerprint": data["source_fingerprint"], "fact_ids": [count], "figure_ids": []}
    effect = next(f["id"] for f in data["facts"] if f["field"] == "coefficient/x/estimate")
    intent["fact_ids"].append(effect)
    seen = []
    class Adapter:
        def __init__(self, config):
            self.config = config

        async def stream(self, request):
            seen.append(request.request_id)
            if len(seen) <= 2:
                tool = "read_reports" if len(seen) == 1 else "save_report_version"
                args = {"run_id": run.run_id}
                if tool == "save_report_version":
                    args.update(title="Results", text=full_report(count, effect) if valid else f"The fit used [[v:{count}]] observations.")
                yield ModelStreamEvent.tool_call_delta(request.request_id, {
                    "tool_id": tool, "tool_call_id": tool, "arguments": args})
                yield ModelStreamEvent.done(request.request_id, "tool_calls")
            else:
                yield ModelStreamEvent.text_delta(request.request_id, "The report was successfully saved.")
                yield ModelStreamEvent.done(request.request_id)
    monkeypatch.setattr(agent_route_runtime, "load_llm_config", _config)
    monkeypatch.setattr(agent_route_runtime, "OpenAICompatibleModelAdapter", Adapter)
    params = {"project_root": str(project.root)}
    with TestClient(app) as client:
        created = client.post("/agent/sessions", params=params, json={"role":"chain", "chain_id":"writer","run_id":run.run_id})
        assert created.status_code == 200, created.text
        sid = created.json()["session_id"]
        path = f"/agent/sessions/{sid}/turns"
        for overrides in ({"fact_ids":["foreign"]}, {"figure_ids":["invented"]}, {"report_id":"absent"},
                          {"run_id":"foreign"}, {"source_fingerprint":"sha256:"+"0"*64}):
            denied = client.post(path, params=params, json={"question":"Write a full report.","report_intent":intent|overrides})
            assert denied.status_code == 409, denied.text
        assert not seen
        result = client.post(path,params=params,json={"question":"Write a full report.","report_intent":intent})
        assert result.status_code == 200, result.text
        assistant = result.json()["assistant"]
        if valid:
            assert assistant["stop_reason"] == "stop" and "successfully saved" in assistant["content"]
        else:
            assert assistant["error"] == "report_version_unverified"
            assert "No validated journal report was saved" in assistant["content"]
    repo = JsonlSessionRepository(project.root/"workbench")
    entries = repo.get_branch(sid)
    receipts = [e.payload["tool_result"] for e in entries if e.entry_type=="tool_receipt"]
    assert receipts[0]["output"]["report_standard"] == "journal_full_v1"
    if valid:
        assert receipts[1]["ok"] and list_manual_reports(run.root)[0]["id"] == receipts[1]["output"]["report_id"]
    else:
        assert "report_too_short" in str(receipts[1]["error_details"]) and not receipts[1]["ok"]
        assert list_manual_reports(run.root) == []
    turn_input, = [e for e in entries if e.entry_type=="turn_input"]
    assert turn_input.payload["report_intent"] == intent
    turn_id = turn_input.payload["initial_checkpoint"]["turn_id"]
    assert TurnStore(project.root).get(turn_id).input_entry_id == turn_input.entry_id
    for resumed in (None, turn_id):
        assert agent_turn_routes._turn_report_intent(project.root,repo,sid,repo.get_metadata(sid),AgentContinueRequest(),
            continuation=resumed is None,resume_turn_id=resumed) == intent


def test_read_names_the_selected_version_and_only_its_requested_figures(report_case):
    from workbench.report_store import save_ai_report

    _, _, run, _ = report_case
    call = registry(report_case)
    data = draft(report_case)
    for index, text in enumerate(("Original draft", "Revised draft"), 1):
        save_ai_report(run.root, {"id": f"rpt_draft00{index}", "generatedAt": f"2026-07-2{index}T00:00:00Z",
            "instruction": "Write report", "scope": {"run_id": run.run_id, "node_count": 1},
            "text": text, "facts": [], "figures": [], "excluded_fact_ids": []})
    latest = call("read_reports", None)
    assert latest.ok and latest.output["text"] == "Revised draft"
    intent = {"report_standard": "journal_full_v1", "run_id": run.run_id, "report_id": "rpt_draft001",
              "source_fingerprint": data["source_fingerprint"], "fact_ids": [], "figure_ids": ["coef_plot"]}
    chosen = call("read_reports", intent)
    assert chosen.ok and chosen.output["text"] == "Original draft"
    assert [figure["artifact_id"] for figure in chosen.output["figures"]] == ["coef_plot"]
    assert not call("read_reports", intent, report_id="rpt_draft002").ok

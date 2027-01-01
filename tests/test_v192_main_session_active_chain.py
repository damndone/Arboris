import json
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

from tests.test_agent_context_tools import IdleAdapter, _context_call, _write_project_run
from tests.test_agent_main_execution import _Fixture, _main, _request, _recode
from tests.test_agent_routes import _config, _configure_adapter
from workbench import analysis_ledger
from workbench.agent.context import ContextBuilder
from workbench.agent.context_tools import NodeOperationContextProvider
from workbench.agent.core import AgentCore
from workbench.agent.events import AgentEventStream
from workbench.agent.orchestrator import WorkbenchOrchestrator
from workbench.agent.session import JsonlSessionRepository
from workbench.app import app
from workbench.http import agent_route_runtime
from workbench.http.agent_session_routes import _refresh_focus
from workbench.http.agent_route_requests import AgentFocus


def _node(run):
    return AgentFocus(kind="node", id="model:ols_1", run_id=run, label="Model")


def test_one_session_follows_selection_and_keeps_the_previous_prefix(tmp_path, monkeypatch):
    _configure_adapter(monkeypatch)
    monkeypatch.setattr(agent_route_runtime, "load_llm_config", lambda: replace(_config(), context_window_tokens=128000))
    for run, digest in (("run-a", "a"), ("run-b", "a"), ("run-c", "c")):
        _write_project_run(tmp_path, run_id=run)
        inputs = tmp_path / "runs" / run / "run_inputs.json"
        inputs.write_text(json.dumps({**json.loads(inputs.read_text()), "upload": {"sha256": digest * 64}}))
        analysis_ledger.record_ui_action(tmp_path, source="UI", steps=["run.submit"], produced_run_id=run)
    repo = JsonlSessionRepository(tmp_path / "workbench")
    events = AgentEventStream(repo.root)
    params = {"project_root": str(tmp_path)}
    with TestClient(app) as client:
        result = client.post("/agent/sessions", params=params, json={
            "role": "main", "focus": _node("run-a").model_dump(), "context_packet": {"heads": ["run-a"]}})
        session = result.json()["session_id"]
        prefix = []
        for run in ("run-a", "run-b", "run-b"):
            response = client.post(f"/agent/sessions/{session}/turns", params=params, json={
                "question": "检查当前模型的诊断结果", "focus": _node(run).model_dump(), "context_packet": {"heads": [run]}})
            assert response.status_code == 200, response.text
            messages = ContextBuilder(repo).build(session).messages
            assert messages[:len(prefix)] == prefix
            prefix = messages
            orchestrator = WorkbenchOrchestrator(repo, events, main_session_id=session,
                                                context_provider=NodeOperationContextProvider(tmp_path))
            orchestrator.register_main(session, AgentCore(repo, events, IdleAdapter(), session_id=session))
            registry = orchestrator.tool_registry(repo.get_metadata(session)["chain_id"])
            names = [d["tool_id"] for d in registry.descriptors()]
            assert len(set(names)) == len(names)
            assert {"inspect_diagnostics", "inspect_project_model_coefficients", "export_dataset",
                    "save_report_version", "inspect_operation_artifact"} <= set(names)
            diagnostics = _context_call(registry, "read", "inspect_diagnostics", {}, session_id=session)
            assert diagnostics.ok, diagnostics
            assert diagnostics.output["run_id"] == diagnostics.output["owner_run_id"] == run
            assert diagnostics.output["diagnostics"]["available"]
        focus = [m for m in messages if m.get("name") == "workbench_agent_focus"]
        assert len(focus) == 2
        assert focus[0]["content"].replace("run-a", "run-b") == focus[1]["content"]
        other = _context_call(registry, "other", "inspect_diagnostics", {
            "run_id": "run-a", "node_id": "model:ols_1"}, session_id=session)
        assert other.ok and other.output["run_id"] == "run-a"
        assert other.output["inferential_tests_run_on_this_dataset"] == 2
        compared = _context_call(registry, "compare", "inspect_project_model_coefficients", {
            "run_ids": ["run-a", "run-b", "run-c"], "terms": ["x1"]}, session_id=session)
        assert compared.ok and compared.output["run_ids"] == ["run-a", "run-b", "run-c"]
        assert [m["run_id"] for m in compared.output["models"]] == compared.output["run_ids"]
        assert compared.output["dataset_counts"] == [
            {"run_ids": ["run-a", "run-b"], "inferential_tests_run_on_this_dataset": 2},
            {"run_ids": ["run-c"], "inferential_tests_run_on_this_dataset": 1},
        ]
        calculation = _context_call(registry, "arithmetic", "calculate",
                                    {"calculations": [{"expression": "2 + 3"}]}, session_id=session)
        assert calculation.ok and calculation.output["run_id"] is None
        assert "Arithmetic" in calculation.output["numeric_source"]


def test_receipts_retain_producing_runs_across_focus_switches():
    from workbench.agent.context import result_runs

    receipt = {"results": [
        {"read_with": {"owner_run_id": "input"}, "model_branches": [{"run_id": "A"}, {"run_id": "B"}]},
        {"artifacts": [{"result": {"mean": 5}, "evidence_ref": {"source_run_id": "C"}}]},
    ]}
    assert result_runs(receipt, "input") == ["A", "B", "C"]
    assert result_runs({"produced_run_id": "child", "conversation_head_run_id": "old"}) == ["child"]


def test_cross_run_writes_need_the_exact_user_named_run(tmp_path):
    fixture = _Fixture(tmp_path)
    _refresh_focus(fixture.repository, "main-session", _node("other"))
    registry = _main(fixture)
    request = _request(fixture, [_recode()])
    for suffix in ("-extra", ""):
        fixture.repository.append("main-session", "message",
                                  {"role": "user", "content": f"Recode in {fixture.run_id}{suffix}."})
        call = _context_call(registry, "change", "run_operation", request, session_id="main-session")
        if suffix:
            assert not call.ok and "ACTIVE_RUN_REQUIRED" in str(call.error_details)
        else:
            assert call.ok and call.output["proposal"]["target"]["run_id"] == fixture.run_id
            assert call.output["run_id"] == fixture.run_id


@pytest.mark.parametrize("selected_again", [False, True])
def test_a_change_follows_the_run_selected_after_the_conversation_began(tmp_path, selected_again):
    fixture = _Fixture(tmp_path)
    for run in ("other", fixture.run_id)[:1 + selected_again]:
        _refresh_focus(fixture.repository, "main-session",
                       AgentFocus(kind="project", id=str(tmp_path), run_id=run, label="Project"))
    registry = _main(fixture)
    fixture.repository.append("main-session", "message", {"role": "user", "content": "Recode it."})
    call = _context_call(registry, "change", "run_operation", _request(fixture, [_recode()]), session_id="main-session")
    if selected_again:
        assert call.ok and call.output["proposal"]["target"]["run_id"] == fixture.run_id
    else:
        assert not call.ok and "ACTIVE_RUN_REQUIRED" in str(call.error_details)


def test_a_refused_target_says_which_run_to_use_and_never_asks_for_the_same_call_again(tmp_path):
    fixture = _Fixture(tmp_path)
    _refresh_focus(fixture.repository, "main-session",
                   AgentFocus(kind="project", id=str(tmp_path), run_id=fixture.run_id, label="Project"))
    registry = _main(fixture)
    fixture.repository.append("main-session", "message", {"role": "user", "content": "Now add year and compare."})
    request = _request(fixture, [_recode()])
    produced = {**request, "target": {**request["target"], "run_id": "produced-run"}}
    refused = _context_call(registry, "first", "run_operation", produced, session_id="main-session")
    detail, = refused.error_details
    assert not refused.ok and "ACTIVE_RUN_REQUIRED" in detail["message"]
    assert "a tool call cannot do either" in detail["message"] and "your request" not in json.dumps(detail)
    assert f"run_id {fixture.run_id}" in detail["decide"]
    assert "If only produced-run holds it, do not substitute" in detail["decide"]
    again = _context_call(registry, "second", "run_operation", request, session_id="main-session")
    assert again.ok and again.output["proposal"]["target"]["run_id"] == fixture.run_id


def test_the_change_rule_is_told_with_the_selection_only_where_it_applies(tmp_path):
    fixture = _Fixture(tmp_path)
    selected = AgentFocus(kind="project", id=str(tmp_path), run_id=fixture.run_id, label="Project")
    told = {}
    for session, focus in (("main-session", selected), ("chain-session", selected),
                           ("main-session", selected.model_copy(update={"run_id": None}))):
        _refresh_focus(fixture.repository, session, focus)
        told[session, focus.run_id] = fixture.repository.get_branch(session)[-1].payload["content"]
    rule = "can be changed only after the person selects it or writes its id"
    assert [rule in text for text in told.values()] == [True, False, False]
    assert ["is never replaced by this run's" in text for text in told.values()] == [True, False, False]

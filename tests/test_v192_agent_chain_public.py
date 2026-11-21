"""A single offline playbook request through the public permission and execution paths."""
import asyncio
import json

import pytest
from fastapi.testclient import TestClient

from tests.test_agent_plan_preflight import _arguments, fixture
from tests.test_agent_routes import _config
from workbench.agent.model import ModelStreamEvent
from workbench.agent.runtime_adapter import headless_runtime_scope
from workbench.app import app
from workbench.cli_agent import continue_headless, run_headless
from workbench.lineage.run_inputs import write_run_inputs
from workbench.lineage.upload_store import store_upload_bytes


@pytest.mark.parametrize("mode", ["ask", "auto"])
@pytest.mark.parametrize("question", ["Fit a binary response model and report the marginal effects.",
                                      "请估计二元响应模型并报告边际效应。"])
def test_one_selected_playbook_executes_through_public_confirmation(fixture, mode, question):
    root = fixture.project_root
    run = root / "runs" / fixture.run_id
    sha = store_upload_bytes(root, (run / "data.csv").read_bytes(), filename="survey.csv")
    write_run_inputs(run, form={"model_type": "auto", "y": "", "x": ""},
                     upload={"sha256": sha, "filename": "survey.csv"}, rerun_of=None,
                     from_node=None, rerun_reason="initial", override_hash=None, dag_hash="survey")
    operation = _arguments(fixture, [])
    operation["changes"] = {"playbook": {"id": "binary_response", "outcome": "event", "predictors": ["wage"]}}
    requests = []

    class SelectPlaybook:
        async def stream(self, request):
            requests.append(request)
            if mode == "auto" and len(requests) == 1:
                yield ModelStreamEvent.tool_call_delta(request.request_id, {
                    "tool_call_id": "draft", "tool_id": "update_plan", "arguments": {
                        "question": question, "criteria": ["Estimate both links, marginal effects and a report."],
                        "steps": [{"step_id": "binary", "title": question, "operation_ids": [
                            "model.genesis", "model.genesis", "postestimation.margins", "report.compose"]}]}})
                yield ModelStreamEvent.done(request.request_id, "tool_calls")
            elif len(requests) == 1 or (mode == "auto" and len(requests) == 2):
                yield ModelStreamEvent.tool_call_delta(request.request_id, {
                    "tool_call_id": f"selection-{len(requests)}", "tool_id": "run_operation",
                    "arguments": operation})
                yield ModelStreamEvent.done(request.request_id, "tool_calls")
            else:
                yield ModelStreamEvent.text_delta(request.request_id, "OK")
                yield ModelStreamEvent.done(request.request_id)

    path = "/agent/sessions/chain-session"
    params = {"project_root": str(root)}
    opts = {"mode": mode, "execution_policy": "auto_read_only" if mode == "auto" else "proposal_only"}
    with headless_runtime_scope(adapter_factory=lambda config: SelectPlaybook(), config=_config()), TestClient(app) as client:
        turn = asyncio.run(run_headless(root, question, session_id="chain-session", on_event=lambda _: None, **opts))
        assert fixture.orchestrator.operation_store.list_records() == []
        if mode == "auto":
            plan = turn["plan"]
            assert plan and plan["status"] == "draft"
            approved = client.post(path + "/plan/approve", params=params, json={"version": plan["version"]})
            assert approved.status_code == 200, approved.text
            turn = asyncio.run(continue_headless(root, "chain-session", on_event=lambda _: None, **opts))
            assert fixture.orchestrator.operation_store.list_records() == []
            receipt = next(json.loads(e.payload["content"])["output"]
                           for e in reversed(fixture.repository.get_branch("chain-session"))
                           if e.payload.get("role") == "tool" and e.payload.get("name") == "run_operation")
            assert "high risk" in receipt["confirmation_reason"]
        [proposal] = turn["pending_proposals"]
        assert len(proposal["changes"]["steps"]) == 4
        response = client.post(path + "/proposals/" + proposal["proposal_id"] + "/confirm", params=params, json={
            "revision": proposal["revision"], "fingerprint": proposal["fingerprint"],
            "active_head_run_id": fixture.run_id})
        assert response.status_code == 200, response.text
        records = fixture.orchestrator.operation_store.list_records()
        assert sorted(r.workflow_step_id or "parent" for r in records) == ["margins", "parent", "primary", "report", "sensitivity"]
        assert all(r.status == "completed" for r in records), [(r.operation_id, r.status, r.error) for r in records]
        parent = next(r for r in records if r.workflow_step_id is None)
        children = [r for r in records if r.workflow_step_id is not None]
        assert parent.proposal_id == proposal["proposal_id"] and parent.actor_type == "user"
        assert all(r.outputs["artifact_ids"] for r in children)
        assert len({r.verification["workflow_confirmation"] for r in children}) == 1
        assert len(requests) == (2 if mode == "auto" else 1)

import asyncio
import json

import pytest

from fastapi.testclient import TestClient

from tests.test_agent_plan_preflight import _arguments, _test_step, fixture
from tests.test_agent_routes import _config
from workbench.agent.model import ModelStreamEvent
from workbench.agent.runtime_adapter import headless_runtime_scope
from workbench.app import app


def prepare_step(case, parent_session):
    from workbench.agent.core import AgentCore
    from tests.test_read_only_analysis import IdleAdapter
    orchestrator = case.orchestrator
    chain = "chain-a"
    if parent_session == "main-session":
        chain = "project"
        orchestrator.register_main(parent_session, AgentCore(case.repository, orchestrator.events, IdleAdapter(),
                                                            session_id=parent_session))
    registry = orchestrator.tool_registry(chain)

    def call(name, arguments):
        return asyncio.run(registry.execute({"tool_call_id": name, "tool_id": name, "arguments": arguments},
                                            session_id=parent_session))

    prepared = call("run_operation", {**_arguments(case, [_test_step(["a", "b"])]), "prepare_only": True})
    assert prepared.ok, prepared
    updated = call("update_plan", {"question": "Compare the two groups", "criteria": ["Report the uncertainty"],
                   "steps": [{"step_id": "compare", "title": "Compare the groups' event rates",
                              "operation_ids": ["test.proportions"], "proposal_ref": prepared.output["proposal_ref"]}]})
    assert updated.ok, updated


@pytest.mark.parametrize("parent_session", ["main-session", "chain-session"])
def test_parent_turn_delegates_approved_step_and_reconnects_to_verified_child_result(fixture, parent_session, monkeypatch):
    prepare_step(fixture, parent_session)
    path = f"/agent/sessions/{parent_session}"
    calls, outputs = [], []
    if parent_session == "chain-session":
        from workbench.agent.session import JsonlSessionRepository
        from workbench.agent.tools import ToolVisibleError
        append = JsonlSessionRepository.append_once
        lost = []

        def lose_one_handback(repo, session, kind, payload, **identity):
            if kind == "delegated_result" and not lost:
                lost.append(True)
                raise ToolVisibleError("Interrupted before parent handback")
            return append(repo, session, kind, payload, **identity)

        monkeypatch.setattr(JsonlSessionRepository, "append_once", lose_one_handback)

    params = {"project_root": str(fixture.project_root)}

    class Researcher:
        config = _config()
        async def stream(self, request):
            tools = {t["tool_id"] for t in request.tools}
            child = tools == {"inspect_operation_artifact"}
            calls.append(("child" if child else "parent", request.turn_key))
            if request.messages[-1]["role"] == "tool":
                output = json.loads(request.messages[-1]["content"])["output"]
                if child:
                    assert output["results"][0]["artifacts"][0]["result"]
                    text = "Both declared groups contributed observations. Report the uncertainty of their difference."
                else:
                    outputs.append(output)
                    text = "The independent analysis is available."
                yield ModelStreamEvent.text_delta(request.request_id, text)
                yield ModelStreamEvent.done(request.request_id)
            else:
                tool = "inspect_operation_artifact" if child else "delegate_plan_step"
                assert tool in tools
                yield ModelStreamEvent.tool_call_delta(request.request_id, {"tool_id": tool, "tool_call_id": "delegate",
                    "arguments": {} if child else {"plan_step_id": "compare"}})
                yield ModelStreamEvent.done(request.request_id, "tool_calls")

    with headless_runtime_scope(adapter_factory=lambda _: Researcher(), config=_config()):
        with TestClient(app, base_url="http://127.0.0.1") as client:
            approved = client.post(path + "/plan/approve", params=params, json={"version": 1})
            assert approved.status_code == 200, approved.text
            for _ in range(2):
                reply = client.post(path + "/turns", params=params, json={
                    "question": "Interpret the planned difference between groups.", "execution_mode": "auto"})
                assert reply.status_code == 200, reply.text
    assert len(outputs) == 2 and outputs[1]["reused"]
    if parent_session == "main-session":
        assert outputs[0]["child_session_id"] == outputs[1]["child_session_id"]
        assert outputs[0]["evidence_refs"] == outputs[1]["evidence_refs"]
    else:
        assert outputs[0] is None
    assert outputs[1]["child_provider_calls"] == 2
    from workbench.agent.turn_store import TurnStore
    store = TurnStore(fixture.project_root)
    turns = [store.get(e.payload["initial_checkpoint"]["turn_id"]) for e in fixture.repository.get_branch(parent_session)
             if e.entry_type == "turn_input"]
    assert [turn.steps_used for turn in turns] == [4, 2]
    child = store.get(outputs[1]["child_turn_id"])
    assert child.budget["max_steps"] == 2 and child.budget["timeout_s"] <= turns[0].budget["timeout_s"]
    assert child.session_id == outputs[1]["child_session_id"] and child.command_id == outputs[1]["command_id"]
    with TestClient(app, base_url="http://127.0.0.1") as client:
        direct = client.post(f"/agent/sessions/{child.session_id}/turns", params=params, json={"question": "Start another analysis"})
        assert direct.status_code == 409 and "AGENT_CHILD_OWNED_BY_PLAN" in direct.text
    assert [kind for kind, _ in calls].count("child") == 2

@pytest.mark.parametrize("stop", ["budget", "deny", "stale", "dependency", "unverified_child", "lost_receipt", "withdrawn"])
def test_delegation_honors_parent_budget_plan_source_and_project_rules(fixture, monkeypatch, stop):
    from dataclasses import replace
    from workbench.agent.plans import PlanStep
    from workbench.http import agent_turn_routes

    prepare_step(fixture, "chain-session")
    feedback = []

    class Parent:
        config = _config()

        async def stream(self, request):
            if {t["tool_id"] for t in request.tools} == {"inspect_operation_artifact"}:
                assert stop == "unverified_child"
                yield ModelStreamEvent.text_delta(request.request_id, "A conclusion without reading the result.")
                yield ModelStreamEvent.done(request.request_id)
                return
            if request.messages[-1]["role"] != "tool":
                yield ModelStreamEvent.tool_call_delta(request.request_id, {"tool_id": "delegate_plan_step",
                    "tool_call_id": "dispatch", "arguments": {"plan_step_id": "compare"}})
                yield ModelStreamEvent.done(request.request_id, "tool_calls")
            else:
                feedback.append(json.loads(request.messages[-1]["content"]))
                yield ModelStreamEvent.text_delta(request.request_id, "The research step needs attention.")
                yield ModelStreamEvent.done(request.request_id)

    params = {"project_root": str(fixture.project_root)}
    with headless_runtime_scope(adapter_factory=lambda _: Parent(), config=_config()):
        with TestClient(app, base_url="http://127.0.0.1") as client:
            path = "/agent/sessions/chain-session"
            approved = client.post(path + "/plan/approve", params=params, json={"version": 1})
            assert approved.status_code == 200, approved.text
            if stop == "budget":
                monkeypatch.setattr(agent_turn_routes, "turn_budget", lambda mode: {"max_steps": 2, "timeout_s": 30})
            elif stop == "deny":
                (fixture.repository.root / "agent-permissions.json").write_text(json.dumps({
                    "deny": [{"class": "analyze", "operation_id": "test.proportions"}]}))
            elif stop == "stale":
                index = fixture.project_root / "runs" / fixture.run_id / "artifacts_index.json"
                contents = json.loads(index.read_bytes())
                contents["artifacts"][0]["sha256"] = "f" * 64
                index.write_text(json.dumps(contents))
            elif stop in {"lost_receipt", "withdrawn"}:
                from workbench.agent import delegation

                original = delegation._evidence

                def change_after_execution(orchestrator, record):
                    evidence = original(orchestrator, record)
                    store = orchestrator.plan_store
                    if stop == "withdrawn":
                        store.update("chain-session", lambda plan: replace(plan, status="abandoned"))
                    else:
                        store.update("chain-session", lambda plan: replace(plan, steps=(
                            replace(plan.steps[0], completed_operation_ids=()),)))
                    return evidence

                monkeypatch.setattr(delegation, "_evidence", change_after_execution)
            elif stop == "dependency":
                store = fixture.orchestrator.plan_store
                store.update("chain-session", lambda p: replace(p, steps=(
                    PlanStep("prior", "Confirm the source", ("statistical.explore",)),
                    replace(p.steps[0], depends_on=("prior",)))))
            response = client.post(path + "/turns", params=params, json={
                "question": "Inspect the approved research step.", "execution_mode": "auto"})
            assert response.status_code == 200, response.text
    assert len(feedback) == 1 and (not feedback[0]["ok"] or feedback[0]["output"].get("denied")), feedback
    if stop in {"lost_receipt", "withdrawn"}:
        assert any(record.status == "completed" for record in fixture.orchestrator.operation_store.list_records())
        assert not any(e.entry_type == "delegated_allowance" for e in fixture.repository.get_branch("chain-session")), (
            "Recheck the current plan and receipts before spending the child allowance")
    elif stop == "unverified_child":
        assert "read receipt" in str(feedback[0])
        assert any(record.status == "completed" for record in fixture.orchestrator.operation_store.list_records())
        assert not any(e.entry_type == "delegated_result" for e in fixture.repository.get_branch("chain-session"))
    else:
        assert fixture.orchestrator.operation_store.list_records() == []

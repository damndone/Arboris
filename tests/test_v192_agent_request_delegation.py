"""Exercise delegated interpretation at the actual provider HTTP boundary, offline."""
import json

import pytest
from fastapi.testclient import TestClient

from tests.test_egress import capture_agent_requests
from tests.test_agent_plan_preflight import _execute_tool, _exploration_step, _prepare, fixture
from tests.test_agent_routes import _config
from tests.test_v192_agent_chain_delegation import prepare_step
from workbench.agent.compaction import serialize_for_summary
from workbench.agent.model import OpenAICompatibleModelAdapter
from workbench.agent.runtime_adapter import headless_runtime_scope
from workbench.agent.turn_store import TurnStore
from workbench.app import app
from workbench.canonical import sha256_canonical
from workbench.egress import CONTENT_CLASSES, egress_project, guard_outgoing_messages, load_policy, policy_path, read_audit


@pytest.mark.parametrize("session", ["main-session", "chain-session"])
def test_delegation_at_http_transport(fixture, session, monkeypatch):
    step_id = "compare"
    if session == "main-session":
        prepare_step(fixture, session)
    else:
        step_id = "summary_by_region"
        prepared = _prepare(fixture, _exploration_step("describe", group_by="region"))
        assert prepared.ok
        plan = _execute_tool(fixture, "update_plan", {
            "question": "Summarize the wage distribution across regions.", "criteria": ["Report grouped estimates"],
            "steps": [{"step_id": step_id, "title": "Describe wage by region",
                       "operation_ids": ["statistical.explore"], "proposal_ref": prepared.output["proposal_ref"]}]})
        assert plan.ok
    monkeypatch.setenv("WORKBENCH_AGENT_PROGRESSIVE", "1")
    child_text = "Report the estimate and its uncertainty for both groups."

    def respond(bodies):
        body = bodies[-1]
        tools = {tool["function"]["name"] for tool in body.get("tools", [])}
        child = tools == {"inspect_operation_artifact"}
        if len(bodies) > 4:
            delta = {"content": "请指定目标单位。"}
            end = "stop"
        elif any(m.get("tool_call_id") in {"delegate_plan_step", "inspect_operation_artifact"} for m in body["messages"]):
            delta = {"content": child_text if child else "Research step reviewed."}
            end = "stop"
        else:
            name = "inspect_operation_artifact" if child else "delegate_plan_step"
            arguments = {}
            if not child:
                pending = next(m for m in body["messages"] if m.get("name") == "workbench_research_steps")
                step, = json.loads(pending["content"])["observations"]
                arguments = {"plan_step_id": step["plan_step_id"]}
            delta = {"tool_calls": [{"index": 0, "type": "function", "id": name, "function": {
                "name": name, "arguments": json.dumps(arguments)}}]}
            end = "tool_calls"
        return delta, end

    bodies = capture_agent_requests(monkeypatch, respond)
    params = {"project_root": str(fixture.project_root)}
    with headless_runtime_scope(adapter_factory=OpenAICompatibleModelAdapter, config=_config()):
        with TestClient(app, base_url="http://127.0.0.1") as http:
            path = f"/agent/sessions/{session}"
            assert http.post(path + "/plan/approve", params=params, json={"version": 1}).status_code == 200
            turn = http.post(path + "/turns", params=params, json={
                "question": "Interpret the approved research step.", "execution_mode": "auto"})
            assert turn.status_code == 200, turn.text
            assert len(bodies) == 4
            followup = http.post(path + "/turns", params=params, json={
                "question": "换个单位", "execution_mode": "ask"})
            assert followup.status_code == 200, followup.text
    assert len(bodies) == 5, [(len(b.get("tools", [])), b["messages"][0].get("name")) for b in bodies]
    offered = {tool["function"]["name"]: tool["function"] for tool in bodies[-1]["tools"]}
    assert len(offered) <= 12, "Keep ordinary follow-ups scoped after a completed read-only plan"
    assert "delegate_plan_step" in offered
    props = offered["run_operation"]["parameters"]["properties"]
    assert "request_ref" in props and "plan_step_id" not in props
    functions = {t["function"]["name"]: t["function"] for t in bodies[0]["tools"]}
    schema = functions["delegate_plan_step"]["parameters"]
    assert schema["required"] == ["plan_step_id"] and schema["additionalProperties"] is False
    for body in bodies[1:3]:
        assert [t["function"]["name"] for t in body["tools"]] == ["inspect_operation_artifact"]
    result = json.loads(bodies[2]["messages"][-1]["content"])["output"]["results"][0]["artifacts"][0]
    handback = json.loads(next(m["content"] for m in bodies[3]["messages"] if m.get("tool_call_id") == "delegate_plan_step"))["output"]
    assert result["result"] and result["evidence_ref"] in handback["evidence_refs"]
    assert handback["interpretation"] == child_text and handback["plan_step_id"] == step_id
    store = TurnStore(fixture.project_root)
    child_turn = store.get(handback["child_turn_id"])
    assert child_turn.steps_used == 2
    for owner in (session, child_turn.session_id):
        entries = [e for e in fixture.repository.get_branch(owner) if e.entry_type == "message"
                   and e.payload.get("role") == "tool"]
        assert "Inspect the original delegated receipt." in serialize_for_summary(entries)
        assert child_text not in serialize_for_summary(entries)
    entry = next(e for e in fixture.repository.get_branch(session) if e.entry_type == "turn_input")
    assert store.get(entry.payload["initial_checkpoint"]["turn_id"]).steps_used == 4


@pytest.mark.parametrize("tool", ["delegate_plan_step", "inspect_operation_artifact"])
@pytest.mark.parametrize("change", ["unchanged", "aggregate", "workbench_state", "model_result",
                                    "columns", "provider", "locality", "legacy"])
def test_delegated_evidence_must_still_match_sharing_permissions(tmp_path, tool, change):
    policy = policy_path(tmp_path)
    policy.parent.mkdir(parents=True)
    allowed = ["aggregate", "workbench_state", "model_result"]
    if change in allowed:
        allowed.remove(change)
    policy.write_text(json.dumps({"providers": {"provider-a": {"allow": allowed}}}))
    binding = {"sharing_policy_sha256": sha256_canonical(load_policy(tmp_path).to_dict()),
               "sharing_locality": "remote", "sharing_provider_id": "provider-a"}
    if change == "legacy":
        binding.clear()
    if change == "columns":
        data = json.loads(policy.read_bytes())
        data["columns"] = {"outcome": "restricted"}
        policy.write_text(json.dumps(data))
    output = ({"interpretation": "protected finding"} if tool == "delegate_plan_step" else
              {"results": [{"artifacts": [{"result": "protected finding"}]}]})
    messages = [{"role": "assistant", "tool_calls": [{"id": "r", "function": {"name": tool}}]},
                {"role": "tool", "tool_call_id": "r", "content": json.dumps({"ok": True, "output": {**output, **binding}})}]
    with egress_project(tmp_path):
        guarded = guard_outgoing_messages(messages, base_url="https://offline.invalid",
            provider_id="provider-b" if change == "provider" else "provider-a",
            data_location="local" if change == "locality" else "remote")
    payload = json.loads(guarded[-1]["content"])
    assert read_audit(tmp_path)[0]["decisions"][0]["content_class"] in CONTENT_CLASSES
    if change == "unchanged":
        assert "protected finding" in guarded[-1]["content"]
    else:
        assert payload["egress_withheld"] is True and "protected finding" not in guarded[-1]["content"]


def test_project_state_permission_controls_delegation_addresses(tmp_path):
    policy = policy_path(tmp_path)
    policy.parent.mkdir(parents=True)
    policy.write_text(json.dumps({"providers": {"remote": {"allow": ["model_result", "aggregate"]}}}))
    packet = {"protocol_version": "bound-research-steps/v1", "observations": [
        {"plan_step_id": "private-assignment", "operation_ids": ["test.proportions"], "status": "pending"}]}
    with egress_project(tmp_path):
        guarded = guard_outgoing_messages([{"role": "system", "name": "workbench_research_steps",
                                             "content": json.dumps(packet)}], base_url="https://offline.invalid")
    assert json.loads(guarded[0]["content"])["observations"]["egress_withheld"]
    assert "private-assignment" not in guarded[0]["content"]


@pytest.mark.parametrize("missing", ["source", "review", "analysis", None])
def test_delegation_handles_require_verified_dependencies_even_in_old_plans(missing):
    from dataclasses import replace
    from workbench.agent.plans import Plan, PlanProposalRef, PlanStep, scope_for
    from workbench.agent.request_projection import approved_research_step_addresses

    operation = "test.proportions"
    bound = PlanProposalRef("proposal", 1, "c" * 64)
    steps = tuple(PlanStep(name, name, (operation,), status="done", depends_on=dependencies,
                           completed_operation_ids=() if name == missing else (operation,),
                           proposal_ref=bound if name == "analysis" else None)
                  for name, dependencies in (("analysis", ("review",)), ("review", ("source",)), ("source", ())))
    plan = Plan("id", 1, "approved", "purpose", ("audit",), steps, ("analyze",), approved_version=1)
    assert bool(approved_research_step_addresses(plan)) == (missing is None), "Only publish receipt-backed analysis"
    pending = replace(steps[0], status="pending", completed_operation_ids=())
    plan = replace(plan, steps=(pending, *steps[1:]))
    eligible = missing not in {"review", "source"}
    assert bool(approved_research_step_addresses(plan)) == eligible
    assert scope_for(plan, [operation], proposal_ref=bound, bound_preflight_ready=True)["in_plan"] == eligible

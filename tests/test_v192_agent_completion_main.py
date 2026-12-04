"""Project Main recovers on its own registered source and keeps review cards session-bound."""
import pytest
from fastapi.testclient import TestClient

from tests.test_agent_routes import _config
from tests.test_v192_agent_completion_plan_obligations import runtime_for, step
from tests.test_read_only_analysis import _explore
from workbench.agent.chains import session_owns_chain
from workbench.agent.model import ModelStreamEvent
from workbench.agent.plans import PlanProposalRef, PlanStore
from workbench.agent.plan_preflight import PlanBindingError, resolve_proposal
from workbench.agent.proposals import ProposalStore
from workbench.app import app
from workbench.http import agent_route_runtime, agent_turn_routes


def test_project_main_recovers_on_its_approved_source_and_another_session_cannot_decide_its_card(tmp_path, monkeypatch):
    fixture = runtime_for(tmp_path)
    params = {"project_root": str(fixture.project_root)}
    question = "Describe the regions, then fit a wage model for the full research report."
    operations = [_explore("counts", "region"), {"step_id": "fit", "operation_id": "model.genesis", "spec": {
        "model_family": "ols", "branches": [{"branch_id": "model", "outcome": "wage", "predictors": ["group"]}]}}]
    steps = [step(o["step_id"], o["operation_id"], o["step_id"] + " output") for o in operations]
    steps[1]["depends_on"] = ["counts"]
    draft = {"question": question, "steps": steps, "criteria": ["Counts", "Fit"], "allowed_classes": ["analyze", "derive"],
        "completion": {"scope": "analysis", "playbooks": ["panel"],
                       "source": {"run_id": fixture.run_id, "artifact_id": fixture.artifact_id},
                       "requirements": [{"id": o["step_id"], "covers": [{"criterion_index": i}], "operation": o}
                                        for i, o in enumerate(operations)]}}
    stage = "setup"
    requests = []

    class Tape:
        def __init__(self, config):
            self.config = config

        async def stream(self, request):
            if request.tools:
                requests.append((stage, {t["tool_id"] for t in request.tools}))
            if stage == "setup" and len(requests) == 1:
                yield ModelStreamEvent.tool_call_delta(request.request_id, {"tool_call_id": "declare",
                    "tool_id": "update_plan", "arguments": draft})
                yield ModelStreamEvent.done(request.request_id, "tool_calls")
            elif request.tools and stage == "foreign" and sum(phase == stage for phase, _ in requests) == 1:
                yield ModelStreamEvent.tool_call_delta(request.request_id, {"tool_call_id": "foreign-card",
                    "tool_id": "run_operation", "arguments": {"proposal_ref": foreign_ref.to_dict()}})
                yield ModelStreamEvent.done(request.request_id, "tool_calls")
            else:
                yield ModelStreamEvent.text_delta(request.request_id, "The counts are ready.")
                yield ModelStreamEvent.done(request.request_id)

    monkeypatch.setattr(agent_route_runtime, "load_llm_config", _config)
    monkeypatch.setattr(agent_turn_routes, "_agent_model_adapter", Tape)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        main = client.post("/agent/sessions", params=params, json={"role": "main"}).json()["session_id"]
        turns = "/agent/sessions/" + main + "/turns"
        body = {"question": question, "execution_mode": "auto"}
        assert client.post(turns, params=params, json=body).status_code == 200
        plan = PlanStore(fixture.repository.root).current(main)
        assert client.post("/agent/sessions/" + main + "/plan/approve", params=params, json={"version": plan.version}).status_code == 200
        stage = "early"
        assert client.post(turns, params=params, json=body).status_code == 200
        other = client.post("/agent/sessions", params=params, json={"role": "main"}).json()["session_id"]

    early_tools, = [tool_ids for phase, tool_ids in requests if phase == "early"]
    assert {"run_operation", "update_plan", "inspect_analysis_completion"} <= early_tools
    records = [r for r in fixture.orchestrator.operation_store.list_records() if r.changes.get("steps")]
    assert [r.changes["steps"] for r in records] == [[operations[0]]]
    assert records[0].agent_session_id == main
    store = ProposalStore(fixture.repository.root)
    cards = [p for p in store.latest_revisions_for_session(main) if store.latest_status(p.proposal_id) == "pending"]
    assert [p.changes["steps"] for p in cards] == [[operations[1]]]
    owner = cards[0].chain_id
    assert owner == records[0].chain_id and owner != "chain-a"
    assert session_owns_chain(fixture.repository, session_id=main, chain_id=owner)
    assert not session_owns_chain(fixture.repository, session_id=other, chain_id=owner)
    foreign_ref = PlanProposalRef.of(cards[0])
    with pytest.raises(PlanBindingError, match="does not belong"):
        resolve_proposal(fixture.repository, other, foreign_ref)
    stage = "foreign"
    with TestClient(app, base_url="http://127.0.0.1") as client:
        assert client.post("/agent/sessions/" + other + "/turns", params=params, json=body).status_code == 200
    branch = fixture.repository.get_branch(other)
    denied, = [e.payload for e in branch if e.entry_type == "message" and e.payload.get("role") == "tool"
               and e.payload.get("tool_call_id") == "foreign-card"]
    assert "does not belong to this conversation" in denied["content"]
    assert store.latest_status(foreign_ref.proposal_id) == "pending"
    assert [r for r in fixture.orchestrator.operation_store.list_records() if r.changes.get("steps")] == records


def test_main_cannot_reuse_another_sessions_source_binding(tmp_path):
    from workbench.agent.chains import ChainHeadConflict, ChainStore, main_source_chain_id, operation_source_head

    fixture = runtime_for(tmp_path)
    owner = main_source_chain_id("main-session", fixture.run_id)
    store = ChainStore(fixture.repository.root)
    assert operation_source_head(fixture.repository, "main-session", fixture.run_id) == fixture.run_id
    with pytest.raises(KeyError):
        store.get(owner)
    store.create_root(chain_id=owner, run_family_id="family", active_head_run_id=fixture.run_id,
                      agent_session_id="chain-session")
    with pytest.raises(ChainHeadConflict, match="different session"):
        operation_source_head(fixture.repository, "main-session", fixture.run_id)
    with pytest.raises(ChainHeadConflict, match="different session"):
        fixture.orchestrator._operation_chain("main-session", {"run_id": fixture.run_id})

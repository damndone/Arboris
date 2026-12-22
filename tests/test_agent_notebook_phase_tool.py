"""Planning and execution tools stay on the current scoped Core command."""
import asyncio
import importlib
import pytest

from tests.test_read_only_analysis import _Fixture, _recode, FINGERPRINT
from tests.test_notebook_support import workflow_proposal
from tests.operation_request_fixtures import tool_event, node_conditions
from workbench.agent.model import ModelStreamEvent
from workbench.agent.phases import PhaseRequest, PhaseStep


def _ols_batch(pin, evidence):
    return {"options": [{
        "rank": 1, "rationale": "Estimate the requested model.", "assumptions": [],
        "capability_id": "ols", "option_id": "ols",
        "proposal": workflow_proposal("ols", pin["target"], pin["preconditions"], [{
            "step_id": "estimate", "operation_id": "model.genesis",
            "spec": {"model_family": "ols", "covariance": "unadjusted",
                     "branches": [{"branch_id": "main", "outcome": "y", "predictors": ["x"]}]},
        }]),
        "expected_artifacts": [{"artifact_id": "ols_1", "artifact_type": "model_result",
                                "required": True, "count": 1, "step": None}],
        "evidence_refs": [{"evidence_id": evidence.evidence_id, "result_hash": evidence.result_hash,
                           "source_refs": list(evidence.source_refs)}],
        "comparative_claims": [],
    }]}


@pytest.mark.parametrize("approval", [False, True])
def test_notebook_planning_tool_uses_the_current_core_model_and_budget(tmp_path, monkeypatch, approval):
    module = importlib.import_module("workbench.agent.planning.agent_phase")
    fixture = _Fixture(tmp_path)
    core = fixture.orchestrator._chain("chain-a")[1]
    entered = []

    class Phase:
        episode_id = "shared-episode"
        def request(self, transcript):
            return PhaseRequest([{"role":"user", "content":"Plan from the bound source."}], [])
        async def consume(self, events, *, error=None):
            assert error is None
            return PhaseStep("completed", result="planned", public_result=({"requires_confirmation":True, "proposal":{"operation_id":"operation.multi_step", "changes":{"steps":[]}}} if approval else {"planned":True}))
        def checkpoint(self):
            return {"episode_id":self.episode_id}
        def failure(self, reason, error=None):
            return RuntimeError(reason)

    def factory(**kwargs):
        entered.append(kwargs)
        return Phase()
    monkeypatch.setattr(module, "create_phase", factory)

    class Model:
        def __init__(self): self.requests = []; self.steps = []
        async def stream(self, request):
            self.requests.append(request)
            self.steps.append(core._steps_used)
            if len(self.requests) == 1:
                yield tool_event(
                    request.request_id, "plan", "plan_analysis",
                    {"notebook_id": "source-notebook", "question": "Plan the analysis."},
                )
                yield ModelStreamEvent.done(request.request_id, "tool_calls")
            else:
                yield ModelStreamEvent.text_delta(request.request_id, "Planned.")
                yield ModelStreamEvent.done(request.request_id)

    model = Model()
    core.adapter = model
    result = asyncio.run(core.prompt("Plan the analysis.", budget={"max_steps":3}))
    assert result
    assert len(model.requests) == (2 if approval else 3)
    assert model.steps == ([1, 2] if approval else [1, 2, 3])
    assert entered[0]["core"] is core
    assert entered[0]["orchestrator"] is fixture.orchestrator
    assert {m["session_id"] for m in fixture.repository.list_metadata()} == {"main-session", "chain-session"}


def test_run_operation_is_the_single_operation_tool_entry(tmp_path):
    fixture = _Fixture(tmp_path)
    from tests.test_data_column_cast import _register_source_node_identity
    _register_source_node_identity(fixture.project_root, fixture.run_id)
    registry = fixture.orchestrator.tool_registry("chain-a")
    descriptors = {tool["tool_id"]:tool for tool in registry.descriptors()}
    assert "run_operation" in descriptors
    assert {"propose_operation", "propose_analysis_loop"}.isdisjoint(descriptors)
    assert not any(hasattr(fixture.orchestrator, name) for name in (
        "create_proposal", "execute_confirmed_proposal", "execute_confirmed_fork", "reconcile_confirmed_proposal"))
    request = {"operation_id":"operation.multi_step", "target":{
        "run_id":fixture.run_id, "node_ref":"stage:source", "artifact_id":fixture.artifact_id},
        "preconditions":node_conditions(
            "node-operation-context/v1", FINGERPRINT, fixture.run_id, "single_candidate",
        ),
        "changes":{"steps":[_recode()]}, "evidence_refs":[], "expected_effect":["Derive a column."], "risks":[]}
    result = asyncio.run(registry.execute({"tool_id":"run_operation", "tool_call_id":"run", "arguments":request}, session_id="chain-session"))
    assert result.ok and result.output["requires_confirmation"] is True
    proposal = fixture.orchestrator.proposal_store.latest_revision(result.output["proposal"]["proposal_id"])
    assert proposal.session_id == "chain-session"
    assert fixture.orchestrator.operation_store.list_records() == []


@pytest.mark.parametrize("scenario", ["complete", "changed_source", "preparation_failure", "rebind_checkpoint",
    "revoked", "policy_changed", "claimed", "focus_changed", "option_changed", "before_dispatch", "focus_after_review", "concurrent",
    "restart_provider", "restart_correction", "restart_source_change", "restart_after_publish", "restart_provider_error"])
def test_uploaded_source_plans_on_main_turn_and_executes_one_common_receipt(tmp_path, monkeypatch, scenario):
    from fastapi.testclient import TestClient
    from tests.test_notebook_routes import make_project, store_upload_bytes
    from tests.test_agent_workflow_integration import IdleAdapter
    from workbench.agent.core import AgentCore
    from workbench.agent.events import AgentEventStream
    from workbench.agent.session import JsonlSessionRepository
    from workbench.agent.orchestrator import WorkbenchOrchestrator
    from workbench.agent.context_tools import NodeOperationContextProvider
    from workbench.agent.notebook import NotebookService
    from workbench.agent.notebook.planning_agent import NotebookPlanningAgent
    from workbench.app import app

    project = make_project(tmp_path)
    csv = "y,x\n" + "\n".join(f"{3+i*2+(i%3)*.2},{i}" for i in range(30))
    upload = store_upload_bytes(project, csv.encode(), filename="data.csv")
    service = NotebookService(project)
    notebook = service.ensure_default_projection(dataset={"kind":"dataset", "upload_sha256":upload,
        "filename":"data.csv", "sheet_names":[]}, created_by="test", available_capabilities=["ols"])
    from workbench.agent.planning.factory import _baseline_planning_evidence
    from tests.test_notebook_routes import _trace
    pack = _baseline_planning_evidence(service, notebook.notebook_id,
        service.compile_context(notebook.notebook_id), _trace(project, notebook.notebook_id, notebook.run_family_id))
    evidence = pack.records[0]
    pin = NotebookPlanningAgent._execution_pins(service.compile_context(notebook.notebook_id))["workflow_source"]
    repository = JsonlSessionRepository(project / "workbench")
    repository.create_session("main", chain_id="project", role="main")
    events = AgentEventStream(repository.root)
    requests = []

    class Model:
        async def stream(self, request):
            requests.append(request)
            if scenario == "restart_provider_error" and len(requests) == 2:
                raise OSError("offline provider stream interrupted")
            if scenario == "restart_correction" and len(requests) == 2:
                yield ModelStreamEvent.text_delta(request.request_id, "An untyped answer needs correction.")
                yield ModelStreamEvent.done(request.request_id)
                return
            if scenario in {"restart_provider", "restart_correction", "restart_source_change"} and len(requests) == (3 if scenario == "restart_correction" else 2):
                from tests.test_agent_core_restart import ProcessLost
                raise ProcessLost()
            if len(requests) == 1:
                arguments = {"notebook_id":notebook.notebook_id, "question":"Fit y on x and report the result."}
                tool = "plan_analysis"
            else:
                arguments = _ols_batch(pin, evidence)
                tool = "submit_notebook_option_batch"
            yield tool_event(request.request_id, f"call-{len(requests)}", tool, arguments)
            yield ModelStreamEvent.done(request.request_id, "tool_calls")

    from workbench.agent.turn_journal import TurnJournal, TurnRecoveryRequired
    from workbench.agent.turn_store import TurnStore
    from tests.test_agent_core_restart import ProcessLost
    turns = TurnStore(project)
    core = AgentCore(repository, events, Model(), session_id="main", model_name="offline-model",
        turn_journal=TurnJournal(turns, repository, session_id="main"))
    orchestrator = WorkbenchOrchestrator(repository, events, main_session_id="main",
        context_provider=NodeOperationContextProvider(project))
    orchestrator.register_main("main", core)
    if scenario == "rebind_checkpoint":
        import json
        from dataclasses import replace
        from workbench.agent.planning.agent_phase import create_phase, restore_phase
        args = dict(core=core, orchestrator=orchestrator, chain_id="project")
        live = create_phase(**args, arguments={"notebook_id": notebook.notebook_id, "question": "Fit y on x."})
        saved = json.loads(json.dumps(live.checkpoint()))
        evidence = live.phase.evidence
        monkeypatch.setattr(NotebookService, "compile_evidence_pack", lambda *a, **k: pytest.fail("Reuse saved checks"))
        assert restore_phase(**args, checkpoint=saved).checkpoint()["evidence"] == saved["evidence"]
        altered = replace(evidence.records[0], observations={"row_count": 0})
        for bad in (replace(evidence, source_id="dataset:another"),
                    replace(evidence, records=(altered, *evidence.records[1:]))):
            with pytest.raises(TurnRecoveryRequired, match="evidence"):
                restore_phase(**args, checkpoint={**saved, "evidence": bad.to_dict()})
        assert not requests
        return
    if scenario.startswith("restart_"):
        if scenario == "restart_provider_error":
            original_save = core.turn_journal.save
            def lose_after_error_receipt(*args, **kwargs):
                saved = original_save(*args, **kwargs)
                if args[1] == "phase_received":
                    raise ProcessLost()
                return saved
            monkeypatch.setattr(core.turn_journal, "save", lose_after_error_receipt)
        if scenario == "restart_after_publish":
            original_append = repository.append_once
            def lose_before_summary(session_id, entry_type, payload, **kwargs):
                if entry_type == "message" and payload.get("stop_reason") == "proposal_ready":
                    raise ProcessLost()
                return original_append(session_id, entry_type, payload, **kwargs)
            monkeypatch.setattr(repository, "append_once", lose_before_summary)
        with pytest.raises(ProcessLost):
            asyncio.run(core.prompt("Fit the uploaded dataset.", budget={"max_steps":2 if scenario == "restart_after_publish" else 5, "timeout_s":60}))
        [turn] = turns.list_active()
        saved_request = requests[-1]
        if scenario == "restart_source_change":
            service.set_focus(notebook.notebook_id, user_focus={"goal":"A different research question."})
        repository = JsonlSessionRepository(project / "workbench")
        events = AgentEventStream(repository.root)
        core = AgentCore(repository, events, Model(), session_id="main", model_name="offline-model",
            turn_journal=TurnJournal(TurnStore(project), repository, session_id="main"))
        orchestrator = WorkbenchOrchestrator(repository, events, main_session_id="main",
            context_provider=NodeOperationContextProvider(project))
        orchestrator.register_main("main", core)
        if scenario == "restart_provider_error":
            import json
            asyncio.run(core.resume(turn.turn_id))
            [failure] = [json.loads(e.payload["content"]) for e in repository.get_branch("main")
                         if e.entry_type == "custom_message" and e.payload.get("name") == "workbench_phase_result"]
            assert failure["status"] == "refused" and failure["reason_code"] == "NOTEBOOK_PLANNING_UNAVAILABLE"
            assert "model provider failed: OSError" in failure["message"]
            planning = [r for r in requests if any(t.get("tool_id") == "submit_notebook_option_batch" for t in r.tools or [])]
            assert planning == [saved_request]
            return
        if scenario == "restart_source_change":
            with pytest.raises(TurnRecoveryRequired, match="source"):
                asyncio.run(core.resume(turn.turn_id))
            assert requests[-1] is saved_request
            return
        result = asyncio.run(core.resume(turn.turn_id))
        assert requests[-1].messages == saved_request.messages
        assert turns.get(turn.turn_id).steps_used == len(requests)
        assert turns.get(turn.turn_id).status == "completed"
    else:
        result = asyncio.run(core.prompt("Fit the uploaded dataset.", budget={"max_steps":3, "timeout_s":60}))
    assert result and core._ready_proposal is not None, result
    assert len(requests) == (4 if scenario == "restart_correction" else 3 if scenario in {"restart_provider", "restart_source_change"} else 2)
    assert not (project / "runs" / pin["target"]["run_id"]).exists()
    proposal = core._ready_proposal
    if scenario == "changed_source":
        from workbench.lineage.upload_store import verify_upload
        verify_upload(project, upload).write_bytes(b"y,x\n999,1\n")
    if scenario == "concurrent":
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier, Event
        from workbench.agent.notebook import agent_bridge
        from workbench.agent.execution import OperationClaimConflict
        from workbench.notebook import workflow

        execute = agent_bridge.execute_binding
        review = workflow.ServiceWorkflow._review_workflow
        dispatch = workflow.execute_workflow_option
        ready, started, observed = Barrier(2, timeout=8), Event(), Event()

        def same_review(*args, **kwargs):
            plan = review(*args, **kwargs)
            if ready.wait():
                assert started.wait(8)
            return plan

        def before_binding(*args, **kwargs):
            started.set()
            assert observed.wait(8)
            return dispatch(*args, **kwargs)

        def duplicate(*args):
            try:
                return execute(*args)
            except OperationClaimConflict:
                return None
            finally:
                observed.set()

        def race(*args):
            with ThreadPoolExecutor(2) as pool:
                jobs = [pool.submit(duplicate, *args) for _ in range(2)]
                results = [job.result(timeout=12) for job in jobs]
            assert results.count(None) == 1, "Only the owner may dispatch the pending operation"
            return next(r for r in results if r is not None)

        monkeypatch.setattr(agent_bridge, "execute_binding", race)
        monkeypatch.setattr(workflow.ServiceWorkflow, "_review_workflow", same_review)
        monkeypatch.setattr(workflow, "execute_workflow_option", before_binding)
    if scenario == "focus_after_review":
        from workbench.notebook import workflow

        review = workflow.ServiceWorkflow._review_workflow
        def change_focus(*args):
            plan = review(*args)
            service.set_focus(notebook.notebook_id, user_focus={"selected_text_hash":"changed"})
            return plan

        monkeypatch.setattr(workflow.ServiceWorkflow, "_review_workflow", change_focus)
    if scenario == "before_dispatch":
        from workbench.operation_approvals import OperationApprovalStore
        from workbench.services.operation_service import OperationService

        execute = OperationService.execute_confirmed_operation
        async def revoke(operations, record_id, **options):
            current = operations.operation_store.get(record_id)
            OperationApprovalStore(repository.root).revoke(current.execution["approval_id"], actor_type="user")
            return await execute(operations, record_id, **options)

        monkeypatch.setattr(OperationService, "execute_confirmed_operation", revoke)
    interrupted = []
    if scenario in {"revoked", "policy_changed", "claimed", "focus_changed", "option_changed"}:
        import json
        from workbench.services import notebook_source_materialization as sources
        from workbench.operation_approvals import OperationApprovalStore, PermissionClass

        verified = sources._verified_upload_source
        def before_reservation(*args, **kwargs):
            result = verified(*args, **kwargs)
            records = orchestrator.operation_store.list_records()
            if records and not interrupted:
                [approved] = records
                interrupted.append(approved)
                if scenario == "revoked":
                    OperationApprovalStore(repository.root).revoke(approved.execution["approval_id"], actor_type="user")
                elif scenario == "claimed":
                    orchestrator.operation_store.claim_execution(approved.record_id, execution_key="other", lease_owner="owner")
                elif scenario == "focus_changed":
                    service.set_focus(notebook.notebook_id, user_focus={"selected_text_hash":"changed"})
                elif scenario == "option_changed":
                    service.record_decision(notebook.notebook_id, "ols", decision="deferred", actor="user")
                else:
                    rules = {"deny": [{"class": kind.value} for kind in PermissionClass]}
                    (repository.root / "agent-permissions.json").write_text(json.dumps(rules))
            return result

        monkeypatch.setattr(sources, "_verified_upload_source", before_reservation)
    if scenario == "preparation_failure":
        from workbench.notebook import workflow
        def broken_source(*args, **kwargs):
            raise OSError("source unavailable at compilation")
        monkeypatch.setattr(workflow, "compile_registered_workflow", broken_source)
    with TestClient(app) as client:
        response = client.post(f"/agent/sessions/main/proposals/{proposal['proposal_id']}/confirm",
            params={"project_root":str(project)}, json={"revision":proposal["revision"],
                "fingerprint":proposal["fingerprint"], "active_head_run_id":pin["target"]["run_id"]})
    if scenario == "focus_after_review":
        assert response.status_code == 409, "Check the current goal before starting the reviewed workflow"
        assert service.store.read_option(notebook.notebook_id, "ols").lifecycle_status in {"selected", "proposed"}
        [parent] = orchestrator.operation_store.list_records()
        assert parent.status == "failed"
        return
    if scenario == "before_dispatch":
        from workbench.analysis_ledger import read
        [parent] = orchestrator.operation_store.list_records()
        assert parent.status == "failed", "Reject the bound pending operation when the grant is revoked before dispatch"
        assert parent.error["code"] == "OPERATION_APPROVAL_INVALID"
        assert response.status_code == 409, response.text
        assert [row["status"] for row in read(project) if row.get("record_id") == parent.record_id] == ["failed"]
        return
    if scenario in {"revoked", "policy_changed", "claimed", "focus_changed", "option_changed"}:
        from workbench.analysis_ledger import read
        [approved] = interrupted
        assert not (project / "runs" / pin["target"]["run_id"]).exists(), "Verify the live grant before reserving an upload"
        assert response.status_code == (403 if scenario == "policy_changed" else 409), response.text
        allowed = {"deferred"} if scenario == "option_changed" else {"selected", "proposed"}
        assert service.store.read_option(notebook.notebook_id, "ols").lifecycle_status in allowed
        record = orchestrator.operation_store.get(approved.record_id)
        if scenario == "claimed":
            assert record.execution["claim_owner"] == "owner" and record.status != "failed"
        else:
            assert record.status == "failed" and record.error["phase"] == "prepare"
            assert [row["status"] for row in read(project) if row.get("record_id") == approved.record_id] == ["failed"]
        return
    if scenario == "changed_source":
        assert response.status_code == 409, response.text
        assert not orchestrator.operation_store.list_records()
        return
    assert response.status_code == 200, response.text
    record = response.json()["operation"]
    if scenario == "preparation_failure":
        assert record["status"] == "failed", record
        assert record["error"]["code"] == "WORKFLOW_EXECUTION_FAILED"
        return
    assert record["status"] == "completed", record
    parents = [r for r in orchestrator.operation_store.list_records() if r.operation_id == "operation.multi_step"]
    assert len(parents) == 1 and parents[0].record_id == record["record_id"]
    assert parents[0].agent_session_id == "main"
    if scenario == "concurrent":
        from workbench.analysis_ledger import read
        view = service.store.read_option(notebook.notebook_id, "ols")
        assert len(view.executions) == len(view.execution_results) == 1
        assert [row["status"] for row in read(project) if row.get("record_id") == parents[0].record_id] == ["completed"]
    assert service.store.read_option(notebook.notebook_id, "ols").lifecycle_status == "executed"
    assert {m["session_id"] for m in repository.list_metadata()} == {"main"}
    with TestClient(app) as client:
        repeat = client.post(f"/agent/sessions/main/proposals/{proposal['proposal_id']}/confirm",
            params={"project_root":str(project)}, json={"revision":proposal["revision"],
                "fingerprint":proposal["fingerprint"], "active_head_run_id":pin["target"]["run_id"]})
    assert repeat.status_code == 200, repeat.text
    assert repeat.json()["operation"]["record_id"] == record["record_id"]
    assert len([r for r in orchestrator.operation_store.list_records() if r.operation_id == "operation.multi_step"]) == 1


def test_agent_revalidates_a_stale_card_as_planned_and_the_new_card_executes(tmp_path):
    from fastapi.testclient import TestClient
    from tests.test_notebook_routes import make_project, store_upload_bytes
    from workbench.agent.core import AgentCore
    from workbench.agent.events import AgentEventStream
    from workbench.agent.session import JsonlSessionRepository
    from workbench.agent.orchestrator import WorkbenchOrchestrator
    from workbench.agent.context_tools import NodeOperationContextProvider
    from workbench.agent.notebook import NotebookService
    from workbench.agent.notebook.planning_agent import NotebookPlanningAgent
    from workbench.agent.planning.factory import _baseline_planning_evidence
    from workbench.agent.trace import TraceWriter
    from tests.test_notebook_routes import _trace
    from workbench.app import app

    project = make_project(tmp_path)
    csv = "y,x\n" + "\n".join(f"{3+i*2+(i%3)*.2},{i}" for i in range(30))
    upload = store_upload_bytes(project, csv.encode(), filename="data.csv")
    service = NotebookService(project)
    notebook = service.ensure_default_projection(dataset={"kind":"dataset", "upload_sha256":upload,
        "filename":"data.csv", "sheet_names":[]}, created_by="test", available_capabilities=["ols"])
    evidence = _baseline_planning_evidence(service, notebook.notebook_id, service.compile_context(notebook.notebook_id),
        _trace(project, notebook.notebook_id, notebook.run_family_id)).records[0]
    pin = NotebookPlanningAgent._execution_pins(service.compile_context(notebook.notebook_id))["workflow_source"]
    repository = JsonlSessionRepository(project / "workbench")
    repository.create_session("main", chain_id="project", role="main")
    events = AgentEventStream(repository.root)
    requests = []

    class Model:
        async def stream(self, request):
            requests.append(request)
            if len(requests) == 1:
                tool, arguments = "plan_analysis", {"notebook_id":notebook.notebook_id, "question":"Fit y on x."}
            elif len(requests) == 3:
                tool, arguments = "revalidate_notebook_option", {"proposal_id":old["proposal_id"]}
            else:
                tool, arguments = "submit_notebook_option_batch", _ols_batch(pin, evidence)
            yield tool_event(request.request_id, f"call-{len(requests)}", tool, arguments)
            yield ModelStreamEvent.done(request.request_id, "tool_calls")

    core = AgentCore(repository, events, Model(), session_id="main", model_name="offline-model")
    orchestrator = WorkbenchOrchestrator(repository, events, main_session_id="main",
        context_provider=NodeOperationContextProvider(project))
    orchestrator.register_main("main", core)
    assert asyncio.run(core.prompt("Fit the uploaded dataset.", budget={"max_steps":3, "timeout_s":60}))
    old = dict(core._ready_proposal)
    registry = orchestrator.tool_registry("project")

    def revalidate(proposal_id):
        return asyncio.run(registry.execute({"tool_id":"revalidate_notebook_option", "tool_call_id":f"r-{proposal_id}",
                                             "arguments":{"proposal_id":proposal_id}}, session_id="main"))

    def refusal(result):
        assert not result.ok
        [detail] = result.error_details
        return detail

    def confirm(card):
        with TestClient(app) as client:
            return client.post(f"/agent/sessions/main/proposals/{card['proposal_id']}/confirm",
                params={"project_root":str(project)}, json={"revision":card["revision"],
                    "fingerprint":card["fingerprint"], "active_head_run_id":pin["target"]["run_id"]})

    fresh = revalidate(old["proposal_id"])
    assert fresh.ok and fresh.output["proposal"]["proposal_id"] == old["proposal_id"]
    assert fresh.output["changed_dependencies"] == []
    assert service.store.read_option(notebook.notebook_id, "ols").current_revision.option_revision == 1
    service.set_focus(notebook.notebook_id, user_focus={**notebook.user_focus, "goal":"Fit y on x again."})
    refused = confirm(old)
    assert refused.status_code == 409
    assert refused.json()["error"]["message"] == "This plan is out of date (goal or mode changed). Recheck it before running."
    [note] = [__import__("json").loads(e.payload["content"]) for e in repository.get_branch("main")
              if e.entry_type == "custom_message" and e.payload.get("message_type") == "operation_proposal_refused"]
    assert note["changed_dependencies"] == ["user_focus"]
    assert note["next_call"] == {"tool_id":"revalidate_notebook_option", "arguments":{"proposal_id":old["proposal_id"]}}
    from workbench.agent.context_tools_support.notebook_state import read_notebook_state
    [stale] = read_notebook_state(project, notebook.notebook_id, service)["options"]
    assert (stale["option_id"], stale["current_batch"], stale["freshness_status"]) == ("ols", True, "stale")
    assert stale["changed_dependencies"] == ["goal or mode"]

    assert asyncio.run(core.prompt("The card is stale; recheck it as planned.", budget={"max_steps":3, "timeout_s":60}))

    output = {"proposal":dict(core._ready_proposal), **core._ready_recheck}
    assert output["replaces_proposal_id"] == old["proposal_id"]
    assert output["changed_dependencies"] == ["user_focus"]
    assert orchestrator.proposal_store.latest_status(old["proposal_id"]) == "declined"
    reply = [e for e in repository.get_branch("main") if e.entry_type == "message"][-1].payload["content"]
    assert "what changed: goal or mode." in reply and f"The old card {old['proposal_id']} was withdrawn." in reply
    current = service.store.read_option(notebook.notebook_id, "ols").current_revision
    assert current.option_revision == 2 and current.supersedes_option_revision == 1
    [rechecked] = read_notebook_state(project, notebook.notebook_id, service)["options"]
    assert rechecked["freshness_status"] == "fresh" and "changed_dependencies" not in rechecked
    trace = TraceWriter.replay(project, service.store.ensure_trace_id(notebook.notebook_id))
    [requested] = [e for e in trace if e["event_type"] == "option.revalidation.requested/v1"]
    assert requested["payload"]["actor"] == "agent"
    again = refusal(revalidate(old["proposal_id"]))
    assert again["field"] == "proposal_id" and again["choices"] == [output["proposal"]["proposal_id"]]
    response = confirm(output["proposal"])
    assert response.status_code == 200, response.text
    assert response.json()["operation"]["status"] == "completed"
    assert service.store.read_option(notebook.notebook_id, "ols").lifecycle_status == "executed"
    decided = refusal(revalidate(output["proposal"]["proposal_id"]))
    assert decided["next_call"] == {"tool_id":"plan_analysis",
                                    "arguments":{"notebook_id":notebook.notebook_id, "question":"Fit y on x again."}}
    unknown = refusal(revalidate("missing"))
    assert unknown["field"] == "notebook_id" and notebook.notebook_id in unknown["choices"]


def test_revalidation_refuses_a_card_that_is_not_a_notebook_option(tmp_path):
    fixture = _Fixture(tmp_path)
    from tests.test_data_column_cast import _register_source_node_identity
    _register_source_node_identity(fixture.project_root, fixture.run_id)
    registry = fixture.orchestrator.tool_registry("chain-a")
    request = {"operation_id":"operation.multi_step", "target":{
        "run_id":fixture.run_id, "node_ref":"stage:source", "artifact_id":fixture.artifact_id},
        "preconditions":node_conditions(
            "node-operation-context/v1", FINGERPRINT, fixture.run_id, "single_candidate",
        ),
        "changes":{"steps":[_recode()]}, "evidence_refs":[], "expected_effect":["Derive a column."], "risks":[]}
    card = asyncio.run(registry.execute({"tool_id":"run_operation", "tool_call_id":"run", "arguments":request},
                                        session_id="chain-session")).output["proposal"]

    def revalidate(proposal_id, session_id="chain-session"):
        return asyncio.run(registry.execute({"tool_id":"revalidate_notebook_option", "tool_call_id":"r",
                                             "arguments":{"proposal_id":proposal_id}}, session_id=session_id))

    def refusal(result):
        assert not result.ok
        [detail] = result.error_details
        return detail

    for proposal_id in (card["proposal_id"], "missing", "../escape"):
        detail = refusal(revalidate(proposal_id))
        assert "No Notebook option card" in detail["message"] and "field" not in detail
        assert detail["next_call"] == {"tool_id":"list_project_datasets", "arguments":{}}


@pytest.mark.parametrize("configured, expected", [(60.0, 300.0), (420.0, 420.0), (None, 300.0)])
def test_agent_planning_waits_as_long_as_gui_planning(tmp_path, monkeypatch, configured, expected):
    from types import SimpleNamespace
    from tests.test_notebook_routes import make_project, store_upload_bytes
    from workbench.agent.notebook import NotebookService
    from workbench.agent.planning import agent_phase
    from workbench.agent.planning.factory import planning_provider_timeout_s

    project = make_project(tmp_path)
    upload = store_upload_bytes(project, b"y,x\n1,2\n2,3\n3,5\n", filename="data.csv")
    service = NotebookService(project)
    notebook = service.ensure_default_projection(dataset={"kind":"dataset", "upload_sha256":upload,
        "filename":"data.csv", "sheet_names":[]}, created_by="test", available_capabilities=["ols"])
    config = None if configured is None else SimpleNamespace(timeout_s=configured)
    adapter = SimpleNamespace(config=config) if config is not None else object()
    captured = {}

    class Captured(Exception):
        pass

    def capture(*args, **kwargs):
        captured.update(kwargs)
        raise Captured()

    monkeypatch.setattr(agent_phase, "build_planner", capture)
    core = SimpleNamespace(adapter=adapter, model_name="offline-model")
    orchestrator = SimpleNamespace(notebook_service=service)
    with pytest.raises(Captured):
        agent_phase.create_phase(core=core, orchestrator=orchestrator, chain_id="chain",
                                 arguments={"notebook_id":notebook.notebook_id, "question":"Fit y on x."})
    assert captured["provider_timeout_s"] == expected == planning_provider_timeout_s(config)


def test_a_card_on_a_notebook_source_without_a_stored_run_still_projects(tmp_path):
    from types import SimpleNamespace
    from workbench.api_errors import WorkbenchAPIError
    from workbench.http.agent_route_projection import _proposal_labels

    (tmp_path / "runs").mkdir()
    store = SimpleNamespace(root=tmp_path / "workbench")
    assert _proposal_labels(store, {"target":{"run_id":"notebook_source_d4518e5424b7381b883f10cc"}}) == {}
    with pytest.raises(WorkbenchAPIError):
        _proposal_labels(store, {"target":{"run_id":"../outside"}})


def test_a_planning_failure_reaches_the_agent_as_a_refusal_instead_of_failing_the_turn(tmp_path):
    import json
    from tests.test_notebook_routes import make_project, store_upload_bytes
    from workbench.agent.core import AgentCore
    from workbench.agent.events import AgentEventStream
    from workbench.agent.session import JsonlSessionRepository
    from workbench.agent.orchestrator import WorkbenchOrchestrator
    from workbench.agent.context_tools import NodeOperationContextProvider
    from workbench.agent.notebook import NotebookService

    project = make_project(tmp_path)
    upload = store_upload_bytes(project, ("y,x\n" + "\n".join(f"{i*2+1},{i}" for i in range(20))).encode(),
                                filename="data.csv")
    service = NotebookService(project)
    notebook = service.ensure_default_projection(dataset={"kind":"dataset", "upload_sha256":upload,
        "filename":"data.csv", "sheet_names":[]}, created_by="test", available_capabilities=["ols"])
    repository = JsonlSessionRepository(project / "workbench")
    repository.create_session("main", chain_id="project", role="main")
    events = AgentEventStream(repository.root)
    requests = []

    class Model:
        async def stream(self, request):
            requests.append(request)
            if len(requests) == 1:
                tool, arguments = "plan_analysis", {"notebook_id":notebook.notebook_id, "question":"Fit y on x."}
            elif any(tool.get("tool_id") == "submit_notebook_option_batch" for tool in request.tools or []):
                tool, arguments = "submit_notebook_option_batch", {"options":json.dumps([{"rank":1}])}
            else:
                yield ModelStreamEvent.text_delta(request.request_id, "Planning failed; I will say why.")
                yield ModelStreamEvent.done(request.request_id, "stop")
                return
            yield tool_event(request.request_id, f"call-{len(requests)}", tool, arguments)
            yield ModelStreamEvent.done(request.request_id, "tool_calls")

    core = AgentCore(repository, events, Model(), session_id="main", model_name="offline-model")
    orchestrator = WorkbenchOrchestrator(repository, events, main_session_id="main",
        context_provider=NodeOperationContextProvider(project))
    orchestrator.register_main("main", core)

    assert asyncio.run(core.prompt("Fit the uploaded dataset.", budget={"max_steps":12, "timeout_s":60}))

    [result] = [json.loads(e.payload["content"]) for e in repository.get_branch("main")
                if e.entry_type == "custom_message" and e.payload.get("name") == "workbench_phase_result"]
    assert result["status"] == "refused" and result["reason_code"] == "NOTEBOOK_PLANNING_CONTRACT_INVALID"
    assert "options must be a JSON array" in result["message"]
    assert result["next_call"] == {"tool_id":"plan_analysis",
                                   "arguments":{"notebook_id":notebook.notebook_id, "question":"Fit y on x."}}
    assert core._final_status != "failed" and core._ready_proposal is None

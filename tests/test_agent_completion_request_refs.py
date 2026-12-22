"""Completion requests use the existing approval, execution and completion path."""
from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from types import SimpleNamespace

import pytest

from tests.operation_request_fixtures import call_tool
from tests.test_agent_completion_sensitivity import _fit, _leverage_frame
from tests.test_agent_operation_request_refs import origin, refs
from tests.test_agent_workflow_integration import IdleAdapter
from workbench.agent.chains import ChainStore
from workbench.agent.context_tools import NodeOperationContextProvider
from workbench.agent.core import AgentCore
from workbench.agent.events import AgentEventStream
from workbench.agent.orchestrator import WorkbenchOrchestrator
from workbench.agent.plans import Plan, PlanStep
from workbench.agent.session import JsonlSessionRepository


@pytest.fixture
def analysis(tmp_path):
    project, run_id, contract = _fit(tmp_path, _leverage_frame())
    repository = JsonlSessionRepository(project / "workbench")
    repository.create_session("main", chain_id="project", role="main")
    repository.create_session("chain-session", chain_id="chain-a", role="chain")
    repository.append("chain-session", "message", {"role": "user",
        "content": "Complete the full analysis of the declared relation and its sensitivity."})
    events = AgentEventStream(repository.root)
    orchestrator = WorkbenchOrchestrator(repository, events, main_session_id="main",
        context_provider=NodeOperationContextProvider(project))
    orchestrator.register_chain("chain-a", "chain-session",
        AgentCore(repository, events, IdleAdapter(), session_id="chain-session"))
    ChainStore(repository.root).create_root(chain_id="chain-a", run_family_id="family",
        active_head_run_id=run_id, agent_session_id="chain-session")
    orchestrator.plan_store.save("chain-session", Plan(plan_id="analysis", version=1, status="approved",
        question="Assess the fitted relation and its sensitivity.", criteria=("Retain the declared model and source.",),
        steps=(PlanStep("sensitivity", "Sensitivity fit", ("data.subset", "model.genesis")),
               PlanStep("report", "Report", ("report.compose",), depends_on=("sensitivity",))),
        allowed_classes=("analyze", "derive"), approved_version=1, completion=contract))

    async def runner(proposal, actor="read_only_policy"):
        fingerprint = proposal.preconditions["context_fingerprint"]
        head = proposal.preconditions["active_head_run_id"]
        record = orchestrator.confirm_proposal(proposal.proposal_id, revision=proposal.revision,
            fingerprint=proposal.fingerprint, actor_type=actor,
            current_context_fingerprint=fingerprint, current_active_head_run_id=head)
        return await orchestrator.execute_confirmed_operation(record.record_id, project_root=project,
            current_context_fingerprint=fingerprint, current_active_head_run_id=head)

    orchestrator.read_only_runner = runner
    return SimpleNamespace(project=project, run_id=run_id, contract=contract, repository=repository,
        orchestrator=orchestrator, runner=runner)


def inspect(case, *, invocation="inspect", arguments=None):
    metadata, _ = origin(case.repository, session_id="chain-session", invocation=invocation)
    result = call_tool(case.orchestrator.tool_registry("chain-a"), invocation, "inspect_analysis_completion",
        arguments or {}, session_id="chain-session", metadata=metadata)
    assert result.ok, (result.error, result.error_details)
    return result.output


def run_ref(case, reference, *, call_id="run-ref", overrides=None):
    return call_tool(case.orchestrator.tool_registry("chain-a"), call_id, "run_operation",
        {"request_ref": reference, **(overrides or {})}, session_id="chain-session",
        metadata={"command_id": "operation-command", "provider_step": 2,
            "tool_call_id": call_id, "invocation_id": call_id})


def test_request_batch_uses_one_schema_and_rechecks_on_resolution(analysis, monkeypatch):
    agent = analysis.orchestrator
    sid = "chain-session"
    result = agent._completion_check(sid, suggest=True)
    result["sensitivity_options"] *= 3
    metadata, _ = origin(analysis.repository, session_id=sid)
    registry = agent.operation_registry
    schema = registry.proposal_tool_schema
    module = refs()
    validate = module.validate
    built, checked = [], []

    def build(**kwargs):
        built.append(True)
        declaration = schema(**kwargs)
        assert [branch["properties"]["operation_id"]["const"] for branch in declaration["oneOf"]] == [
            "operation.multi_step"], "Validate a workflow reference against its own declared operation only"
        return declaration

    def check(request, definition):
        checked.append(request.operation_id)
        return validate(request, definition)

    monkeypatch.setattr(registry, "proposal_tool_schema", build)
    monkeypatch.setattr(module, "validate", check)
    items = module.offer_completion_requests(agent, session_id=sid, result=result, metadata=metadata)["operation_requests"]
    assert (len(items), len(built), len(checked)) == (3, 1, 3), "Bind and validate against one request-local schema"
    module.resolve_completion_request(agent, session_id=sid, request_ref=items[-1]["request_ref"])
    assert (len(built), len(checked)) == (2, 4), "Recheck the current registry when consuming the reference"

    from copy import deepcopy

    result = deepcopy(result)
    invalid = deepcopy(result["sensitivity_options"][0])
    invalid["workflow"]["steps"] = []
    invalid["label"] = "invalid"
    result["sensitivity_options"] = [invalid, dict(invalid, label="incomplete", workflow=None),
                                     dict(result["sensitivity_options"][0], label="valid")]
    metadata, _ = origin(analysis.repository, session_id=sid, invocation="inspect-again")
    view = module.offer_completion_requests(agent, session_id=sid, result=result, metadata=metadata)
    only, = view["operation_requests"]
    assert only["label"] == "valid" and len(view["operation_request_refs_unavailable"]) == 2
    assert module.read(analysis.repository, session_id=sid, request_ref=only["request_ref"])["arguments"]["target"] == only["source"]


def test_internal_request_validator_fault_uses_the_existing_tool_error_trace(analysis, monkeypatch, caplog):
    case = analysis
    module = refs()

    def broken_validator(*args):
        raise RuntimeError("unexpected validator fault")

    monkeypatch.setattr(module, "validate", broken_validator)
    metadata, _ = origin(case.repository, session_id="chain-session")
    result = call_tool(case.orchestrator.tool_registry("chain-a"), "inspection", "inspect_analysis_completion",
        {}, session_id="chain-session", metadata=metadata)
    assert not result.ok and result.error == "RuntimeError" and result.error_id
    assert result.output is None and result.error_details is None
    assert "unexpected validator fault" in caplog.text
    assert "unexpected validator fault" not in json.dumps(result.to_payload())
    assert not any(entry.entry_type == module.ENTRY_TYPE for entry in case.repository.get_branch("chain-session"))


@pytest.mark.parametrize("mode", ["ask", "auto"])
def test_sensitivity_then_report_use_real_mode_approval_execution_and_completion(analysis, mode):
    case = analysis
    case.orchestrator.execution_mode = mode
    output = inspect(case)
    [offered] = [item for item in output["operation_requests"] if item["kind"] == "sensitivity"]
    saved = refs().read(case.repository, session_id="chain-session", request_ref=offered["request_ref"])
    assert saved["arguments"]["changes"]["steps"] == output["sensitivity_options"][0]["workflow"]["steps"]
    assert saved["arguments"]["target"]["run_id"] == case.run_id
    assert case.orchestrator.operation_store.list_records() == []
    result = run_ref(case, offered["request_ref"])
    assert result.ok, (result.error, result.error_details)
    # The existing model.genesis risk floor applies in both modes, even with an approved plan.
    assert result.output["requires_confirmation"] is True and result.output["permission_class"] == "high"
    assert not case.orchestrator.operation_store.list_records()
    proposal = case.orchestrator.proposal_store.latest_revision(result.output["proposal"]["proposal_id"])
    assert asyncio.run(case.runner(proposal, "user")).status == "completed"
    after_fit = inspect(case, invocation="inspect-report")
    assert after_fit["missing"] == ["report:registered_nonempty"]
    assert "request_ref" in after_fit["next_step"]
    [report] = [item for item in after_fit["operation_requests"] if item["kind"] == "report"]
    registered = refs().read(case.repository, session_id="chain-session", request_ref=report["request_ref"])
    assert registered["arguments"]["changes"]["steps"][0]["spec"] == after_fit["compose_report"]["spec"]
    if mode == "ask":
        from copy import deepcopy
        invalid = deepcopy(registered["arguments"])
        invalid["changes"]["steps"][0]["spec"]["result_refs"][0]["artifact_id"] = "stale"
        seq = case.orchestrator.events.replay("chain-session")[-1].seq
        refused = call_tool(case.orchestrator.tool_registry("chain-a"), "stale", "run_operation", invalid,
            session_id="chain-session")
        assert not refused.ok and "result_refs[0]" in str(refused.error_details), "Verify sources before confirmation"
        assert not any(e.event_type in {"proposal_ready", "needs_confirmation"}
                       for e in case.orchestrator.events.replay("chain-session", after_seq=seq))
    rendered = run_ref(case, report["request_ref"], call_id="report-ref")
    assert rendered.ok, rendered
    if rendered.output.get("requires_confirmation"):
        proposal = case.orchestrator.proposal_store.latest_revision(rendered.output["proposal"]["proposal_id"])
        assert asyncio.run(case.runner(proposal, "user")).status == "completed"
    else:
        assert rendered.output["executed"] and rendered.output["operation"]["status"] == "completed", rendered
    checked = case.orchestrator._completion_check("chain-session")
    assert checked["status"] == "requirements_met" and checked["missing"] == []
    assert checked["criteria_verification"]["unbound_slots"] == [{"criterion_index": 0}]
    repeated = run_ref(case, report["request_ref"], call_id="repeated-report-ref")
    assert not repeated.ok and "OPERATION_REQUEST_REF_UNAVAILABLE" in str(repeated.error_details), repeated
    assert len([r for r in case.orchestrator.operation_store.list_records() if r.workflow_step_id is None]) == 2


@pytest.mark.parametrize("spec, depends_on", [({}, ["primary_fit", "sensitivity_fit"]),
                                               ({"required_steps": ["primary_fit"]}, [])])
def test_a_lone_report_over_earlier_steps_is_refused_with_the_server_bound_report_request(analysis, spec, depends_on):
    """Round eb562affa: three lone report steps named steps of earlier workflows and were refused with directions
    to another tool. The refusal now carries the report request the completion check offers; nothing runs."""
    case = analysis
    offered = next(item for item in inspect(case)["operation_requests"] if item["kind"] == "sensitivity")
    proposal = case.orchestrator.proposal_store.latest_revision(run_ref(case, offered["request_ref"]).output["proposal"]["proposal_id"])
    assert asyncio.run(case.runner(proposal, "user")).status == "completed"
    records = len(case.orchestrator.operation_store.list_records())
    metadata, _ = origin(case.repository, session_id="chain-session", invocation="lone-report")
    report = {"operation_id": "operation.multi_step", "target": {"run_id": case.run_id, "node_ref": "stage:cleaned"},
              "changes": {"steps": [{"step_id": "report", "operation_id": "report.compose", "spec": spec,
                                     "depends_on": depends_on}]}}
    refused = call_tool(case.orchestrator.tool_registry("chain-a"), "lone-report", "run_operation", report,
        session_id="chain-session", metadata=metadata)
    assert not refused.ok
    message = refused.error_details[0]["message"]
    reference = json.loads(message[message.index('{"request_ref"'):].split("}", 1)[0] + "}")["request_ref"]
    assert "Nothing ran" in message and len(case.orchestrator.operation_store.list_records()) == records
    rendered = run_ref(case, reference, call_id="report-from-refusal")
    assert rendered.ok, rendered
    saved = refs().read(case.repository, session_id="chain-session", request_ref=reference)
    assert saved["arguments"]["changes"]["steps"][0]["spec"]["result_refs"]


@pytest.mark.parametrize("fault", [
    "empty", "missing_result", "missing_curve", "missing_review", "project_allow", "session_allow", "before_producer",
])
def test_auto_unbound_report_keeps_the_approved_slot_for_the_verified_request(analysis, fault):
    from workbench.agent.operation_outcome import outcome_extras
    from workbench.agent.permissions import Grants, PermissionClass, Rule, Rules

    case = analysis
    session_id = "chain-session"
    orchestrator = case.orchestrator
    orchestrator.execution_mode = "auto"
    [sensitivity] = inspect(case)["operation_requests"]
    pending = run_ref(case, sensitivity["request_ref"], call_id="fixture-sensitivity")
    assert pending.ok and pending.output["requires_confirmation"]
    proposal = orchestrator.proposal_store.latest_revision(pending.output["proposal"]["proposal_id"])
    fit = asyncio.run(case.runner(proposal, "user"))
    assert fit.status == "completed", fit.error
    outcome_extras(case.project, session_id, fit)

    if fault == "before_producer":
        def group_report_and_exploration(plan):
            first, report = plan.steps
            return replace(plan, steps=(first, replace(report, operation_ids=("report.compose", "statistical.explore"))))

        orchestrator.plan_store.update(session_id, group_report_and_exploration)

    plan_before = orchestrator.plan_store.current(session_id)
    assert [(step.step_id, step.status) for step in plan_before.steps] == [
        ("sensitivity", "done"), ("report", "pending")]
    check = inspect(case, invocation="inspect-exact-report")
    assert check["missing"] == ["report:registered_nonempty"]
    [report] = check["operation_requests"]
    offered = refs().read(case.repository, session_id=session_id, request_ref=report["request_ref"])
    request = offered["arguments"]
    [step] = request["changes"]["steps"]
    steps = [{**step, "spec": {}}]
    if fault == "missing_result":
        first, *others = step["spec"]["result_refs"]
        steps[0]["spec"]["result_refs"] = [{**first, "artifact_id": "unavailable_model"}, *others]
    if fault == "missing_curve":
        steps[0]["spec"] = {**step["spec"], "specification_curve": {
            "workflow_id": "unavailable_frozen_workflow", "term": "density", "estimand": "slope",
        }}
    if fault == "missing_review":
        steps[0]["spec"] = {**step["spec"], "research_review": {
            "session_id": session_id, "review_id": "0" * 64,
        }}
    if fault == "before_producer":
        steps.append({"step_id": "explore", "operation_id": "statistical.explore", "spec": {
            "operation": "summarize", "selected_columns": ["density"], "options": {},
        }})
    unbound_request = {**request, "changes": {"steps": steps}}
    report_rule = Rule(PermissionClass.DERIVE, "report.compose")
    if fault == "project_allow":
        orchestrator.permission_rules = Rules(allow=(report_rule,))
    if fault == "session_allow":
        orchestrator.session_grants = Grants(frozenset({report_rule}))

    records_before = orchestrator.operation_store.list_records()
    events_before = orchestrator.events.replay(session_id)
    rejected = call_tool(orchestrator.tool_registry("chain-a"), "unbound-report", "run_operation",
        unbound_request, session_id=session_id, metadata={"command_id": "report-command", "provider_step": 2,
            "tool_call_id": "unbound-report", "invocation_id": "unbound-report"})
    assert rejected.ok, (rejected.error, rejected.error_details)
    assert rejected.output.get("error_code") == "PLAN_REPORT_RESULT_REFS_REQUIRED", rejected.output
    if fault == "missing_curve":
        assert "no bounded pre-execution specification snapshot exists" in rejected.output["guidance"]
    if fault == "missing_review":
        assert "research review is unavailable on this conversation branch" in rejected.output["guidance"]
    assert rejected.output["executed"] is False and not rejected.output.get("requires_confirmation")
    assert "request_ref" in rejected.output["delivery_check"]["next_step"]
    assert orchestrator.operation_store.list_records() == records_before
    assert orchestrator.plan_store.current(session_id) == plan_before
    assert not [event for event in orchestrator.events.replay(session_id, after_seq=events_before[-1].seq)
                if event.event_type in {"proposal_ready", "needs_confirmation"}]

    orchestrator.permission_rules = None
    orchestrator.session_grants = None
    completed = run_ref(case, report["request_ref"], call_id="verified-report")
    assert completed.ok, (completed.error, completed.error_details)
    assert completed.output["executed"] and completed.output["authorized_by"] == "approved_plan", completed.output
    record = orchestrator.operation_store.get(completed.output["operation"]["record_id"])
    assert record.status == "completed"
    after = orchestrator.plan_store.current(session_id)
    assert after.approved_version == plan_before.approved_version
    assert after.steps[-1].completed_operation_ids == ("report.compose",)
    if fault != "before_producer":
        assert after.steps[-1].status == "done"
    for suffix in ("html", "pdf"):
        path = case.project / "runs" / case.run_id / "reports" / f"{record.outputs['workflow_id']}.{suffix}"
        assert path.stat().st_size > 0
    assert orchestrator._completion_check(session_id)["status"] == "requirements_met"


@pytest.mark.parametrize("change", ["head", "plan", "contract", "source", "context", "user_scope"])
def test_reference_refuses_changed_bindings_before_creating_a_proposal(analysis, monkeypatch, change):
    case = analysis
    [offered] = inspect(case)["operation_requests"]
    if change == "head":
        monkeypatch.setattr(case.orchestrator, "_resolve_chain_head", lambda chain, requested: "another-head")
    elif change == "plan":
        case.orchestrator.plan_store.update("chain-session", lambda p: replace(p, criteria=("Changed criterion.",)))
    elif change == "contract":
        case.orchestrator.operation_registry.require("operation.multi_step").proposal_schema["description"] = "Changed contract"
    elif change == "source":
        data = case.project / "runs" / case.run_id / "processed/cleaned_dataset.parquet"
        data.write_bytes(data.read_bytes() + b"changed")
    elif change == "user_scope":
        case.repository.append("chain-session", "message", {"role": "user",
            "content": "Stop this analysis. Only show already saved results."})
    else:
        original = case.orchestrator.context_provider.inspect_node_context
        monkeypatch.setattr(case.orchestrator.context_provider, "inspect_node_context",
            lambda request: {**original(request), "context_fingerprint": "changed-context"})
    rejected = run_ref(case, offered["request_ref"])
    assert not rejected.ok and "inspect_analysis_completion" in str(rejected.error_details), rejected
    assert case.orchestrator.operation_store.list_records() == []
    assert not (case.repository.root / "proposals").exists() or not list((case.repository.root / "proposals").glob("*.jsonl"))


def test_reference_is_resolved_by_a_fresh_orchestrator_after_restart(analysis):
    case = analysis
    [offered] = inspect(case)["operation_requests"]
    repository = JsonlSessionRepository(case.repository.root)
    events = AgentEventStream(repository.root)
    fresh = WorkbenchOrchestrator(repository, events, main_session_id="main",
        context_provider=NodeOperationContextProvider(case.project))
    fresh.register_chain("chain-a", "chain-session", AgentCore(repository, events, IdleAdapter(), session_id="chain-session"))
    resumed = run_ref(SimpleNamespace(orchestrator=fresh), offered["request_ref"])
    assert resumed.ok, (resumed.error, resumed.error_details)
    assert resumed.output["requires_confirmation"] and resumed.output["permission_class"] == "high"
    assert resumed.output["proposal"]["target"]["run_id"] == case.run_id
    assert fresh.operation_store.list_records() == []


def test_reference_rejects_overrides_and_preserves_existing_permission_denial(analysis):
    from workbench.agent.permissions import PermissionClass, Rule, Rules

    case = analysis
    [offered] = inspect(case)["operation_requests"]
    overwritten = run_ref(case, offered["request_ref"], overrides={"changes": {}})
    assert not overwritten.ok and overwritten.error == "invalid_tool_arguments"
    case.orchestrator.permission_rules = Rules(deny=(Rule(PermissionClass.HIGH, "operation.multi_step"),))
    denied = run_ref(case, offered["request_ref"], call_id="denied-ref")
    assert denied.ok and denied.output.get("denied") and denied.output.get("executed") is False, denied.output
    assert case.orchestrator.operation_store.list_records() == []


def test_public_projection_keeps_readable_reference_and_optional_source_cannot_retarget_it(analysis, monkeypatch):
    case = analysis
    check = case.orchestrator._completion_check

    def large_check(session_id, *, suggest=False):
        result = check(session_id, suggest=suggest)
        result["evidence_catalog"] = [{"large_explanation": "x" * 30_000}]
        return result

    monkeypatch.setattr(case.orchestrator, "_completion_check", large_check)
    output = inspect(case, arguments={"source": {"run_id": "unrelated", "artifact_id": "user-selected"}})
    [offered] = output["operation_requests"]
    assert offered["label"] and offered["source"]["run_id"] == case.run_id
    assert "…" not in offered["request_ref"] and len(json.dumps(output)) <= 12_000
    saved = refs().read(case.repository, session_id="chain-session", request_ref=offered["request_ref"])
    assert saved["arguments"]["target"]["run_id"] == case.run_id
    assert saved["arguments"]["changes"]["steps"]
    assert output["source"] is None


def test_report_reference_requires_a_unique_verified_dataset_target(analysis, monkeypatch):
    from workbench.graph_store import GraphStore

    case = analysis
    check = case.orchestrator._completion_check

    def report_check(session_id, *, suggest=False):
        result = check(session_id, suggest=suggest)
        result.pop("sensitivity_options", None)
        result["compose_report"] = {"operation_id": "report.compose", "spec": {"result_refs": [
            {"run_id": case.run_id, "artifact_id": "ols_1", "role": "primary"}]}}
        return result

    monkeypatch.setattr(case.orchestrator, "_completion_check", report_check)
    graph_store = GraphStore(case.project / "runs")
    graph = graph_store.read(case.run_id)
    node = graph.nodes["stage:cleaned"]
    graph.nodes["stage:ambiguous"] = replace(node, id="stage:ambiguous")
    graph_store.write(graph)
    output = inspect(case)
    assert not output.get("operation_requests")
    assert "ambiguous" in str(output["operation_request_refs_unavailable"])
    assert output["compose_report"]["spec"]["result_refs"][0]["artifact_id"] == "ols_1"

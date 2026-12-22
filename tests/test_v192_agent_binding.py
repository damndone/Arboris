"""Server-owned exact proposal binding over the public tool and plan approval paths."""
import json

import pytest
from fastapi.testclient import TestClient

from tests.test_agent_plan_preflight import (
    PLAN, SESSION, _arguments, _execute_tool, _plan, _prepare, _test_step, fixture,
)
from workbench import analysis_ledger
from workbench.app import app
from workbench.http.agent_operation_routes import _run_read_only_proposal


@pytest.mark.parametrize("prepare_first", [False, True])
def test_auto_approval_and_execution_use_the_same_proposal_without_model_refs(fixture, prepare_first):
    orchestrator = fixture.orchestrator
    orchestrator.execution_mode = "auto"
    orchestrator.read_only_runner = lambda proposal, actor=None: _run_read_only_proposal(
        fixture.project_root, orchestrator, proposal, actor)
    workflow = _test_step(["a", "b"])
    if prepare_first:
        prepared = _prepare(fixture, workflow)
    draft = _plan(fixture)
    assert draft.ok and draft.output["requires_confirmation"]
    if not prepare_first:
        prepared = _prepare(fixture, workflow)
    assert prepared.ok and prepared.output["prepared"]
    plan = orchestrator.plan_store.current(SESSION)
    ref = prepared.output["proposal_ref"]
    assert plan.steps[0].to_dict().get("proposal_ref") == ref
    assert orchestrator.operation_store.list_records() == []

    with TestClient(app) as client:
        params = {"project_root": str(fixture.project_root)}
        preflight = client.get(PLAN + "/preflight", params=params)
        assert preflight.json()["status"] == "ready"
        approved = client.post(PLAN + "/approve", params=params, json={"version": plan.version})
        assert approved.status_code == 200, approved.text
    [criteria] = [event for event in analysis_ledger.read(fixture.project_root)
                  if event.get("event_type") == "criteria_fixed"]
    assert criteria["plan_snapshot"]["steps"][0]["proposal_ref"] == ref
    result = _execute_tool(fixture, "run_operation", _arguments(fixture, [workflow]))
    assert result.ok and result.output["operation"]["status"] == "completed", result
    assert result.output["proposal_id"] == ref["proposal_id"]
    assert orchestrator.plan_store.current(SESSION).steps[0].status == "done"


def test_model_declarations_leave_proposal_references_to_the_server(fixture):
    for tool in fixture.orchestrator.tool_registry("chain-a").descriptors():
        if tool["tool_id"] in {"run_operation", "update_plan"}:
            assert "proposal_ref" not in json.dumps(tool)


@pytest.mark.parametrize("legacy_shape", ["reference", "operation", "full"])
def test_recorded_ask_requests_before_any_plan_reach_ordinary_confirmation(fixture, legacy_shape):
    fixture.orchestrator.execution_policy = "proposal_only"
    workflow = _test_step(["a", "b"])
    ref = _prepare(fixture, workflow).output["proposal_ref"]
    args = {"proposal_ref": ref}
    if legacy_shape == "operation":
        args.update(operation_id="operation.multi_step", operation_version="v1")
    elif legacy_shape == "full":
        args.update(_arguments(fixture, [workflow]))
    result = _execute_tool(fixture, "run_operation", args)
    assert result.ok and result.output["requires_confirmation"], result
    assert result.output["proposal"]["proposal_id"] == ref["proposal_id"]
    assert fixture.orchestrator.operation_store.list_records() == []


def test_auto_draft_still_requires_human_approval_on_a_legacy_run_before_any_plan(fixture):
    fixture.orchestrator.execution_mode = "auto"
    ref = _prepare(fixture, _test_step(["a", "b"])).output["proposal_ref"]
    result = _execute_tool(fixture, "run_operation", {"proposal_ref": ref})
    assert result.ok and result.output["plan_required"], result
    assert fixture.orchestrator.proposal_store.latest_status(ref["proposal_id"]) == "plan_prepared"
    assert fixture.orchestrator.operation_store.list_records() == []


def test_a_bound_step_can_be_run_by_its_plan_name_under_existing_permissions(fixture):
    fixture.orchestrator.execution_policy = "proposal_only"
    assert _plan(fixture).ok
    ref = _prepare(fixture, _test_step(["a", "b"])).output["proposal_ref"]
    result = _execute_tool(fixture, "run_operation", {"plan_step_id": "compare"})
    assert result.ok and result.output["requires_confirmation"], result
    assert result.output["proposal"]["proposal_id"] == ref["proposal_id"]
    assert fixture.orchestrator.operation_store.list_records() == []


def test_running_an_unprepared_or_unknown_step_by_name_says_what_to_send(fixture):
    assert _plan(fixture).ok
    unprepared = _execute_tool(fixture, "run_operation", {"plan_step_id": "compare"})
    assert not unprepared.ok and "has no prepared operation" in str(unprepared.error_details)
    assert "without plan_step_id" in str(unprepared.error_details)
    unknown = _execute_tool(fixture, "run_operation", {"plan_step_id": "missing"})
    assert "no step 'missing'. Open steps: compare" in str(unknown.error_details)


def test_a_typed_operation_named_by_an_unprepared_open_step_runs_as_sent(fixture):
    """Round 27b6209a9: six complete typed operations were refused only because they also named their open,
    unprepared plan step. The request runs as sent and binds to that step; nothing is executed without approval."""
    fixture.orchestrator.execution_policy = "proposal_only"
    assert _plan(fixture).ok
    arguments = {**_arguments(fixture, [_test_step(["a", "b"])]), "plan_step_id": "compare"}
    result = _execute_tool(fixture, "run_operation", arguments)
    assert result.ok and result.output["requires_confirmation"], result
    assert any("plan_step_id was set aside" in note for note in result.output["workbench_notes"]), result.output
    proposal = result.output["proposal"]
    bound = fixture.orchestrator.plan_store.current(SESSION).steps[0].proposal_ref
    assert bound is not None and bound.to_dict() == {k: proposal[k] for k in ("proposal_id", "revision", "fingerprint")}
    assert fixture.orchestrator.operation_store.list_records() == []


def test_a_direct_proposal_binds_the_unique_open_step_without_prepare(fixture):
    fixture.orchestrator.execution_policy = "proposal_only"
    assert _plan(fixture).ok
    result = _execute_tool(fixture, "run_operation", _arguments(fixture, [_test_step(["a", "b"])]))
    assert result.ok and result.output["requires_confirmation"], result
    proposal = result.output["proposal"]
    bound = fixture.orchestrator.plan_store.current(SESSION).steps[0].proposal_ref
    assert bound is not None and bound.to_dict() == {k: proposal[k] for k in ("proposal_id", "revision", "fingerprint")}


def test_auto_records_exact_binding_for_an_immediately_executed_direct_proposal(fixture):
    orchestrator = fixture.orchestrator
    orchestrator.execution_mode = "auto"
    orchestrator.read_only_runner = lambda proposal, actor=None: _run_read_only_proposal(
        fixture.project_root, orchestrator, proposal, actor)
    assert _plan(fixture).output["requires_confirmation"]
    with TestClient(app) as client:
        assert client.post(PLAN + "/approve", params={"project_root": str(fixture.project_root)},
                           json={"version": 1}).status_code == 200
    result = _execute_tool(fixture, "run_operation", _arguments(fixture, [_test_step(["a", "b"])]))
    assert result.ok and result.output["operation"]["status"] == "completed", result
    step = orchestrator.plan_store.current(SESSION).steps[0]
    assert step.status == "done"
    assert step.proposal_ref is not None and step.proposal_ref.proposal_id == result.output["proposal_id"]


@pytest.mark.parametrize("ambiguity", ["steps", "proposals"])
def test_ambiguous_open_steps_or_prepared_alternatives_remain_unbound(fixture, ambiguity):
    _prepare(fixture, _test_step(["a", "b"]))
    if ambiguity == "proposals":
        _prepare(fixture, _test_step(["b", "a"]))
    names = ("primary", "sensitivity") if ambiguity == "steps" else ("primary",)
    plan = _execute_tool(fixture, "update_plan", {"question": "Compare the groups", "steps": [
        {"step_id": name, "title": name, "operation_ids": ["test.proportions"]} for name in names]})
    assert plan.ok and plan.output["saved"], plan
    assert all(step.proposal_ref is None for step in fixture.orchestrator.plan_store.current(SESSION).steps)
    result = _execute_tool(fixture, "run_operation", {"plan_step_id": "primary"})
    assert not result.ok
    assert fixture.orchestrator.operation_store.list_records() == []


@pytest.mark.parametrize("selector", ["proposal_ref", "plan_step_id"])
@pytest.mark.parametrize("difference", ["order", "bool", "none"])
def test_partial_typed_selector_cannot_override_or_discard_a_change(fixture, selector, difference):
    fixture.orchestrator.execution_policy = "proposal_only"
    assert _plan(fixture).ok
    ref = _prepare(fixture, _test_step(["a", "b"])).output["proposal_ref"]
    step = _test_step(["b", "a"] if difference == "order" else ["a", "b"])
    if difference == "bool":
        step["spec"]["options"]["event_value"] = True
    request = {selector: ref if selector == "proposal_ref" else "compare",
               "operation_id": "operation.multi_step", "changes": {"steps": [step]}}
    result = _execute_tool(fixture, "run_operation", request)
    if difference == "none":
        assert result.ok and result.output["proposal"]["proposal_id"] == ref["proposal_id"], result
    else:
        assert not result.ok and "differs from the referenced proposal in changes" in str(result.error_details)
        assert fixture.orchestrator.proposal_store.latest_status(ref["proposal_id"]) == "plan_prepared"
    assert fixture.orchestrator.operation_store.list_records() == []


def test_legacy_reference_cannot_override_contradictory_workflow_parameters(fixture):
    ref = _prepare(fixture, _test_step(["a", "b"])).output["proposal_ref"]
    altered = _arguments(fixture, [_test_step(["b", "a"])])
    result = _execute_tool(fixture, "run_operation", {**altered, "proposal_ref": ref})
    assert not result.ok
    assert "differs from the referenced proposal in changes." in str(result.error_details)
    assert "send only plan_step_id or proposal_ref" in str(result.error_details)
    assert fixture.orchestrator.proposal_store.latest_status(ref["proposal_id"]) == "plan_prepared"
    assert fixture.orchestrator.operation_store.list_records() == []


def test_plan_preflight_and_execution_share_approved_request_counts():
    from workbench.agent.plans import PlanStep

    step = PlanStep("derive", "Prepare columns", ("data.columns.cast",))
    assert step.matches_bound_operations(["data.columns.cast"])
    assert not step.matches_bound_operations(["data.columns.cast", "data.columns.cast"])
    assert not step.matches_bound_operations(["data.columns.cast", "test.proportions"])
    analysis = PlanStep("compare", "Compare groups", ("test.proportions",))
    assert analysis.matches_bound_operations(["test.proportions", "test.proportions"])


def test_only_dataset_is_a_valid_head_even_without_a_fit(fixture, monkeypatch):
    from types import SimpleNamespace
    from workbench.agent.orchestration_tools import OrchestrationTools
    from workbench.graph_model import NodeKind
    from workbench.graph_store import GraphStore

    host = SimpleNamespace(data_operation_project_root=fixture.project_root, _head_seen=lambda _: fixture.run_id)
    graph = SimpleNamespace(nodes={"stage:source": SimpleNamespace(kind=NodeKind.DATASET_STAGE)})
    monkeypatch.setattr(GraphStore, "read", lambda self, run_id: graph)
    assert OrchestrationTools._head_dataset_target(host, SESSION) == {
        "run_id": fixture.run_id, "node_ref": "stage:source"}


def test_explicit_legacy_unbinding_is_respected_when_a_preparation_exists(fixture):
    _prepare(fixture, _test_step(["a", "b"]))
    plan = _execute_tool(fixture, "update_plan", {"question": "Compare groups", "steps": [
        {"step_id": "compare", "title": "Compare groups", "operation_ids": ["test.proportions"], "proposal_ref": None}]})
    assert plan.ok and plan.output["saved"]
    assert fixture.orchestrator.plan_store.current(SESSION).steps[0].proposal_ref is None


def test_legacy_request_parameters_preserve_json_value_types(fixture):
    ref = _prepare(fixture, _test_step(["a", "b"])).output["proposal_ref"]
    altered = _test_step(["a", "b"])
    altered["spec"]["options"]["event_value"] = True
    result = _execute_tool(fixture, "run_operation", {**_arguments(fixture, [altered]), "proposal_ref": ref})
    assert not result.ok
    assert fixture.orchestrator.proposal_store.latest_status(ref["proposal_id"]) == "plan_prepared"


def test_repeated_ask_selector_keeps_one_proposal_card(fixture):
    fixture.orchestrator.execution_policy = "proposal_only"
    assert _plan(fixture).ok
    ref = _prepare(fixture, _test_step(["a", "b"])).output["proposal_ref"]
    for _ in range(2):
        result = _execute_tool(fixture, "run_operation", {"plan_step_id": "compare"})
        assert result.ok and result.output["requires_confirmation"], result
    entries = fixture.repository.get_branch(SESSION)
    published = [entry for entry in entries if entry.payload.get("message_type") == "operation_proposal"]
    assert len(published) == 1 and published[0].payload["proposal"]["proposal_id"] == ref["proposal_id"]


def test_step_selector_cannot_move_to_a_different_step_during_dispatch(fixture, monkeypatch):
    orchestrator = fixture.orchestrator
    orchestrator.execution_policy = "proposal_only"
    assert _plan(fixture).ok
    ref = _prepare(fixture, _test_step(["a", "b"])).output["proposal_ref"]
    policy = orchestrator._operation_policy_denial

    def revise_during_dispatch(arguments, **options):
        from workbench.agent.plan_control import PlanControl
        control = PlanControl(fixture.project_root, fixture.repository, SESSION)
        control.revise(orchestrator.plan_store.current(SESSION).version, {"steps": [
            {"step_id": "another", "title": "Another comparison", "operation_ids": ["test.proportions"]}]})
        return policy(arguments, **options)

    monkeypatch.setattr(orchestrator, "_operation_policy_denial", revise_during_dispatch)
    result = _execute_tool(fixture, "run_operation", {"plan_step_id": "compare"})
    assert not result.ok or not result.output.get("requires_confirmation"), result
    assert orchestrator.plan_store.current(SESSION).steps[0].proposal_ref is None
    assert orchestrator.proposal_store.latest_status(ref["proposal_id"]) == "plan_prepared"


def test_an_automatic_binding_cannot_reserve_overlapping_operations_twice(fixture):
    from tests.test_agent_plan_preflight import _exploration_step

    combined = _prepare(fixture, _test_step(["a", "b"]), _exploration_step("describe"))
    plan = _execute_tool(fixture, "update_plan", {"question": "Compare and describe the groups", "steps": [
        {"step_id": "combined", "title": "Compare and describe", "operation_ids": ["test.proportions", "statistical.explore"],
         "proposal_ref": combined.output["proposal_ref"]},
        {"step_id": "subset", "title": "Compare", "operation_ids": ["test.proportions"]}]})
    assert plan.ok and plan.output["saved"]
    assert _prepare(fixture, _test_step(["b", "a"])).ok
    assert fixture.orchestrator.plan_store.current(SESSION).steps[1].proposal_ref is None


def _open(step_id, operations=("statistical.explore",), **fields):
    from types import SimpleNamespace

    return SimpleNamespace(**{"step_id": step_id, "status": "pending", "proposal_ref": None,
                              "completed_operation_ids": (), "operation_ids": tuple(operations), **fields})


@pytest.mark.parametrize("plan, carried, expected", [
    ([_open("overview"), _open("desc_stats_by_period")], "desc_stats_by_period", 1),
    ([_open("overview"), _open("desc_stats_by_period")], "cells", None),
    ([_open("overview"), _open("desc_stats_by_period", ("model.genesis",))], "desc_stats_by_period", None),
    ([_open("desc_stats_by_period", status="completed")], "desc_stats_by_period", None),
])
def test_a_prepared_step_binds_the_open_plan_step_of_its_own_step_id(plan, carried, expected):
    from types import SimpleNamespace
    from workbench.agent.plan_binding import named_open_step

    proposal = SimpleNamespace(changes={"steps": [{"step_id": carried, "operation_id": "statistical.explore"}]})
    assert named_open_step(plan, proposal, ["statistical.explore"]) == expected


@pytest.mark.parametrize("omit_target", [False, True])
def test_auto_selects_a_plan_once_before_refusing_an_unapproved_workflow(fixture, monkeypatch, omit_target):
    owner = fixture.orchestrator
    owner.execution_mode = "auto"
    owner.tool_registry("chain-a")
    read = owner._current_plan
    selected = []

    def current(key):
        selected.append(key)
        return read(key)

    monkeypatch.setattr(owner, "_current_plan", current)
    arguments = _arguments(fixture, [_test_step(["a", "b"])])
    if omit_target:
        target = arguments.pop("target")
        monkeypatch.setattr(owner, "_head_dataset_target", lambda _: target)
    result = _execute_tool(fixture, "run_operation", arguments)
    assert result.ok and result.output.get("plan_required"), result
    assert selected == [SESSION], "Select once, then recheck authority separately before dispatch"
    assert not owner.operation_store.list_records()


@pytest.mark.parametrize("has_plan", [False, True])
def test_preparation_and_binding_share_the_locked_version(fixture, monkeypatch, has_plan):
    from workbench.agent import plan_binding
    from workbench.agent.plans import PlanStore

    if has_plan:
        assert _plan(fixture).ok
    previous = fixture.orchestrator.plan_store.current(SESSION)
    calls = []
    remember = plan_binding.remember_prepared

    def record(repository, proposal, plan):
        calls.append((PlanStore._lock.locked(), plan))
        return remember(repository, proposal, plan)

    monkeypatch.setattr(plan_binding, "remember_prepared", record)
    proposal = _prepare(fixture, _test_step(["a", "b"]))
    assert proposal.ok and proposal.output["prepared"], proposal
    assert calls == [(True, previous)], "Record preparation against the locked plan used to bind it"
    if not has_plan:
        assert not fixture.orchestrator.plan_store.history(SESSION)
        assert _plan(fixture).ok
    step, = fixture.orchestrator.plan_store.current(SESSION).steps
    assert step.proposal_ref.to_dict() == proposal.output["proposal_ref"]
    assert not fixture.orchestrator.operation_store.list_records()


@pytest.mark.parametrize("prepare_first", [False, True])
def test_lost_preparation_reply_replays_only_the_same_bound_proposal(fixture, prepare_first):
    import asyncio

    owner = fixture.orchestrator
    args = {**_arguments(fixture, [_test_step(["a", "b"])]), "prepare_only": True}
    call = {"tool_id": "run_operation", "tool_call_id": "repeat", "arguments": args}
    metadata = {"tool_call_id": "repeat", "invocation_id": "repeat", "provider_step": 1}

    def submit():
        return asyncio.run(owner.tool_registry("chain-a").execute(call, session_id=SESSION, metadata=metadata))

    if not prepare_first:
        assert _plan(fixture).ok
    marker = fixture.repository.append(SESSION, "message", {"role": "user", "content": "Prepare the comparison"})
    first = submit()
    assert first.ok and first.output["prepared"], first
    if prepare_first:
        assert _plan(fixture).ok
    history = owner.plan_store.history(SESSION)
    again = submit()
    assert again.ok and again.output["proposal_ref"] == first.output["proposal_ref"], again
    assert owner.plan_store.history(SESSION) == history
    assert not owner.operation_store.list_records()
    receipts = [e for e in fixture.repository.get_branch(SESSION)
                if e.entry_type in {"plan_step_prepared", "plan_extension_prepared"}]
    assert len(receipts) == 1
    from workbench.agent.session import EntryRef

    fixture.repository.rewind(SESSION, EntryRef(SESSION, marker.entry_id))
    denied = submit()
    assert not denied.ok and denied.error == "SessionAppendConflict"
    for selector in ({"proposal_ref": first.output["proposal_ref"]}, {"plan_step_id": "compare"}):
        assert not _execute_tool(fixture, "run_operation", selector).ok
    assert owner.proposal_store.latest_status(first.output["proposal_ref"]["proposal_id"]) == "plan_prepared"
    assert owner.plan_store.history(SESSION) == history


@pytest.mark.parametrize("phase", ["selection", "confirmation"])
def test_auto_plan_edit_blocks_stale_workflow_even_with_a_session_grant(fixture, monkeypatch, phase):
    from workbench.agent.permissions import Grants, PermissionClass, Rule
    from workbench.agent.plan_control import PlanControl

    owner = fixture.orchestrator
    owner.execution_mode, owner.execution_policy = "auto", "auto_read_only"
    owner.session_grants = Grants(frozenset({Rule(PermissionClass.ANALYZE)}))
    control = PlanControl(fixture.project_root, fixture.repository, SESSION)
    assert _plan(fixture).ok
    control.approve(1)
    changes = []

    def revise():
        control.revise(1, {"question": "Check the revised group contrast"})
        changes.append(owner.plan_store.current(SESSION).status)

    if phase == "selection":
        from workbench.agent.operation_submissions import OperationSubmission
        match = OperationSubmission._prepared_match

        def select(submission, arguments):
            result = match(submission, arguments)
            revise()
            return result

        monkeypatch.setattr(OperationSubmission, "_prepared_match", select)

    async def run(proposal, actor=None):
        if phase == "confirmation":
            revise()
        return await _run_read_only_proposal(fixture.project_root, owner, proposal, actor)

    owner.read_only_runner = run
    result = _execute_tool(fixture, "run_operation", _arguments(fixture, [_test_step(["a", "b"])]))
    assert changes == ["needs_approval"], result
    assert not owner.operation_store.list_records(), result
    if phase == "selection":
        assert result.ok and result.output.get("plan_required"), result
        assert not owner.proposal_store.latest_revisions_for_session(SESSION)
    else:
        assert result.ok and not result.output.get("executed"), result
        assert "changed" in result.output["error"]


def test_unbound_preparation_cannot_change_stage_after_rewind(fixture):
    from workbench.agent.plan_binding import bind_current
    from workbench.agent.session import EntryRef, SessionAppendConflict

    owner, repository = fixture.orchestrator, fixture.repository
    marker = repository.append(SESSION, "message", {"role": "user", "content": "Compare"})
    first = _prepare(fixture, _test_step(["a", "b"]))
    proposal = owner.proposal_store.latest_revision(first.output["proposal_ref"]["proposal_id"])
    repository.rewind(SESSION, EntryRef(SESSION, marker.entry_id))
    assert _plan(fixture).ok
    with pytest.raises(SessionAppendConflict):
        bind_current(owner.plan_store, proposal, remember_in=repository)
    assert owner.plan_store.current(SESSION).steps[0].proposal_ref is None
    assert owner.proposal_store.latest_status(proposal.proposal_id) == "plan_prepared"


def _approved_preparation(fixture):
    owner = fixture.orchestrator
    owner.execution_mode = "auto"
    owner.read_only_runner = lambda proposal, actor=None: _run_read_only_proposal(
        fixture.project_root, owner, proposal, actor)
    marker = fixture.repository.append(SESSION, "message", {"role": "user", "content": "Compare"})
    prepared = _prepare(fixture, _test_step(["a", "b"]))
    ref = prepared.output["proposal_ref"]
    assert _plan(fixture, ref).ok
    with TestClient(app) as client:
        response = client.post(PLAN + "/approve", params={"project_root": str(fixture.project_root)}, json={"version": 1})
        assert response.status_code == 200, response.text
    return marker, ref


@pytest.mark.parametrize("rewind", [False, True])
def test_issued_plan_operation_recovers_only_on_the_prepared_branch(fixture, monkeypatch, rewind):
    from workbench.agent.session import EntryRef
    from workbench.operation_approvals import OperationApprovalStore

    owner = fixture.orchestrator
    marker, ref = _approved_preparation(fixture)
    issue = OperationApprovalStore.issue

    def interrupt(store, confirmation):
        issue(store, confirmation)
        raise OSError("interrupted after issue")

    with monkeypatch.context() as patch:
        patch.setattr(OperationApprovalStore, "issue", interrupt)
        result = _execute_tool(fixture, "run_operation", {"proposal_ref": ref})
    assert "interrupted after issue" in result.output["error"], result
    [record] = owner.operation_store.list_records()
    assert record.status == "pending" and "approval_id" not in record.execution
    owner.plan_scope = None
    args = dict(ref, actor_type=record.actor_type, current_context_fingerprint=record.preconditions["context_fingerprint"],
                current_active_head_run_id=fixture.run_id)
    if rewind:
        fixture.repository.rewind(SESSION, EntryRef(SESSION, marker.entry_id))
        with pytest.raises((PermissionError, ValueError)):
            owner.confirm_proposal(**args)
        assert owner.operation_store.get(record.record_id) == record
    else:
        recovered = owner.confirm_proposal(**args)
        assert recovered.record_id == record.record_id and recovered.execution["approval_id"]


@pytest.mark.parametrize("stage", ["operation_proposal", "operation_confirmation"])
@pytest.mark.parametrize("logged", [False, True])
def test_retry_only_the_interrupted_receipt(fixture, monkeypatch, stage, logged):
    _, ref = _approved_preparation(fixture)
    owner, repo = fixture.orchestrator, fixture.repository
    append = repo._atomic_append
    writes = []

    def interrupt(path, value):
        if (value.get("idempotency") or {}).get("stage") == stage:
            writes.append(value["entry_id"])
            if logged:
                append(path, value)
            raise OSError("interrupted receipt")
        append(path, value)

    with monkeypatch.context() as patch:
        patch.setattr(repo, "_atomic_append", interrupt)
        _execute_tool(fixture, "run_operation", {"proposal_ref": ref})
    assert len(writes) == 1
    if stage == "operation_proposal":
        assert not owner.operation_store.list_records()
        result = _execute_tool(fixture, "run_operation", {"proposal_ref": ref})
        assert result.ok and result.output["operation"]["status"] == "completed", result
    else:
        [record] = owner.operation_store.list_records()
        same = owner.confirm_proposal(**ref, actor_type=record.actor_type,
            current_context_fingerprint=record.preconditions["context_fingerprint"], current_active_head_run_id=fixture.run_id)
        assert same == record
    assert [entry.entry_id for entry in repo.get_branch(SESSION) if entry.payload.get("message_type") == stage] == writes

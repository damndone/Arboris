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


def test_legacy_reference_cannot_override_contradictory_workflow_parameters(fixture):
    ref = _prepare(fixture, _test_step(["a", "b"])).output["proposal_ref"]
    altered = _arguments(fixture, [_test_step(["b", "a"])])
    result = _execute_tool(fixture, "run_operation", {**altered, "proposal_ref": ref})
    assert not result.ok
    assert "differs from the referenced proposal in changes." in str(result.error_details)
    assert "send only plan_step_id or proposal_ref" in str(result.error_details)
    assert fixture.orchestrator.proposal_store.latest_status(ref["proposal_id"]) == "plan_prepared"
    assert fixture.orchestrator.operation_store.list_records() == []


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

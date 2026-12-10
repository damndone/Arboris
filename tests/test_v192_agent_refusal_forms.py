"""Panels qr55-ask-7e702656-20261209 and qr55-ask-d011a69d-20261210: refusals with one reading that offered no patch.

Nine run_operation calls sent changes = {"steps": [...], "playbook": null}: changes takes steps or playbook, and the
null was read as a playbook of the wrong type. Six calls ran a prepared step as {"operation_id", "operation_version",
"plan_step_id"} after the prepare result said to run it by its plan_step_id; the refusal read them as the full
proposal form, listed six missing fields and told the model to remove plan_step_id.
"""
import asyncio
import json
import copy

from jsonschema import Draft202012Validator

from tests.test_agent_tool_contract_recovery import _request
from tests.test_v192_agent_argument_repair import _execute, _offered, _patched, _registry
from tests.test_agent_plan_preflight import fixture  # noqa: F401
from workbench.agent.argument_repair import argument_repair


def _with_null_playbook():
    arguments = _request()
    arguments["changes"] = {**arguments["changes"], "playbook": None}
    return arguments


def test_a_null_for_a_field_that_takes_no_null_is_offered_for_removal():
    registry, schemas, calls = _registry()
    arguments = _with_null_playbook()
    result = _execute(registry, "run_operation", arguments)
    assert not result.ok and calls == []
    detail = _offered(result)
    assert detail["example_arguments_patch"] == [{"op": "remove", "path": "/changes/playbook"}]
    assert Draft202012Validator(schemas["run_operation"]).is_valid(_patched(arguments, detail["example_arguments_patch"]))


def test_the_null_refusal_says_to_leave_the_field_out():
    registry, _, _ = _registry()
    result = _execute(registry, "run_operation", _with_null_playbook())
    messages = " ".join(detail["message"] for detail in result.error_details)
    assert "leave changes.playbook out" in messages.lower()


def test_a_null_for_a_required_field_gets_no_patch():
    schema = {"type": "object", "required": ["spec"], "additionalProperties": False,
              "properties": {"spec": {"type": "object"}}}
    assert argument_repair(schema, {"spec": None}) is None


def test_a_null_where_null_is_allowed_is_left_alone():
    schema = {"type": "object", "additionalProperties": False,
              "properties": {"note": {"type": ["string", "null"]}, "count": {"type": "integer"}}}
    assert argument_repair(schema, {"note": None, "count": "3"}) is None


def test_a_prepared_step_run_with_extra_identity_fields_is_offered_the_plan_step_form():
    registry, schemas, calls = _registry()
    arguments = {"operation_id": "operation.multi_step", "operation_version": "v1", "plan_step_id": "estimate_att"}
    result = _execute(registry, "run_operation", arguments)
    assert not result.ok and calls == []
    detail = _offered(result)
    assert detail["example_arguments_patch"] == [{"op": "remove", "path": "/operation_id"},
                                                 {"op": "remove", "path": "/operation_version"}]
    assert _patched(arguments, detail["example_arguments_patch"]) == {"plan_step_id": "estimate_att"}
    assert Draft202012Validator(schemas["run_operation"]).is_valid({"plan_step_id": "estimate_att"})


def test_the_plan_step_refusal_names_both_ways_forward():
    registry, _, _ = _registry()
    result = _execute(registry, "run_operation",
                      {"operation_id": "operation.multi_step", "operation_version": "v1", "plan_step_id": "estimate_att"})
    messages = " ".join(detail["message"] for detail in result.error_details)
    assert "send only plan_step_id" in messages


def test_a_full_proposal_that_also_names_a_plan_step_gets_no_form_patch():
    registry, _, _ = _registry()
    arguments = {**_request(), "plan_step_id": "estimate_att"}
    result = _execute(registry, "run_operation", arguments)
    detail = _offered(result)
    assert detail is None or {"op": "remove", "path": "/changes"} not in detail["example_arguments_patch"]


def test_the_patch_never_mutates_the_call():
    _, schemas, _ = _registry()
    arguments = _with_null_playbook()
    before = copy.deepcopy(arguments)
    argument_repair(schemas["run_operation"], arguments)
    assert arguments == before


def test_preparing_a_step_of_the_open_plan_names_the_exact_call_that_runs_it(fixture):
    import json

    from tests.test_agent_plan_preflight import SESSION, _execute_tool, _prepare, _test_step

    saved = _execute_tool(fixture, "update_plan", {"question": "Compare the groups", "steps": [
        {"step_id": "compare", "title": "compare", "operation_ids": ["test.proportions"]}]})
    assert saved.ok and saved.output["saved"]
    prepared = _prepare(fixture, _test_step(["a", "b"]))
    assert prepared.ok and prepared.output["plan_step_id"] == "compare"
    call = json.dumps({"plan_step_id": "compare"})
    assert call in prepared.output["guidance"] and "no other field" in prepared.output["guidance"]
    assert fixture.orchestrator.plan_store.current(SESSION).steps[0].step_id == "compare"


def test_preparing_with_no_matching_plan_step_says_how_to_run_it(fixture):
    """qrdata.222 (panel qr55-ask-6380e031-20261210) prepared with no plan step, then sent its proposal_id as plan_step_id."""
    from tests.test_agent_plan_preflight import _prepare, _test_step

    prepared = _prepare(fixture, _test_step(["a", "b"]))
    assert prepared.ok and "plan_step_id" not in prepared.output
    guidance = prepared.output["guidance"]
    assert "without prepare_only" in guidance and "proposal_id is not a plan_step_id" in guidance


def test_a_proposal_id_sent_as_plan_step_id_is_named_as_one(fixture):
    from tests.test_agent_plan_preflight import _execute_tool, _prepare, _test_step

    prepared = _prepare(fixture, _test_step(["a", "b"]))
    proposal_id = prepared.output["proposal_ref"]["proposal_id"]
    refused = _execute_tool(fixture, "run_operation", {"plan_step_id": proposal_id})
    text = json.dumps(refused.output if refused.ok else refused.error_details)
    assert "is a proposal_id, not a plan step" in text and "without prepare_only" in text

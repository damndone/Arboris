"""A refused call carries the one patch that makes it valid, when the fault has a single reading.

exp-lane-80b22207 (2026-12-08): schema-shape refusals were the largest class (34 of 125 refused calls in the
lane tapes), each a full request. Three recorded ones are replayed here; ambiguous faults get no patch.
"""
import asyncio
import copy

import pytest
from jsonschema import Draft202012Validator

from workbench.agent.argument_repair import _apply, argument_repair
from workbench.agent.tools import ARGUMENT_REPAIR_SCOPE
from tests.test_agent_tool_contract_recovery import _request


def _registry():
    from workbench.agent.operations import OperationRegistry
    from workbench.agent.toolsets import build_chain_tool_registry

    calls = []

    def handler(args, context):
        calls.append(args)
        return {"received": True}
    registry = build_chain_tool_registry(context_tools=(), proposal_tool_schema=OperationRegistry().proposal_tool_schema,
        update_plan=handler, run_operation=handler, plan_analysis=handler, inspect_analysis_completion=handler)
    schemas = {t["tool_id"]: t["input_schema"] for t in registry.descriptors()}
    return registry, schemas, calls


def _execute(registry, tool_id, arguments):
    return asyncio.run(registry.execute({"tool_call_id": "replay", "tool_id": tool_id, "arguments": arguments},
                                        session_id="session"))


def _patched(arguments, patch):
    fixed = copy.deepcopy(arguments)
    for edit in patch:
        _apply(fixed, edit)
    return fixed


def _offered(result):
    return next((d for d in result.error_details if d.get("example_scope") == ARGUMENT_REPAIR_SCOPE), None)


def test_a_field_the_tool_takes_nowhere_is_offered_for_removal():
    registry, schemas, calls = _registry()
    arguments = {**_request(), "dry_run": True}
    result = _execute(registry, "run_operation", arguments)
    assert not result.ok and calls == []
    detail = _offered(result)
    assert detail["example_arguments_patch"] == [{"op": "remove", "path": "/dry_run"}]
    assert Draft202012Validator(schemas["run_operation"]).is_valid(_patched(arguments, detail["example_arguments_patch"]))


def test_a_field_another_form_takes_gets_no_patch():
    """collinear.open.2: prepare_only on a model.rerun; dropping it would run instead of prepare."""
    registry, _, _ = _registry()
    arguments = {"operation_id": "model.rerun", "operation_version": "v1", "prepare_only": True,
                 "target": {"run_id": "r", "node_ref": "model:ols_1"}, "changes": {"model_options": {"covariance": "robust"}},
                 "preconditions": {"context_version": "node-operation-context/v1", "context_fingerprint": "f",
                                   "active_head_run_id": "r", "owner_resolution": "single_candidate"},
                 "evidence_refs": ["x"], "expected_effect": ["robust"], "risks": ["none"]}
    result = _execute(registry, "run_operation", arguments)
    assert not result.ok and _offered(result) is None


def test_valid_report_lists_reach_update_plan_unchanged():
    registry, schemas, calls = _registry()
    report = {"run_id": "20261208_230609_295331_8628f0ac", "artifact_id": "report_html"}
    arguments = {"completion_evidence": {"report": [report]}}
    assert Draft202012Validator(schemas["update_plan"]).is_valid(arguments)
    result = _execute(registry, "update_plan", arguments)
    assert result.ok and calls == [arguments]


def test_a_single_object_sent_in_a_list_is_offered_unwrapped():
    spec = {"mode": "robust"}
    arguments = {"items": [], "spec": [spec]}
    patch = argument_repair(SCHEMA, arguments)
    assert patch == [{"op": "replace", "path": "/spec", "value": spec}]
    assert Draft202012Validator(SCHEMA).is_valid(_patched(arguments, patch))


def test_a_field_misplaced_from_another_level_gets_no_patch():
    registry, _, _ = _registry()
    arguments = {**_request(), "changes": {"branch_id": "price_promo", "operation_id": "model.white_test"}}
    result = _execute(registry, "run_operation", arguments)
    assert not result.ok and _offered(result) is None


SCHEMA = {"type": "object", "additionalProperties": False, "required": ["items", "spec"], "properties": {
    "items": {"type": "array", "items": {"type": "object", "properties": {"id": {"type": "string"}}}},
    "spec": {"type": "object", "additionalProperties": False, "properties": {
        "mode": {"enum": ["robust", "clustered"]}, "options": {"type": "object"}}}}}


def test_json_text_and_a_bare_member_are_repaired_together():
    arguments = {"items": {"id": "a"}, "spec": '{"mode": "robust"}'}
    patch = argument_repair(SCHEMA, arguments)
    assert patch == [{"op": "replace", "path": "/items", "value": [{"id": "a"}]},
                     {"op": "replace", "path": "/spec", "value": {"mode": "robust"}}]
    assert Draft202012Validator(SCHEMA).is_valid(_patched(arguments, patch))


@pytest.mark.parametrize("arguments", [
    {"items": [], "spec": {"mode": "HC1"}},
    {"items": [], "spec": '{"mode": "robust"'},
    {"items": [], "spec": '{"mode": "robust", "mode": "clustered"}'},
    {"items": [], "spec": '{"options": {"x": NaN}}'},
    {"items": [], "spec": " " * 4001 + '{"mode": "robust"}'},
    {"items": [], "spec": {"verbose": True}},
    {"items": [], "spec": {"mode": "robust", "items": []}},
    {"items": [{"id": "a"}, {"id": "b"}], "spec": [{"mode": "robust"}, {"mode": "clustered"}]},
    {"spec": {}},
    "not an object",
])
def test_faults_with_more_than_one_reading_get_no_patch(arguments):
    assert argument_repair(SCHEMA, arguments) is None


def test_valid_arguments_get_no_patch():
    assert argument_repair(SCHEMA, {"items": [], "spec": {}}) is None


def test_the_patch_never_mutates_the_call():
    arguments = {"items": {"id": "a"}, "spec": {"mode": "robust", "debug": 1}}
    before = copy.deepcopy(arguments)
    assert argument_repair(SCHEMA, arguments) == [{"op": "replace", "path": "/items", "value": [{"id": "a"}]},
                                                  {"op": "remove", "path": "/spec/debug"}]
    assert arguments == before

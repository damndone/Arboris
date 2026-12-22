"""Refusals of the Agent's own input say what to write instead (v1.9.1 smoke findings)."""

from __future__ import annotations

import copy
import json

from jsonschema import Draft202012Validator
import pytest

from tests.workflow_fixtures import dependent_step, model_branch, workflow_step
from tests.operation_request_fixtures import node_target, node_conditions, call_tool, tool_definition
from workbench.agent.contract_help import help_for
from workbench.agent.toolsets import _UPDATE_PLAN_SCHEMA
from workbench.agent.tools import (
    MAX_VALIDATION_DETAIL_CHARS,
    ToolRegistry,
    validation_details,
)
from workbench.contracts.common.errors import OperationValidationError
from workbench.agent.operations import OperationRegistry
from workbench.agent.workflow_contract_parts.validation import validate_model_genesis_spec
from workbench.agent.workflow_contracts import validate_workflow_steps
from workbench.contracts.model.family import MODEL_FAMILY_CONTRACTS


def _call(registry, call_id, tool_id, arguments, *, session_id="s"):
    return call_tool(registry, call_id, tool_id, arguments, session_id=session_id)


def test_an_unexpected_field_names_the_allowed_ones_and_the_likely_one():
    details = validation_details(_UPDATE_PLAN_SCHEMA, {
        "question": "q", "criteria": ["c"],
        "steps": [{"step_id": "s1", "title": "t", "operation_ids": [], "dependencies": ["s0"]}]})
    (detail,) = details
    assert detail["constraint"] == "additionalProperties"
    assert "depends_on" in detail["allowed_fields"]
    assert detail["did_you_mean"] == {"dependencies": "depends_on"}


def test_a_family_option_refusal_lists_the_accepted_options():
    text = help_for("model.genesis survival_cox model_options does not accept field(s): event_col")
    assert "accepts: event_column" in text and "required: event_column" in text
    assert "event_col -> event_column" in text
    assert help_for("model.genesis survival_cox model_options requires: event_column").startswith(
        " survival_cox model_options accepts:")
    assert help_for("an unrelated refusal") == ""
    assert help_for("model.genesis no_such_family model_options does not accept field(s): x") == ""


def test_the_help_reaches_the_model_through_a_tool_call():
    def refuse(arguments, context):
        raise OperationValidationError("model.genesis survival_cox model_options does not accept field(s): event_col")

    registry = ToolRegistry()
    registry.register(tool_definition("propose", "none", {"type": "object"}, refuse, scope_requirements=()))
    result = _call(registry, "c1", "propose", {})
    assert result.ok is False
    assert "Did you mean event_col -> event_column?" in result.error_details[0]["message"]


def test_wrong_version_reports_the_requested_operations_constraints_together():
    schema = OperationRegistry().proposal_tool_schema()
    arguments = _workflow_request()
    assert Draft202012Validator(schema).is_valid(arguments)
    arguments['operation_version'] = '1'
    arguments['target'].pop('node_ref')
    original = copy.deepcopy(arguments)
    details = validation_details(schema, arguments)
    assert any(d['path'] == 'operation_version' and d['constraint'] == 'const' for d in details), details
    assert any(d['path'] == 'target' and 'node_ref' in d['message'] for d in details), details
    assert not any('workflow_id' in d['message'] or 'step_id' in d['message'] for d in details), details
    assert not Draft202012Validator(schema).is_valid(arguments)
    assert arguments == original


def test_wrong_version_is_not_executed_or_implicitly_upgraded():
    calls = []
    registry = ToolRegistry()
    registry.register(tool_definition('run_operation', 'proposal', OperationRegistry().proposal_tool_schema(),
        lambda args, context: calls.append(args)))
    arguments = _workflow_request()
    arguments['operation_version'] = '1'
    refused = _call(registry, 'wrong', 'run_operation', arguments, session_id='session')
    assert not refused.ok and not calls
    assert any(d.get('path') == 'operation_version' for d in refused.error_details), refused
    arguments['operation_version'] = 'v1'
    accepted = _call(registry, 'fixed', 'run_operation', arguments, session_id='session')
    assert accepted.ok and calls == [arguments]


def _workflow_request():
    return {'operation_id': 'operation.multi_step', 'operation_version': 'v1',
        'target': {'run_id': 'r', 'node_ref': 'stage:cleaned'},
        'preconditions': node_conditions('node-operation-context/v1', 'source', 'r', 'single_candidate'),
        'changes': {'steps': [workflow_step(
                               'summary', 'statistical.explore', {'operation': 'tabulate', 'selected_columns': ['x']})]},
        'evidence_refs': [], 'expected_effect': ['Tabulate x.'], 'risks': []}


def test_unknown_contract_version_is_visible_with_registered_versions_but_internal_faults_are_not():
    registry = ToolRegistry()
    operations = OperationRegistry()
    def lookup(arguments, context):
        return operations.require(arguments['operation_id'], arguments['operation_version'])
    registry.register(tool_definition('inspect_operation_contract', 'none', {'type': 'object'}, lookup))
    result = _call(
        registry, 'version', 'inspect_operation_contract',
        {'operation_id': 'operation.multi_step', 'operation_version': '1'})
    assert not result.ok and result.error == 'UnknownOperationError'
    assert result.error_details and 'registered versions: v1' in result.error_details[0]['message'], result
    assert 'operation.multi_step@1' in result.error_details[0]['message']
    def internal(arguments, context):
        raise RuntimeError('private internal detail')
    registry.register(tool_definition('inspect_internal', 'none', {'type': 'object'}, internal))
    failure = _call(registry, 'internal', 'inspect_internal', {})
    assert not failure.ok and failure.error_details is None
    assert 'private internal detail' not in str(failure.to_payload())


@pytest.mark.parametrize("operation_id", ["model.genesis", "iv.weak_instruments", "model.did"])
def test_workflow_step_as_root_keeps_refusal_and_points_to_its_workflow_contract(operation_id):
    from workbench.agent.operation_request_refs import wire_schema
    calls = []
    registry = ToolRegistry()
    registry.register(tool_definition("run_operation", "proposal",
        wire_schema(OperationRegistry().proposal_tool_schema()),
        lambda arguments, context: calls.append(arguments)))
    arguments = _workflow_request()
    arguments["operation_id"] = operation_id
    original = copy.deepcopy(arguments)

    refused = _call(registry, "wrong-root", "run_operation", arguments)

    assert not refused.ok and refused.error == "invalid_tool_arguments"
    assert not calls and arguments == original
    (detail,) = refused.error_details
    assert detail["path"] == "operation_id"
    assert "workflow step" in detail["message"]
    assert "model.rerun" not in json.dumps(detail)
    assert detail["retry_hint"] == {
        "tool_id": "inspect_operation_contract",
        "arguments_patch": {"operation_id": "operation.multi_step", "step_operation_ids": [operation_id]},
    }
    assert len(json.dumps(detail)) <= MAX_VALIDATION_DETAIL_CHARS


def test_a_workflow_step_named_as_the_operation_is_read_as_that_step(tmp_path):
    from tests.operation_request_fixtures import write_project_run as _write_project_run
    from workbench.agent.context_tools import NodeOperationContextProvider
    project = tmp_path / "project"
    _write_project_run(project)
    provider = NodeOperationContextProvider(project)
    registry = ToolRegistry()
    for definition in provider.tool_definitions(chain_id="chain-a", session_id="s", operation_registry=OperationRegistry()):
        registry.register(definition)
    arguments = {"run_id": "run-a", "node_id": "model:ols_1", "active_head_run_id": "run-a",
                 "operation_id": "model.genesis"}
    original = copy.deepcopy(arguments)

    # What the refusal's retry hint used to ask for is simply done, with a note.
    read = _call(registry, "wrong-inspect", "inspect_operation_contract", arguments)

    assert read.ok and "workflow step" in read.output["workbench_notes"][0]
    assert list(read.output["contract"]["step_vocabulary"]["step_operations"]) == ["model.genesis"]
    assert arguments == original


@pytest.mark.parametrize("invalid", ["missing-context", "categorical", "model-options"])
def test_panel_family_refusal_describes_the_live_contract_without_switching_family(invalid):
    spec = {"model_family": "panel_ols", "entity_col": "unit",
            "branches": [model_branch("main", "y", ["x"])]}
    if invalid == "missing-context":
        spec.pop("entity_col")
    elif invalid == "categorical":
        spec["branches"][0]["categorical"] = ["group"]
    else:
        spec["model_options"] = {"time_fe": True, "time_effects": True}
    original = copy.deepcopy(spec)
    registry = ToolRegistry()
    registry.register(tool_definition("validate_genesis", "none", {"type": "object"},
        lambda arguments, context: validate_model_genesis_spec(arguments)))

    refused = _call(registry, "family", "validate_genesis", spec)

    assert not refused.ok and refused.error == "OperationValidationError" and spec == original
    message = refused.error_details[0]["message"]
    assert "step.spec context fields: entity_col, time_col" in message
    assert "required (any): entity_col, time_col" in message
    assert "branches[].categorical is not allowed" in message
    contract = MODEL_FAMILY_CONTRACTS["panel_ols"]
    assert "model_options accepts: " + (", ".join(contract.model_options_fields) or "no fields") in message
    assert "step_operation_ids=[\"model.genesis\"]" in message
    assert "model.rerun" not in message and "model_family ols" not in message
    assert len(message) <= MAX_VALIDATION_DETAIL_CHARS


def test_family_guidance_tracks_the_single_contract_declaration(monkeypatch):
    from dataclasses import replace
    contract = MODEL_FAMILY_CONTRACTS["panel_ols"]
    monkeypatch.setitem(MODEL_FAMILY_CONTRACTS, "panel_ols", replace(contract,
        allows_categorical_terms=True, model_options_fields=("fixture_declared_option",),
        model_options_column_fields=()))

    message = help_for("model.genesis panel_ols model_options does not accept field(s): time_effects")

    assert "branches[].categorical is allowed" in message
    assert "model_options accepts: fixture_declared_option" in message
    assert "Did you mean" not in message


def test_ols_cluster_guidance_retains_the_bound_analysis_loop_route():
    message = help_for("model.genesis ols does not accept panel entity_col or time_col")

    assert "model.rerun" in message and "clustered" in message
    assert "Analysis Loop" in message and "server-bound" in message
    assert "preconditions.analysis_loop" in message
    assert "do not invent" in message.lower()
    assert "changes.covariance" in message and "changes.entity_col" in message
    assert "target.result_id" in message
    assert "server creates" in message
    assert "changes.entity_col" in help_for("model.genesis ols cannot bind clustered covariance in branch main.")
    assert "model_options.cluster" in message and "new clustered ols fit" in message


@pytest.mark.parametrize(("family", "fields", "cluster"), [
    ("ols", {"entity_col": "classroom"}, '"cluster": "classroom"'),
    ("ols", {"time_col": "year"}, None),
    ("ols", {"entity_col": "store", "model_options": {"cluster": "store"}}, None),
    ("logit", {"entity_col": "store"}, None),
])
def test_panel_fields_on_a_cross_section_family_name_the_families_that_take_them(family, fields, cluster):
    """Live dev18-ask on 375ebe71f: cluster_rct and did_2x2 sent the cluster column as entity_col to ols."""
    from workbench.contracts.common.errors import OperationValidationError
    spec = {"model_family": family, "covariance": "clustered", **fields,
            "branches": [model_branch("main", "y", ["x"])]}
    with pytest.raises(OperationValidationError) as refused:
        validate_model_genesis_spec(spec)

    message = str(refused.value)
    takers = sorted(name for name, contract in MODEL_FAMILY_CONTRACTS.items()
                    if set(fields) & set(contract.context_spec_fields))
    assert "panel_ols" in takers and ", ".join(takers) in message
    assert (cluster in message) if cluster else "leave entity_col out" not in message


def test_long_family_refusal_keeps_usable_help_within_the_existing_bound():
    registry = ToolRegistry()
    def refuse(arguments, context):
        raise OperationValidationError("model.genesis panel_ols model_options does not accept field(s): " + "x" * 6000)
    registry.register(tool_definition("validate_genesis", "none", {"type": "object"}, refuse))

    refused = _call(registry, "long-family", "validate_genesis", {})

    message = refused.error_details[0]["message"]
    assert len(message) <= MAX_VALIDATION_DETAIL_CHARS
    assert "step.spec context fields: entity_col, time_col" in message
    assert "step_operation_ids=[\"model.genesis\"]" in message


def _workflow_dependency_refusal(arguments):
    registry = ToolRegistry()
    registry.register(tool_definition("run_operation", "proposal", OperationRegistry().proposal_tool_schema(),
        lambda submitted, context: validate_workflow_steps(submitted["changes"]["steps"])))
    return _call(registry, "dependency", "run_operation", arguments)


def test_unknown_workflow_dependency_retains_refusal_and_names_its_local_scope():
    arguments = _workflow_request()
    arguments["changes"]["steps"][0]["depends_on"] = ["earlier_fit"]
    original = copy.deepcopy(arguments)

    refused = _workflow_dependency_refusal(arguments)

    assert not refused.ok and refused.error == "OperationValidationError"
    message = refused.error_details[0]["message"]
    assert "depends on unknown step(s): earlier_fit" in message
    assert "depends_on names only step IDs in this changes.steps" in message
    assert "current step_ids: summary" in message
    assert "inspect_completed_operations" in message and "registered artifact refs" in message
    assert "do not add or rerun old steps" in message
    assert arguments == original


def test_unknown_workflow_dependency_feedback_bounds_the_visible_ids_without_mutating_input():
    arguments = _workflow_request()
    template = arguments["changes"]["steps"][0]
    step_ids = [f"s{number:02d}" + "_" * 61 for number in range(10)]
    arguments["changes"]["steps"] = [{**copy.deepcopy(template), "step_id": step_id} for step_id in step_ids]
    arguments["changes"]["steps"][-1]["depends_on"] = [f"earlier_{number}_" + "x" * 2000 for number in range(10)]
    original = copy.deepcopy(arguments)

    refused = _workflow_dependency_refusal(arguments)

    assert not refused.ok and refused.error == "OperationValidationError"
    (detail,) = refused.error_details
    assert len(json.dumps(detail)) <= MAX_VALIDATION_DETAIL_CHARS
    current_ids = detail["message"].split("current step_ids: ", 1)[1].split(". For ", 1)[0]
    assert all(step_id in current_ids for step_id in step_ids[:6])
    assert all(step_id not in current_ids for step_id in step_ids[6:])
    assert "4 more" in current_ids and "7 more" in detail["message"]
    assert "registered artifact refs" in detail["message"]
    assert arguments == original


def test_saved_plan_steps_are_refused_until_the_caller_explicitly_submits_writable_fields(tmp_path):
    from workbench.agent import plans
    known = {"statistical.explore"}
    first = plans.PlanStep("first", "Describe x", ("statistical.explore",))
    initial = plans.merge(None, question="q", criteria=["c"], steps=(first,),
                          budget=None, allowed_classes=None)
    approved = plans.approve(initial)
    added = plans.PlanStep("later", "Explore y", ("statistical.explore",))
    revised = plans.merge(approved, question="q", criteria=["c"], steps=(first, added),
                          budget=None, allowed_classes=None)
    store = plans.PlanStore(tmp_path)
    store.save("s", revised)
    returned = store.current("s").to_dict()
    assert returned["steps"][1]["added_after_results"] is True
    calls = []

    def save(arguments, context):
        calls.append(copy.deepcopy(arguments))
        previous = store.current("s")
        updated = plans.merge(previous, question=previous.question, criteria=list(previous.criteria),
                              steps=plans.parse_steps(arguments["steps"], known),
                              budget=None, allowed_classes=None)
        store.save("s", updated)
        return {"saved": True, "plan": updated.to_dict()}

    registry = ToolRegistry()
    registry.register(tool_definition("update_plan", "proposal", _UPDATE_PLAN_SCHEMA, save))
    arguments = {"steps": returned["steps"]}
    original = copy.deepcopy(arguments)
    before = store._path("s").read_bytes()
    refused = _call(registry, "copied-plan", "update_plan", arguments)

    assert not refused.ok and refused.error == "invalid_tool_arguments"
    assert not calls and arguments == original and store._path("s").read_bytes() == before
    allowed = sorted(_UPDATE_PLAN_SCHEMA["properties"]["steps"]["items"]["properties"])
    for detail in refused.error_details:
        assert detail["constraint"] == "additionalProperties"
        assert detail["allowed_fields"] == allowed
        assert detail["retry_hint"]["allowed_step_fields"] == allowed
        assert detail["retry_hint"]["tool_id"] == "update_plan"
        assert "not saved" in detail["retry_hint"]["message"]
        assert "statistical labels" in detail["retry_hint"]["message"]
        assert "execution receipts" in detail["retry_hint"]["message"]
        assert len(json.dumps(detail)) <= MAX_VALIDATION_DETAIL_CHARS

    writable = {"steps": [{key: value for key, value in step.items() if key in allowed}
                           for step in returned["steps"]]}
    accepted = _call(registry, "explicit-plan", "update_plan", writable)
    assert accepted.ok and accepted.output["saved"] is True and calls == [writable]
    assert len(store.history("s")) == 2
    assert store.current("s").steps[1].added_after_results is True
    assert all(not step.completed_operation_ids for step in store.current("s").steps)
    assert arguments == original


def test_plan_step_retry_hint_uses_the_registered_schema():
    schema = copy.deepcopy(_UPDATE_PLAN_SCHEMA)
    schema["properties"]["steps"]["items"]["properties"]["fixture_declared_field"] = {"type": "string"}
    registry = ToolRegistry()
    calls = []
    registry.register(tool_definition("update_plan", "proposal", schema,
        lambda args, context: calls.append(args)))
    arguments = {"steps": [{"step_id": "s", "title": "t", "operation_ids": [], "permission_class": "read"}]}

    refused = _call(registry, "registered-fields", "update_plan", arguments)

    assert not refused.ok and not calls
    (detail,) = refused.error_details
    assert detail["retry_hint"]["allowed_step_fields"] == sorted(
        schema["properties"]["steps"]["items"]["properties"])
    assert "fixture_declared_field" in detail["retry_hint"]["allowed_step_fields"]


@pytest.mark.parametrize(("tool_id", "arguments"), [
    ("another_tool", {"steps": [{"step_id": "s", "title": "t", "operation_ids": [], "permission_class": "read"}]}),
    ("update_plan", {"steps": "not a list"}),
    ("update_plan", {"steps": [{"step_id": "s", "title": "t", "operation_ids": []}], "permission_class": "read"}),
])
def test_plan_step_retry_hint_does_not_apply_to_other_tools_paths_or_constraints(tool_id, arguments):
    registry = ToolRegistry()
    calls = []
    registry.register(tool_definition(tool_id, "proposal", _UPDATE_PLAN_SCHEMA,
        lambda args, context: calls.append(args)))
    original = copy.deepcopy(arguments)

    refused = _call(registry, "other-input", tool_id, arguments)

    assert not refused.ok and refused.error == "invalid_tool_arguments" and not calls
    assert all("retry_hint" not in detail for detail in refused.error_details)
    assert arguments == original


_LIVE_REFUSED_STEPS = {
    "model_term": ([dependent_step(
                     "vif_check", "diagnostics.vif", [], {"column_bindings": {"design": ["_did_D"]}, "input_mode": "typed",
                              "options": {"intercept": True}})],
                   "a model term (the intercept, an interaction, a generated regressor) is not one"),
    "model_reference": ([dependent_step("step_vif", "diagnostics.vif", [], {"model_ref": "ols_1", "run_id": "r1"})],
                        "This step reads columns, not a fitted model: bind column_bindings (design)"),
    "report_outside": ([workflow_step("report", "report.compose", {"required_steps": ["poisson_model", "nb_model"]})],
                       "not here: nb_model, poisson_model. A report covers the steps of the workflow"),
}


@pytest.mark.parametrize("case", sorted(_LIVE_REFUSED_STEPS))
def test_a_live_refused_step_says_what_the_step_reads(case):
    """Live explore7 on 99e0f8691: each refusal named the field, not what to send instead."""
    steps, expected = _LIVE_REFUSED_STEPS[case]
    with pytest.raises(OperationValidationError) as refused:
        validate_workflow_steps(copy.deepcopy(steps),
                                available_columns=["employment", "period", "post", "store", "treated"])
    assert expected in str(refused.value)


@pytest.mark.parametrize("changes, expected", [
    ({"covariance": "HC0"}, "A fit with another covariance is a new model step with spec.covariance"),
    ({"cluster_col": "school"}, "It takes: model_type, model_options, labels"),
])
def test_an_unknown_rerun_change_lists_the_changes_a_rerun_takes(changes, expected):
    from workbench.agent.operation_schemas import _validate_model_rerun

    target = node_target("r", "model:ols_1", "h", "k")
    preconditions = node_conditions("v", "fp", "r", "explicit")
    with pytest.raises(OperationValidationError) as refused:
        _validate_model_rerun(target, preconditions, changes)
    assert expected in str(refused.value)
    assert ("covariance is a new model step" in str(refused.value)) == ("covariance" in changes)


@pytest.mark.parametrize("report", [{"run_id": "r", "artifact_id": "a"}, [{"run_id": "r", "artifact_id": "a"}]])
def test_a_report_written_as_a_list_of_one_is_the_report(report):
    from workbench.agent.completion import AGENT_EVIDENCE_SCHEMA, single_report

    evidence = {"report": report}
    assert Draft202012Validator(AGENT_EVIDENCE_SCHEMA["properties"]["report"]).is_valid(report)
    assert single_report(evidence)["report"] == {"run_id": "r", "artifact_id": "a"}
    assert single_report({"report": [report, report]})["report"] == [report, report]

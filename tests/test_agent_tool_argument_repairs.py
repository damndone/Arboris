"""Arguments with one possible meaning are corrected with a note; anything else stays refused."""
import pytest

from workbench.agent import tools as tools_module
from workbench.agent.operations import OperationRegistry, normalize_operation_target
from workbench.agent.toolsets import _question_scope_has_no_playbooks


@pytest.mark.parametrize("text,expected", [
    ('{"steps": [{"a": [1, 2]', {"steps": [{"a": [1, 2]}]}),
    ('{"note": "a } in text", "b": {"c": 1}', {"note": "a } in text", "b": {"c": 1}}),
    ('{"a": [1}', {"a": [1]}),
    ('{"steps": [{"id": "s", "spec": {"items": [{"t": 1}]}]', {"steps": [{"id": "s", "spec": {"items": [{"t": 1}]}}]}),
    ('[[{"a": "x"], [{"b": ["y"}]]', [[{"a": "x"}], [{"b": ["y"]}]]),
])
def test_text_missing_only_its_closing_brackets_has_one_meaning(text, expected):
    assert tools_module._strict_json(tools_module._close_open_brackets(text)) == expected


@pytest.mark.parametrize("text", [
    '{"a": 1}}',          # one too many
    '{"a": "cut off',     # stopped inside a value
    '{"a": 1,',           # stopped before the next field
    '{"a":',
    '{"steps": [',        # cut after an opening bracket: closing it would invent an empty plan
    '{"steps": [{',
    '[{"a": {"b": 1, "c": 2]',
    '{"a": [{"b": 1]]}',
    '{"a": 1]',
    '{"steps": [{]}',
    '{"steps": [{"a": 1,]}',
])
def test_text_with_more_than_one_reading_is_not_repaired(text):
    assert tools_module._close_open_brackets(text) is None


def test_a_refusal_reaches_the_model_with_where_the_text_breaks():
    from tests.test_agent_tool_contract_recovery import _execute, _registry, _request

    registry, _, calls = _registry()
    refused = _execute(registry, {**_request(), "changes": '{"steps": [{"a": 1}}]}'})
    detail = next(item for item in refused.error_details if item.get("path") == "changes")
    assert detail["text_breaks_at"] == 19 and detail["text_before_break"].endswith("}}") and not calls


def test_a_refusal_says_where_the_text_breaks():
    problem = tools_module._json_text_problem('{"steps": [{"a": 1}}]}')
    assert problem == {"text_breaks_at": 19, "text_before_break": '{"steps": [{"a": 1}}',
                       "text_expected_close": "]", "text_found": "}"}


@pytest.mark.parametrize("scope,given,expected", [
    ("question", {"scope": "question", "source": {}}, []),
    ("analysis", {"scope": "analysis", "source": {}}, None),
])
def test_only_a_question_scope_plan_gets_its_empty_playbook_list(scope, given, expected):
    assert _question_scope_has_no_playbooks({"completion": given})["completion"].get("playbooks") == expected


def test_playbooks_the_model_chose_are_left_for_validation():
    plan = {"completion": {"scope": "question", "playbooks": ["cross-sectional-analysis"]}}
    assert _question_scope_has_no_playbooks(plan) is plan


def _normalize(**arguments):
    return normalize_operation_target(OperationRegistry(), arguments)


def test_a_step_named_as_the_operation_runs_as_a_workflow_of_that_step():
    result = _normalize(operation_id="statistical.explore", target={}, changes={"operation": "summarize", "selected_columns": ["a"]})
    assert result["operation_id"] == "operation.multi_step"
    step = result["changes"]["steps"][0]
    assert step["operation_id"] == "statistical.explore" and step["spec"]["selected_columns"] == ["a"] and step["depends_on"] == []


def test_an_operation_that_stands_alone_is_not_wrapped():
    registry = OperationRegistry()
    named = sorted(registry.natural_language_operation_ids())[0]
    assert normalize_operation_target(registry, {"operation_id": named, "target": {}, "changes": {}})["operation_id"] == named


def test_a_source_beside_the_spec_moves_inside_it_and_a_contradiction_stays():
    source = {"from_step": "a", "output": "produced_dataset"}
    moved = _normalize(operation_id="operation.multi_step", target={}, changes={"steps": [
        {"step_id": "b", "operation_id": "statistical.explore", "source": source, "spec": {"operation": "summarize"}}]})
    step = moved["changes"]["steps"][0]
    assert "source" not in step and step["spec"]["source"] == source
    both = _normalize(operation_id="operation.multi_step", target={}, changes={"steps": [
        {"step_id": "b", "operation_id": "statistical.explore", "source": source, "spec": {"source": {"from_step": "c"}}}]})
    assert "source" in both["changes"]["steps"][0]


def test_workflow_identity_and_dependencies_beside_the_steps_are_dropped():
    result = _normalize(operation_id="operation.multi_step", target={}, changes={"workflow_id": "x", "depends_on": [], "steps": []})
    assert result["changes"] == {"steps": []}


def test_a_field_of_another_call_form_is_named_with_that_form():
    schema = {"type": "object", "oneOf": [
        {"type": "object", "required": ["operation_id", "changes"], "additionalProperties": False,
         "properties": {"operation_id": {"type": "string"}, "changes": {"type": "object"}}},
        {"type": "object", "required": ["plan_step_id"], "additionalProperties": False,
         "properties": {"plan_step_id": {"type": "string"}}}]}
    details = tools_module.validation_details(schema, {"operation_id": "x", "changes": {}, "plan_step_id": "s1"})
    [detail] = [d for d in details if d.get("other_forms")]
    assert detail["other_forms"] == {"plan_step_id": ["plan_step_id"]}
    assert "plan_step_id belongs to another form of this call, sent with only plan_step_id" in detail["message"]
    plain = tools_module.validation_details(schema, {"operation_id": "x", "changes": {}, "typo": 1})
    assert not any(d.get("other_forms") for d in plain)


def test_a_value_where_an_object_belongs_is_told_the_objects_fields():
    schema = {"type": "object", "additionalProperties": False, "properties": {"detail_for": {
        "type": "array", "items": {"type": "object", "required": ["run_id", "node_id"], "additionalProperties": False,
                                   "properties": {"run_id": {"type": "string"}, "node_id": {"type": "string"}}}}}}
    [detail] = tools_module.validation_details(schema, {"detail_for": ["20261204_213940_549004_b2981204:stage:cleaned"]})
    assert detail["message"].startswith("detail_for.0: expected an object with run_id, node_id, got string.")
    assert detail["required_fields"] == ["run_id", "node_id"] and detail["expected_type"] == "object"


def _renamed(properties, arguments):
    from types import SimpleNamespace

    definition = SimpleNamespace(tool_id="reader", input_schema={"properties": dict.fromkeys(properties, {})})
    notes: list[str] = []
    token = tools_module._TOOL_NOTES.set(notes)
    try:
        return tools_module._rename_coordinate_synonyms(definition, arguments), notes
    finally:
        tools_module._TOOL_NOTES.reset(token)


@pytest.mark.parametrize("declared,given,expected", [
    (["run_id"], {"owner_run_id": "run-a"}, {"run_id": "run-a"}),
    (["owner_run_id", "op_node_id"], {"run_id": "run-a", "node_id": "model:ols_1"},
     {"owner_run_id": "run-a", "op_node_id": "model:ols_1"}),
    (["op_node_id"], {"node_ref": "stage:cleaned"}, {"op_node_id": "stage:cleaned"}),
])
def test_a_coordinate_under_another_name_of_it_is_renamed_with_a_note(declared, given, expected):
    """Audit R2: tools name one coordinate two ways, and live rounds sent the other name."""
    renamed, notes = _renamed(declared, given)
    assert renamed == expected
    assert len(notes) == len(expected)


@pytest.mark.parametrize("declared,given", [
    (["run_id"], {"run_id": "run-a", "owner_run_id": "run-b"}),
    (["run_id", "owner_run_id"], {"owner_run_id": "run-a"}),
    (["op_node_id"], {"node_id": "model:ols_1", "node_ref": "stage:cleaned"}),
    (["run_id"], {"owner_run_id": ""}),
])
def test_a_coordinate_with_more_than_one_reading_is_left_for_validation(declared, given):
    renamed, notes = _renamed(declared, given)
    assert renamed == given and notes == []


def test_no_tool_declares_two_names_of_one_coordinate():
    """The rename needs one declared name per coordinate; a tool with two would make it ambiguous."""
    from workbench.agent.context_tools_support.tool_specs import chain_tool_specs, global_tool_specs

    specs = {**chain_tool_specs(top_level_operation_ids=[]), **global_tool_specs()}
    doubled = {tool_id: names for tool_id, spec in specs.items()
               for group in tools_module.COORDINATE_SYNONYMS
               if len(names := [name for name in group
                                if name in ((spec.get("input_schema") or {}).get("properties") or {})]) > 1}
    assert doubled == {}


def _placed(operation_id, spec):
    from workbench.agent.operations import _placed_by_contract

    notes: list[str] = []
    token = tools_module._TOOL_NOTES.set(notes)
    try:
        return _placed_by_contract(operation_id, spec, "step"), notes
    finally:
        tools_module._TOOL_NOTES.reset(token)


def test_a_step_written_flat_is_read_as_its_contract_nests_it():
    """Audit R3: survival.kaplan_meier sent duration, event, group and confidence_level at the top of spec."""
    spec, notes = _placed("survival.kaplan_meier", {"duration_column": "t", "event": "d", "group": "arm",
                                                    "confidence_level": 0.9})
    assert spec == {"column_bindings": {"duration": "t", "event": "d", "group": "arm"},
                    "options": {"confidence_level": 0.9}, "input_mode": "frame"}
    assert len(notes) == 5


def test_fields_with_one_possible_value_are_filled_in():
    """Audit R3: 'test.chi_square spec is missing required field(s): options' and input_mode with one value."""
    spec, _ = _placed("test.chi_square", {"column_bindings": {"columns": ["a", "b"]}})
    assert spec == {"column_bindings": {"columns": ["a", "b"]}, "input_mode": "frame", "options": {}}


def test_a_spelling_inside_a_nested_object_is_read_as_the_declared_name():
    spec, _ = _placed("survival.kaplan_meier", {"input_mode": "frame", "options": {},
                                                "column_bindings": {"duration_col": "t", "event": "d"}})
    assert spec["column_bindings"] == {"event": "d", "duration": "t"}


def test_placement_by_spelling_never_reads_alpha_as_a_confidence_level():
    """alpha also names a penalty and a smoothing weight: only a declared level marker converts it
    (tests/test_v192_agent_step_vocabulary.py), never a spelling match."""
    nested, _ = _placed("survival.kaplan_meier", {"input_mode": "frame", "options": {"alpha": 0.05},
                                                  "column_bindings": {"duration": "t", "event": "d"}})
    flat, _ = _placed("time_series.holt_winters_fit_alpha", {"alpha": 0.3})
    ridge, _ = _placed("prediction.native_ridge", {"confidence_level": 0.95})
    assert nested["options"] == {"alpha": 0.05}
    assert flat["alpha"] == 0.3 and "confidence_level" not in flat.get("options", {})
    assert ridge["confidence_level"] == 0.95 and "alpha" not in ridge.get("options", {})


@pytest.mark.parametrize("arguments,accepted", [
    ({"operation_id": "operation.multi_step", "operation_version": "v1", "proposal_ref": "REF"}, True),
    ({"operation_id": "operation.multi_step", "plan_step_id": "s1"}, True),
    ("FULL+plan_step_id", True),
    ("FULL+both", False),
    ({"operation_id": "operation.multi_step", "operation_version": "v1"}, False),
])
def test_run_operation_accepts_each_form_its_handler_checks(arguments, accepted):
    """252 live refusals of {operation_id, operation_version, proposal_ref}: validation reported the operation's
    own branch (missing target) although the proposal_ref branch accepted the call."""
    import asyncio

    from tests.test_agent_tool_contract_recovery import _request
    from workbench.agent.toolsets import build_chain_tool_registry

    ref = {"proposal_id": "proposal_x", "revision": 1, "fingerprint": "a" * 64}
    if arguments == "FULL+plan_step_id":
        arguments = {**_request(), "plan_step_id": "s1"}
    elif arguments == "FULL+both":
        arguments = {**_request(), "plan_step_id": "s1", "proposal_ref": ref}
    elif arguments.get("proposal_ref") == "REF":
        arguments = {**arguments, "proposal_ref": ref}
    registry = build_chain_tool_registry(
        context_tools=(), proposal_tool_schema=OperationRegistry().proposal_tool_schema,
        update_plan=lambda *_: {}, run_operation=lambda *_: {"ran": True}, plan_analysis=lambda *_: {},
        inspect_analysis_completion=lambda *_: {})
    result = asyncio.run(registry.execute({"tool_id": "run_operation", "tool_call_id": "c", "arguments": arguments},
                                          session_id="s"))
    assert result.ok is accepted


def test_a_step_field_written_inside_the_spec_moves_to_the_step():
    """Replay of 22ee4cf2: step_id inside spec was refused twice as a step without step_id."""
    spec = {"input_mode": "typed", "column_bindings": {"outcomes": ["y"]}, "step_id": "synth"}
    result = _normalize(operation_id="operation.multi_step", target={},
                        changes={"steps": [{"operation_id": "synthetic_control.fit", "spec": spec}]})
    step = result["changes"]["steps"][0]
    assert step["step_id"] == "synth" and "step_id" not in step["spec"]


def test_a_step_field_the_step_already_has_stays_for_validation():
    spec = {"operation": "summarize", "selected_columns": ["a"], "step_id": "other"}
    result = _normalize(operation_id="operation.multi_step", target={},
                        changes={"steps": [{"step_id": "s", "operation_id": "statistical.explore", "spec": spec}]})
    assert result["changes"]["steps"][0]["spec"]["step_id"] == "other"


def test_the_operation_written_inside_changes_is_the_calls_operation():
    """Replay of 22ee4cf2: operation.multi_step inside changes was refused as a call without operation_id."""
    steps = [{"step_id": "s", "operation_id": "statistical.explore", "spec": {"operation": "summarize"}}]
    result = _normalize(target={}, changes={"operation_id": "operation.multi_step", "operation_version": "v1",
                                            "steps": steps})
    assert result["operation_id"] == "operation.multi_step" and result["operation_version"] == "v1"
    assert set(result["changes"]) == {"steps"}


def test_an_operation_inside_changes_beside_one_outside_stays_for_validation():
    changes = {"operation_id": "model.rerun", "steps": []}
    result = _normalize(operation_id="operation.multi_step", target={}, changes=changes)
    assert result["changes"]["operation_id"] == "model.rerun"


def _run_registry():
    from workbench.agent.toolsets import build_chain_tool_registry
    calls = []
    registry = build_chain_tool_registry(
        context_tools=(), proposal_tool_schema=OperationRegistry().proposal_tool_schema,
        update_plan=lambda *_: {}, run_operation=lambda args, *_: calls.append(args) or {"ran": True},
        plan_analysis=lambda *_: {}, inspect_analysis_completion=lambda *_: {})
    return registry, calls


def _run(registry, arguments):
    import asyncio
    return asyncio.run(registry.execute({"tool_id": "run_operation", "tool_call_id": "c", "arguments": arguments},
                                        session_id="s"))


def test_a_null_for_a_field_that_never_takes_null_is_read_as_not_given():
    """Replay of 22ee4cf2: playbook null beside steps was refused as sending both, 4 of 44 refusals."""
    from tests.test_agent_tool_contract_recovery import _request

    registry, calls = _run_registry()
    arguments = _request()
    arguments["changes"] = {**arguments["changes"], "playbook": None}
    result = _run(registry, arguments)
    assert result.ok and "playbook" not in calls[0]["changes"]
    assert any("changes.playbook was null" in note for note in result.output["workbench_notes"])


def test_both_forms_null_is_still_refused_as_neither_given():
    from tests.test_agent_tool_contract_recovery import _request

    registry, calls = _run_registry()
    arguments = _request()
    arguments["changes"] = {"steps": None, "playbook": None}
    assert not _run(registry, arguments).ok and not calls


def test_a_null_where_the_schema_takes_any_value_is_kept():
    schema = {"type": "object", "properties": {"filter": {"type": "object", "properties": {"value": {}}},
                                               "level": {"type": ["number", "null"]}}}
    dropped: list[str] = []
    value = {"filter": {"value": None}, "level": None}
    assert tools_module._without_nulls([schema], value, "", dropped) == value and dropped == []


def _definition(side_effect):
    return tools_module.ToolDefinition(
        tool_id="reader", version="v1", side_effect=side_effect, handler=lambda *_: {},
        input_schema={"type": "object", "properties": {"limit": {"type": "integer", "minimum": 1, "maximum": 50},
                                                       "level": {"type": "number", "maximum": 1}}})


def _clamped(side_effect, arguments):
    notes: list[str] = []
    token = tools_module._TOOL_NOTES.set(notes)
    try:
        return tools_module._clamp_read_counts(_definition(side_effect), arguments), notes
    finally:
        tools_module._TOOL_NOTES.reset(token)


def test_a_read_asking_for_more_than_its_maximum_reads_the_maximum_with_a_note():
    """35 live refusals of show_dataset_rows for a limit above 50."""
    clamped, notes = _clamped("none", {"limit": 120})
    assert clamped == {"limit": 50} and "read 50" in notes[0]


@pytest.mark.parametrize("side_effect,arguments", [
    ("none", {"level": 1.5}),
    ("none", {"limit": 0}),
    ("workspace_write", {"limit": 120}),
])
def test_only_read_counts_above_their_maximum_are_clamped(side_effect, arguments):
    clamped, notes = _clamped(side_effect, arguments)
    assert clamped == arguments and notes == []


def test_union_branch_explanations_preserve_shared_constraints_and_exact_paths():
    choice = {"properties": {"count": {"type": "integer", "minimum": 1}}, "oneOf": [
        {"properties": {"kind": {"const": "use"}}, "required": ["key"]},
        {"properties": {"kind": {"const": "skip"}}}]}
    schema = {"properties": {"items": {"type": "array", "items": choice}}}
    use = {"kind": "use", "count": 0}
    details = tools_module.validation_details(schema, {"items": [use]})
    assert {(d["path"], d["constraint"]) for d in details} == {
        ("items.0.count", "minimum"), ("items.0", "required")}
    assert next(d["required_paths"] for d in details if "required_paths" in d) == ["arguments.items.0.key"]
    assert tools_module.validation_details(schema, {"items": [{**use, "key": "ok", "count": 1}]}) == []
    ambiguous = {"oneOf": [{"properties": {"id": {"const": "x"}}}, {"required": ["id"]}]}
    assert tools_module.validation_details(ambiguous, {"id": "x"})[0]["constraint"] == "oneOf"

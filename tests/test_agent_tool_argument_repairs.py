"""Arguments with one possible meaning are corrected with a note; anything else stays refused."""
import pytest

from tests.workflow_fixtures import model_branch, workflow_step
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


_STEPS = [workflow_step("s", "statistical.explore", {"operation": "summarize"})]


@pytest.mark.parametrize("arguments", [
    {"operation_id": "statistical.explore", "changes": {"operation": "summarize", "selected_columns": ["a"]}},
    {"changes": {"operation_id": "operation.multi_step", "operation_version": "v1", "steps": _STEPS}},
    {"operation_id": "operation.multi_step", "changes": {"workflow_id": "x", "steps": _STEPS}},
    {"operation_id": "operation.multi_step", "changes": {"depends_on": [], "steps": _STEPS}},
    {"operation_id": "operation.multi_step", "changes": {"step_operation_ids": ["statistical.explore"], "steps": _STEPS}},
])
def test_a_call_in_a_form_the_model_no_longer_sees_is_left_for_validation_to_refuse(arguments):
    """2026-12-15 decision: the model sees only operation.multi_step with changes.steps, so another
    envelope is refused naming that form instead of being rewritten into it."""
    result = _normalize(target={}, **arguments)
    assert result.get("operation_id") == arguments.get("operation_id")
    assert set(result["changes"]) == set(arguments["changes"])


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
                        changes={"steps": [workflow_step("s", "statistical.explore", spec)]})
    assert result["changes"]["steps"][0]["spec"]["step_id"] == "other"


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


def _lifted(arguments):
    from workbench.agent.tools import _lift_misplaced_fields

    registry, _ = _run_registry()
    return _lift_misplaced_fields(registry._definitions["run_operation"], arguments)


def test_a_call_field_written_inside_changes_moves_beside_it():
    reasons = [{"step_id": "iv", "branch_id": "main", "reason": "instrumented"}]
    steps = [workflow_step("s", "statistical.explore", {})]
    result = _lifted({"operation_id": "operation.multi_step", "target": {},
                      "changes": {"steps": steps, "method_choice_reasons": reasons}})
    assert result["method_choice_reasons"] == reasons and result["changes"] == {"steps": steps}


def test_a_field_the_call_already_gives_or_no_form_declares_there_stays_for_validation():
    given = {"operation_id": "operation.multi_step", "target": {"run_id": "a"},
             "changes": {"steps": [], "target": {"run_id": "b"}}}
    assert _lifted(given) == given
    other_form = {"operation_id": "operation.multi_step", "target": {}, "changes": {"steps": [], "source": {}}}
    assert _lifted(other_form) == other_form


def test_a_model_branch_without_branch_id_is_named_after_its_step():
    from workbench.agent.operations import _with_branch_ids

    one = _with_branch_ids({"branches": [{"outcome": "y", "predictors": ["x"]}]}, "fit")
    assert [branch["branch_id"] for branch in one["branches"]] == ["fit"]
    two = _with_branch_ids({"branches": [{"outcome": "y", "predictors": ["x"]},
                                         model_branch("alt", "y", ["x", "z"])]}, "fit")
    assert [branch["branch_id"] for branch in two["branches"]] == ["fit_1", "alt"]
    clash = {"branches": [{"outcome": "y", "predictors": ["x"]}, model_branch("fit_1", "y", ["z"])]}
    assert _with_branch_ids(clash, "fit") == clash


def test_the_operation_normalizer_names_unnamed_branches_of_a_workflow_step():
    from tests.test_agent_operation_request_refs import request
    from tests.workflow_fixtures import composed_plan
    from workbench.agent.operations import OperationRegistry, normalize_operation_target

    arguments = request()
    steps = [step for step in composed_plan() if step["operation_id"] == "model.genesis"]
    for branch in steps[0]["spec"]["branches"]:
        branch.pop("branch_id")
    arguments["changes"] = {"steps": steps}
    normalized = normalize_operation_target(OperationRegistry(), arguments)
    assert [b["branch_id"] for b in normalized["changes"]["steps"][0]["spec"]["branches"]] == ["models_1", "models_2"]


def _step(step_id, operation_id, depends_on, **spec):
    return {"step_id": step_id, "operation_id": operation_id, "spec": spec, "depends_on": depends_on}


@pytest.mark.parametrize("steps, implied", [
    ([_step("lag", "data.lag", []), _step("fit", "model.genesis", ["lag"]),
      _step("white", "diagnostics.white", ["fit"])], {"fit": "lag", "white": "lag"}),
    ([_step("a", "data.lag", []), _step("b", "data.recode", ["a"]),
      _step("fit", "model.genesis", ["a", "b"])], {"b": "a", "fit": "b"}),
    ([_step("a", "data.lag", []), _step("b", "data.recode", []),
      _step("fit", "model.genesis", ["a", "b"])], {}),
    ([_step("d", "statistical.derive_numeric", []), _step("fit", "model.genesis", ["d"])], {}),
    ([_step("a", "data.lag", []), _step("fit", "model.genesis", ["a"], source={"from_step": "a"})], {}),
    ([_step("fit", "model.genesis", ["earlier_operation_step"])], {}),
])
def test_a_frame_consumer_without_a_source_reads_its_only_upstream_dataset(steps, implied):
    """W1: the source a refusal would name is bound; independent or replayed producers are left to validation."""
    from workbench.agent.workflow_contract_parts.graph import implied_sources

    assert implied_sources(steps) == implied
    arguments = {"operation_id": "operation.multi_step", "changes": {"steps": steps}}
    bound = {step["step_id"]: step["spec"].get("source")
             for step in normalize_operation_target(OperationRegistry(), arguments)["changes"]["steps"]}
    for step_id, producer in implied.items():
        assert bound[step_id] == {"from_step": producer, "output": "produced_dataset"}


def _fit(step_id, *branch_ids):
    return _step(step_id, "model.genesis", [], model_family="ols",
                 branches=[model_branch(branch, "y", ["x", "z"][:index + 1])
                           for index, branch in enumerate(branch_ids)])


@pytest.mark.parametrize("steps, branch_id, depends_on", [
    ([_fit("fit", "main"), _step("white", "model.white_test", [], branch_id="main")], "main", ["fit"]),
    ([_fit("fit", "main"), _step("white", "model.white_test", [])], "main", ["fit"]),
    ([_fit("fit", "main"), _step("white", "model.white_test", ["fit"])], "main", ["fit"]),
    ([_fit("fit", "a", "b"), _step("white", "model.white_test", [])], None, []),
    ([_fit("fit", "main"), _fit("alt", "main"), _step("white", "model.white_test", [], branch_id="main")],
     "main", []),
    ([_fit("fit", "main"), _fit("alt", "other"), _step("white", "model.white_test", [])], None, []),
    ([_fit("fit", "main"), _step("white", "model.white_test", ["fit"], branch_id="other")], "other", ["fit"]),
    ([_step("white", "model.white_test", ["earlier_fit"], branch_id="main")], "main", ["earlier_fit"]),
])
def test_a_branch_reader_depends_on_the_one_model_step_that_fits_its_branch(steps, branch_id, depends_on):
    """Live dev18-ask on 375ebe71f: four white tests named a branch without the model step that fits it."""
    from workbench.agent.operations import _with_model_branch_dependencies

    reader = _with_model_branch_dependencies(steps)[-1]

    assert reader["spec"].get("branch_id") == branch_id
    assert reader["depends_on"] == depends_on


@pytest.mark.parametrize("steps, named, fix", [
    ([_fit("fit", "main", "alt"), _step("white", "model.white_test", ["fit"], branch_id="other")],
     "no model step of this workflow declares branch 'other'",
     {"field": "changes.steps[1].spec.branch_id", "choices": ["main", "alt"]}),
    ([_fit("fit", "main"), _fit("alt", "main"), _step("white", "model.white_test", ["fit", "alt"], branch_id="main")],
     "2 of its dependencies declare branch main", {"field": "changes.steps[2].depends_on", "choices": ["fit", "alt"]}),
    ([_step("explore", "statistical.explore", [], operation="summarize", selected_columns=["y"]),
      _step("white", "model.white_test", [], branch_id="main")], "This workflow has no model step.", {}),
])
def test_a_branch_reader_without_its_model_step_is_told_the_workflows_branches(steps, named, fix):
    from workbench.refusals import refusal_fix
    from workbench.agent.workflow_contract_parts.graph import validate_workflow_steps
    from workbench.contracts.common.errors import OperationValidationError

    with pytest.raises(OperationValidationError) as refused:
        validate_workflow_steps(steps, available_columns=["y", "x", "z"])

    assert named in str(refused.value)
    assert ("diagnostics.white" in str(refused.value)) is not fix.get("field", "").endswith("depends_on")
    assert refusal_fix(refused.value) == fix


LMM_OPTIONS = {"fit_method": "reml", "group": "arm", "random_slope": True, "subject_id": "patient", "time": "visit"}


@pytest.mark.parametrize("family, branch_options, spec_fields, branch_fields", [
    ("linear_mixed_effects", [LMM_OPTIONS], {"model_options": LMM_OPTIONS}, {}),
    ("linear_mixed_effects", [LMM_OPTIONS, LMM_OPTIONS], {"model_options": LMM_OPTIONS}, {}),
    ("ols", [{"covariance": "clustered", "entity_col": "classroom"}], {"entity_col": "classroom"},
     {"covariance": "clustered"}),
])
def test_model_options_written_alike_in_every_branch_are_the_steps(family, branch_options, spec_fields, branch_fields):
    """Live dev18-ask on c47f51679: LMM options sent inside the branch were refused ten times as missing."""
    branches = [{"branch_id": f"b{index}", "outcome": "y", "predictors": ["x", "z"][:index + 1], "model_options": item}
                for index, item in enumerate(branch_options)]
    arguments = {"operation_id": "operation.multi_step",
                 "changes": {"steps": [_step("fit", "model.genesis", [], model_family=family, branches=branches)]}}

    spec = normalize_operation_target(OperationRegistry(), arguments)["changes"]["steps"][0]["spec"]

    assert {key: spec.get(key) for key in spec_fields} == spec_fields
    assert all("model_options" not in branch and all(branch.get(k) == v for k, v in branch_fields.items())
               for branch in spec["branches"])


@pytest.mark.parametrize("branch_options, spec_options", [
    ([LMM_OPTIONS, {**LMM_OPTIONS, "fit_method": "ml"}], None),
    ([LMM_OPTIONS], {"fit_method": "ml"}),
])
def test_branch_model_options_that_disagree_or_meet_step_options_are_left_for_validation(branch_options, spec_options):
    branches = [{"branch_id": f"b{index}", "outcome": "y", "predictors": ["x"], "model_options": item}
                for index, item in enumerate(branch_options)]
    spec = {"model_family": "linear_mixed_effects", "branches": branches,
            **({"model_options": spec_options} if spec_options else {})}
    arguments = {"operation_id": "operation.multi_step", "changes": {"steps": [_step("fit", "model.genesis", [], **spec)]}}

    normalized = normalize_operation_target(OperationRegistry(), arguments)["changes"]["steps"][0]["spec"]

    assert [branch["model_options"] for branch in normalized["branches"]] == branch_options


@pytest.mark.parametrize("extra, kept", [
    ({"source": {"run_id": "r1", "node_ref": "stage:cleaned"}}, False),
    ({"source": {"run_id": "r1"}}, False),
    ({"source": {"run_id": "r2", "node_ref": "stage:cleaned"}}, True),
    ({"source": {"run_id": "r1", "node_ref": "stage:cleaned"}, "intent": {"action": "x"}}, True),
])
def test_a_source_repeating_the_target_is_ignored_and_a_different_one_stays(extra, kept):
    """dev18 on c47f51679: three proposals sent the target again as source and were refused."""
    arguments = {"operation_id": "operation.multi_step", "target": {"run_id": "r1", "node_ref": "stage:cleaned"},
                 "changes": {"steps": [_step("explore", "statistical.explore", [], operation="summarize",
                                             selected_columns=["y"])]}, **extra}

    normalized = normalize_operation_target(OperationRegistry(), arguments)

    assert ("source" in normalized) is kept


@pytest.mark.parametrize("source, accepted", [("same", True), ("other", False)])
def test_run_operation_with_a_source_repeating_its_target_reaches_the_handler(source, accepted):
    import asyncio

    from tests.test_agent_tool_contract_recovery import _request
    from workbench.agent.toolsets import build_chain_tool_registry

    arguments = _request()
    arguments["source"] = dict(arguments["target"]) if source == "same" else {**arguments["target"], "run_id": "other"}
    registry = build_chain_tool_registry(
        context_tools=(), proposal_tool_schema=OperationRegistry().proposal_tool_schema,
        update_plan=lambda *_: {}, run_operation=lambda *_: {"ran": True}, plan_analysis=lambda *_: {},
        inspect_analysis_completion=lambda *_: {},
        normalize_target=lambda arguments: normalize_operation_target(OperationRegistry(), arguments))
    result = asyncio.run(registry.execute({"tool_id": "run_operation", "tool_call_id": "c", "arguments": arguments},
                                          session_id="s"))
    assert result.ok is accepted


def _diag(operation_id, depends_on, **spec):
    return _step("diag", operation_id, depends_on, input_mode="typed", **spec)


@pytest.mark.parametrize("steps, bindings, depends_on", [
    ([_fit("fit", "main"), _diag("diagnostics.influence", ["fit"], branch_id="main")],
     {"response": "y", "design": ["x"]}, ["fit"]),
    ([_fit("fit", "main"), _diag("diagnostics.vif", [], branch_id="main")], {"design": ["x"]}, ["fit"]),
    ([_fit("fit", "main"), _diag("diagnostics.breusch_pagan", ["fit"], branch_id="main",
                                 column_bindings={"response": "y", "design": ["x"]})],
     {"response": "y", "design": ["x"]}, ["fit"]),
    ([_fit("fit", "main"), _diag("diagnostics.breusch_pagan", ["fit"], branch_id="main",
                                 column_bindings={"response": "y", "design": ["z"]})], None, ["fit"]),
    ([_fit("fit", "main"), _fit("alt", "main"), _diag("diagnostics.influence", [], branch_id="main")], None, []),
    ([_diag("diagnostics.influence", ["earlier"], branch_id="main")], None, ["earlier"]),
])
def test_a_column_bound_step_naming_a_branch_reads_its_columns(steps, bindings, depends_on):
    """Live dev18 on c47f51679 and 375ebe71f: influence and Breusch-Pagan steps sent branch_id beside their fit."""
    from workbench.agent.operations import _with_branch_column_bindings

    step = _with_branch_column_bindings(steps)[-1]

    if bindings is None:
        assert step["spec"].get("branch_id") == "main"
    else:
        assert "branch_id" not in step["spec"] and step["spec"]["column_bindings"] == bindings
    assert step["depends_on"] == depends_on


def test_a_branch_with_categorical_terms_keeps_its_branch_id_for_validation():
    from workbench.agent.operations import _with_branch_column_bindings

    fit = _fit("fit", "main")
    fit["spec"]["branches"][0]["categorical"] = ["x"]
    step = _with_branch_column_bindings([fit, _diag("diagnostics.influence", ["fit"], branch_id="main")])[-1]
    assert step["spec"].get("branch_id") == "main"


@pytest.mark.parametrize("branches, outcomes", [
    ([{"branch_id": "a", "predictors": ["x"]}], ["y"]),
    ([{"branch_id": "a", "predictors": ["x"]}, {"branch_id": "b", "predictors": ["x", "z"]}], ["y", "y"]),
    ([{"branch_id": "a", "predictors": ["x"]}, model_branch("b", "w", ["x"])], None),
])
def test_an_outcome_given_once_on_the_step_is_every_branchs(branches, outcomes):
    """Live dev18: collinear and count_overdispersed named the outcome on the step and were refused."""
    arguments = {"operation_id": "operation.multi_step", "changes": {"steps": [
        _step("fit", "model.genesis", [], model_family="ols", outcome="y", branches=branches)]}}

    spec = normalize_operation_target(OperationRegistry(), arguments)["changes"]["steps"][0]["spec"]

    if outcomes is None:
        assert spec["outcome"] == "y"
    else:
        assert "outcome" not in spec and [branch["outcome"] for branch in spec["branches"]] == outcomes


@pytest.mark.parametrize("family, step_fields, branch_fields, covariance", [
    ("ols", {}, {"model_options": {"cluster": "classroom"}}, "clustered"),
    ("ols", {"model_options": {"cluster": "classroom"}}, {}, "clustered"),
    ("ols", {"model_options": {"cluster": "classroom"}, "covariance": "robust"}, {}, "robust"),
    ("ols", {"model_options": {"cluster": "classroom"}}, {"covariance": "robust"}, None),
    ("ols", {}, {}, "hc3"),
])
def test_a_cluster_column_with_no_covariance_names_clustered_covariance(family, step_fields, branch_fields, covariance):
    """Replay of dev18 cluster_rct on 375ebe71f: model_options.cluster with no covariance has one valid reading."""
    branch = {"branch_id": "a", "outcome": "y", "predictors": ["x"], **branch_fields}
    arguments = {"operation_id": "operation.multi_step", "changes": {"steps": [
        _step("fit", "model.genesis", [], model_family=family, branches=[branch], **step_fields)]}}

    spec = normalize_operation_target(OperationRegistry(), arguments)["changes"]["steps"][0]["spec"]

    assert spec.get("covariance") == covariance


@pytest.mark.parametrize("spec, accepted", [
    ({"outcome": "y", "predictors": ["x"], "covariance": "robust"}, True),
    ({"outcome": "y", "predictors": ["x"], "entity_col": "id"}, False),
])
def test_a_flat_family_step_reaches_the_handler_as_model_genesis_or_is_refused_readably(spec, accepted):
    import asyncio

    from tests.test_agent_tool_contract_recovery import _request
    from workbench.agent.toolsets import build_chain_tool_registry

    handled = []
    arguments = _request()
    arguments["changes"] = {"steps": [workflow_step("fit", "model.ols", spec)]}
    registry = build_chain_tool_registry(
        context_tools=(), proposal_tool_schema=OperationRegistry().proposal_tool_schema,
        update_plan=lambda *_: {}, run_operation=lambda arguments, *_: handled.append(arguments) or {"ran": True},
        plan_analysis=lambda *_: {}, inspect_analysis_completion=lambda *_: {},
        normalize_target=lambda arguments: normalize_operation_target(OperationRegistry(), arguments))
    result = asyncio.run(registry.execute({"tool_id": "run_operation", "tool_call_id": "c", "arguments": arguments},
                                          session_id="s"))
    assert result.ok is accepted
    if accepted:
        step, = handled[0]["changes"]["steps"]
        assert step["operation_id"] == "model.genesis" and step["spec"]["model_family"] == "ols"
        assert step["spec"]["branches"] == [model_branch("fit", "y", ["x"])]
    else:
        assert not handled and result.error == "ToolVisibleError"
        assert "workflow step fit (model.ols)" in result.error_details[0]["message"]

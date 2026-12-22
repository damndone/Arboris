"""Workflow steps written one per line become the same declared step objects, typed by each step's schema.

Review workflows, plan arithmetic and malformed object recovery through public tool boundaries."""
from __future__ import annotations

import asyncio
import pytest
from tests.test_agent_completion_request_refs import analysis  # noqa: F401
from tests.test_agent_operation_request_refs import origin
from workbench.agent.step_lines import (STEP_LINE_FORM, is_step_lines, read_fields, read_step_lines, split_fields,
                                        step_spec_schema)
from workbench.agent.tools import ToolVisibleError
from workbench.refusals import refusal_fix
import json
from tests.test_agent_plan_preflight import _arguments, _execute_tool, _exploration_step, fixture
from tests.test_agent_tool_contract_recovery import _request
from tests.test_v192_agent_argument_repair import _execute, _offered, _patched, _registry
from workbench.agent.model import ModelRequest, provider_request_parts


def test_lines_become_steps_typed_by_their_declared_fields():
    changes = read_step_lines(
        "desc: statistical.explore operation=summarize selected_columns=y,x1\n"
        "\n"
        "fit: model.ols outcome=y predictors=x1,x2 covariance=robust after=desc\n"
        "white: model.white_test branch_id=fit after=fit\n")
    assert changes == {"steps": [
        {"step_id": "desc", "operation_id": "statistical.explore",
         "spec": {"operation": "summarize", "selected_columns": ["y", "x1"]}},
        {"step_id": "fit", "operation_id": "model.ols",
         "spec": {"outcome": "y", "predictors": ["x1", "x2"], "covariance": "robust"}, "depends_on": ["desc"]},
        {"step_id": "white", "operation_id": "model.white_test", "spec": {"branch_id": "fit"},
         "depends_on": ["fit"]}]}


def test_json_values_dotted_fields_and_a_source_step():
    [step] = read_step_lines('fit: model.ols outcome=y predictors=["log wage","x"] from=clean '
                             'model_options.time_order=year label="Main fit"')["steps"]
    assert step["spec"]["predictors"] == ["log wage", "x"]
    assert step["spec"]["source"] == {"from_step": "clean", "output": "produced_dataset"}
    assert step["spec"]["model_options"] == {"time_order": "year"} and step["spec"]["label"] == "Main fit"


def test_numbers_and_booleans_follow_the_schema_and_a_misfit_is_refused():
    schema = {"type": "object", "properties": {"level": {"type": "number"}, "draws": {"type": "integer"},
                                               "robust": {"type": "boolean"}, "name": {"type": "string"},
                                               "power": {"type": "number"}}}
    assert read_fields(["level=0.95", "draws=200", "robust=true", "name=200", "power=3"], schema) == {
        "level": 0.95, "draws": 200, "robust": True, "name": "200", "power": 3}
    with pytest.raises(ValueError, match="draws"):
        read_fields(["draws=many"], schema)


def test_a_field_without_a_declared_type_takes_json_or_a_declared_enum_value():
    schema = {"type": "object", "properties": {"steps": {"description": "untyped"},
                                               "mode": {"enum": ["design", 2]}}}
    with pytest.raises(ValueError, match="declares no type"):
        read_fields(["steps=fit"], schema)
    assert read_fields(['steps=["fit"]', "mode=design"], schema) == {"steps": ["fit"], "mode": "design"}
    assert read_fields(["mode=2", "unknown=x"], schema) == {"mode": 2, "unknown": "x"}


@pytest.mark.parametrize("line", ["fit: model.ols outcome=y outcome=z predictors=x",
                                  "fit: model.ols outcome=y predictors=x from=a from=b",
                                  'fit: model.ols outcome=y predictors=x from=a source={"from_step":"b"}',
                                  "fit: model.ols outcome=y predictors=[NaN]"])
def test_a_line_that_says_one_thing_twice_or_holds_a_non_json_number_is_refused(line):
    with pytest.raises(ToolVisibleError, match="line 1"):
        read_step_lines(line)


def test_tokens_split_outside_quotes_and_brackets():
    assert split_fields('a=1 b="x y" c=[1, 2] d={"k": "v w"}') == ['a=1', 'b="x y"', 'c=[1, 2]', 'd={"k": "v w"}']
    assert is_step_lines("fit: model.ols") and not is_step_lines('{"steps": []}') and not is_step_lines("  ")


def test_an_unknown_step_offers_the_closest_names_and_a_bad_value_offers_the_contract():
    with pytest.raises(ToolVisibleError) as unknown:
        read_step_lines("fit: model.olss outcome=y")
    assert "model.ols" in refusal_fix(unknown.value)["choices"]
    with pytest.raises(ToolVisibleError, match="line 1") as bad:
        read_step_lines("fit: model.ols outcome")
    assert refusal_fix(bad.value)["next_call"] == {"tool_id": "inspect_operation_contract", "arguments": {
        "operation_id": "operation.multi_step", "step_operation_ids": ["model.ols"]}}
    with pytest.raises(ToolVisibleError) as header:
        read_step_lines("just words")
    assert refusal_fix(header.value)["next_call"]["tool_id"] == "inspect_operation_contract"
    assert step_spec_schema("not.a_step") is None and "one step per line" in STEP_LINE_FORM


def test_a_line_form_request_reaches_the_same_proposal_as_the_object_form(analysis):  # noqa: F811
    case = analysis
    metadata, _ = origin(case.repository, session_id="chain-session", invocation="lines")
    request = {"operation_id": "operation.multi_step",
               "target": {"run_id": case.run_id, "node_ref": "stage:cleaned"},
               "changes": "describe: statistical.explore operation=summarize selected_columns=rent,density"}
    result = asyncio.run(case.orchestrator.tool_registry("chain-a").execute(
        {"tool_call_id": "lines", "tool_id": "run_operation", "arguments": request},
        session_id="chain-session", metadata=metadata))
    assert result.ok, (result.error, result.error_details)
    assert any("1 step line" in note for note in result.output.get("workbench_notes", []))
    assert result.output["executed"] and result.output["operation"]["status"] == "completed", result.output
    [record] = [record for record in case.orchestrator.operation_store.list_records() if record.workflow_step_id is None]
    steps = record.changes["steps"]
    assert [(step["step_id"], step["operation_id"]) for step in steps] == [("describe", "statistical.explore")]
    assert steps[0]["spec"]["selected_columns"] == ["rent", "density"]


def test_a_line_that_names_no_step_is_refused_through_run_operation_with_choices(analysis):  # noqa: F811
    case = analysis
    metadata, _ = origin(case.repository, session_id="chain-session", invocation="lines-bad")
    request = {"operation_id": "operation.multi_step",
               "target": {"run_id": case.run_id, "node_ref": "stage:cleaned"},
               "changes": "fit: model.olss outcome=rent predictors=density"}
    result = asyncio.run(case.orchestrator.tool_registry("chain-a").execute(
        {"tool_call_id": "lines-bad", "tool_id": "run_operation", "arguments": request},
        session_id="chain-session", metadata=metadata))
    assert not result.ok and "model.olss is not a workflow step" in result.error_details[0]["message"]
    assert "model.ols" in result.error_details[0]["choices"]
    assert not case.orchestrator.operation_store.list_records()


def test_the_contract_reader_publishes_the_line_form():
    from workbench.agent.workflow_contracts import workflow_step_vocabulary

    assert workflow_step_vocabulary(detailed_steps=())["line_form"] == STEP_LINE_FORM


@pytest.mark.parametrize("fields", [
    r'options={"alpha":0.5,"\u0061lpha":0.9}',
    'options={"data":[{"n":1,"n":2}]}',
    'options={"alpha":1e700}', 'options=[-1e700]',
    'options={"alpha":0.7} options.alpha=0.8',
    'options.alpha=0.7 options={"alpha":0.8}',
    'options={} options.label=x', 'options.label=x options={}',
    'options..label=x',
])
def test_ambiguous_line_fields_never_replace_a_research_choice(fields):
    with pytest.raises(ToolVisibleError, match="line 1"):
        read_step_lines("fit: model.ols outcome=y predictors=x " + fields)


@pytest.mark.parametrize("field", ["weight=1e500", "weights=0,1,-1e500"])
def test_typed_numbers_cannot_overflow_or_replace_sibling_fields(field):
    schema = {"properties": {"weight": {"type": "number"}, "weights": {"type": "array", "items": {"type": "number"}}}}
    with pytest.raises(ValueError):
        read_fields([field], schema)
    assert read_fields(["a.b.x=1", "a.b.y=2"], {}) == {"a": {"b": {"x": "1", "y": "2"}}}


def test_review_can_submit_two_steps_in_one_call_and_still_needs_confirmation(fixture):
    fixture.orchestrator.execution_policy = "proposal_only"
    registry = fixture.orchestrator.tool_registry("chain-a")
    _, tools = provider_request_parts(ModelRequest(tools=registry.descriptors()), reasoning_source=None)
    wire = {tool["function"]["name"]: tool["function"] for tool in tools}
    assert "one proposal" in wire["run_operation"]["description"]
    assert "omit prepare_only" in wire["run_operation"]["description"]
    assert "calculate" in wire["update_plan"]["parameters"]["properties"]["steps"]["items"]["properties"]["operation_ids"]["description"]
    steps = [_exploration_step("first"), _exploration_step("second", group_by="group")]
    result = _execute_tool(fixture, "run_operation", _arguments(fixture, steps))
    assert result.ok and result.output["requires_confirmation"], result
    assert [step["step_id"] for step in result.output["proposal"]["changes"]["steps"]] == ["first", "second"]
    assert not fixture.orchestrator.operation_store.list_records()


def test_arithmetic_is_a_tool_and_does_not_save_an_invalid_plan(fixture):
    step = {"step_id": "contrast", "title": "Subtract published means", "operation_ids": ["calculate"]}
    result = _execute_tool(fixture, "update_plan", {"question": "Compare two means", "steps": [step]})
    assert result.output["saved"] is False
    assert "call calculate directly" in result.output["error"]
    assert "calculations" in result.output["error"]


def test_extra_closer_offers_a_validated_object_without_executing_it():
    registry, _, calls = _registry()
    args = _request()
    sent = {**args, "changes": json.dumps(args["changes"]) + "]"}
    result = _execute(registry, "run_operation", sent)
    assert not result.ok and not calls
    fixed = _patched(sent, _offered(result)["example_arguments_patch"])
    assert fixed == args
    assert _execute(registry, "run_operation", fixed).ok
    assert calls == [args]


@pytest.mark.parametrize("text", ['{"steps": [], "steps": []}]', '{"steps": []}{}', '{"steps": []}]]'])
def test_no_guess_when_text_is_ambiguous_or_invalid(text):
    registry, _, calls = _registry()
    result = _execute(registry, "run_operation", {**_request(), "changes": text})
    assert not result.ok and not calls and _offered(result) is None


def test_unsaved_plan_errors_cannot_reset_the_idle_budget(tmp_path):
    import asyncio

    from tests.test_v192_agent_idle_steps import CountingProject
    from workbench.agent.model import ModelStreamEvent
    from workbench.agent.tools import ToolDefinition

    project = CountingProject(tmp_path)
    project.tools.register(ToolDefinition(
        tool_id="update_plan", version="v1", side_effect="proposal",
        handler=lambda args, context: {"saved": False, "error": "unknown operation"},
        input_schema={"type": "object", "properties": {}}))
    project.agent.tools = project.tools.descriptors()

    class DraftAdapter:
        def __init__(self):
            self.requests = []

        async def stream(self, request):
            self.requests.append(request)
            if request.tools and len(self.requests) <= 4:
                yield ModelStreamEvent.tool_call_delta(request.request_id, {
                    "tool_call_id": str(len(self.requests)), "tool_id": "update_plan", "arguments": {}})
                yield ModelStreamEvent.done(request.request_id, finish_reason="tool_calls")
            else:
                yield ModelStreamEvent.text_delta(request.request_id, "Plan could not be saved.")
                yield ModelStreamEvent.done(request.request_id)

    adapter = DraftAdapter()
    project.agent.adapter = adapter
    asyncio.run(project.agent.prompt("Plan a comparison", budget={"max_steps": 6, "max_idle_steps": 2}))
    assert [bool(r.tools) for r in adapter.requests] == [True, True, False]
    assert project.payloads()[1]["refused_before_this_turn"] == 2
    assert all(p["ok"] and not p["output"]["saved"] for p in project.payloads())

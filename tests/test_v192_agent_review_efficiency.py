"""Review workflows, plan arithmetic and malformed object recovery through public tool boundaries."""
import json

import pytest

from tests.test_agent_plan_preflight import _arguments, _execute_tool, _exploration_step, fixture
from tests.test_agent_tool_contract_recovery import _request
from tests.test_v192_agent_argument_repair import _execute, _offered, _patched, _registry
from workbench.agent.model import ModelRequest, provider_request_parts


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

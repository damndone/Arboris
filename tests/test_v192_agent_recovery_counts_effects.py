"""Only attempts that ran something spend a step's two attempts (2026-12-05, user approved).

In the dev18-ask panel on v1.9.2 the Agent stopped 34 times after two refusals that ran nothing (a read refused for a
wrong id, an operation refused while it was validated), each stop ending the turn and spending a nudge. Codex and
Claude Code answer such a failure with its reason and let the model correct it; the two-attempt stop stays for
executed failures, denials and target decisions, which are what a specification search could tune against.
"""
import asyncio

import pytest

from tests.test_agent_core_restart import setup
from workbench.agent.model import ModelStreamEvent
from workbench.agent.recovery import record_failure
from workbench.agent.session import JsonlSessionRepository
from workbench.agent.tools import ToolDefinition, ToolRegistry, ToolVisibleError, agent_input_fault_names
from workbench.contracts.common.errors import OperationValidationError

SCHEMA = {"type": "object", "properties": {"n": {"type": "integer"}}}


def refused_read(arguments, context):
    raise ToolVisibleError("OPERATION_RESULT_NOT_IN_SCOPE: not an operation record id")


def refused_at_validation(arguments, context):
    raise OperationValidationError("spec is missing required field(s): operation")


def executed_and_failed(arguments, context):
    return {"executed": True, "operation": {"status": "failed", "error": "singular design"}}


def registry():
    tools = ToolRegistry()
    tools.register(ToolDefinition(tool_id="inspect_result", version="v1", input_schema=SCHEMA, side_effect="none",
                                  handler=refused_read))
    tools.register(ToolDefinition(tool_id="propose_invalid", version="v1", input_schema=SCHEMA,
                                  side_effect="proposal", handler=refused_at_validation))
    tools.register(ToolDefinition(tool_id="run_failing", version="v1", input_schema=SCHEMA, side_effect="proposal",
                                  handler=executed_and_failed))
    return tools


class Calls:
    def __init__(self, tool_ids):
        self.tool_ids = list(tool_ids)
        self.requests = 0

    async def stream(self, request):
        self.requests += 1
        if self.requests <= len(self.tool_ids):
            yield ModelStreamEvent.tool_call_delta(request.request_id, {
                "tool_call_id": f"call-{self.requests}", "tool_id": self.tool_ids[self.requests - 1],
                "arguments": {"n": self.requests}})
            yield ModelStreamEvent.done(request.request_id, "tool_calls")
        else:
            yield ModelStreamEvent.text_delta(request.request_id, "Answered from the evidence read so far.")
            yield ModelStreamEvent.done(request.request_id, "stop")


def run(tmp_path, tool_ids):
    async def scenario():
        adapter = Calls(tool_ids)
        core, _, repository = setup(tmp_path, adapter, runtime=registry())
        answer = await core.prompt("完成分析", budget={"max_steps": 12, "timeout_s": 30})
        failures = [e for e in repository.get_branch("session-a") if e.entry_type == "analysis_step_failure"]
        return answer, adapter.requests, failures
    return asyncio.run(scenario())


@pytest.mark.parametrize("tool_id", ["inspect_result", "propose_invalid"])
def test_refusals_that_ran_nothing_never_stop_the_step(tmp_path, tool_id):
    answer, requests, failures = run(tmp_path, [tool_id] * 4)
    assert requests == 5 and failures == []
    assert "部分完成" not in answer and answer.startswith("Answered")


def test_an_executed_failure_still_stops_at_the_second_attempt(tmp_path):
    answer, requests, failures = run(tmp_path, ["inspect_result", "run_failing", "inspect_result", "run_failing",
                                                 "run_failing"])
    assert requests == 4 and len(failures) == 2
    assert "部分完成" in answer


def test_a_denial_or_target_decision_counts_even_when_nothing_ran(tmp_path):
    repository = JsonlSessionRepository(tmp_path)
    repository.create_session("s", chain_id="c", role="chain")
    for index, output in enumerate([{"executed": False, "denied": True, "error": "project policy"},
                                    {"executed": False, "status": "needs_target_decision"}]):
        for attempt in (1, 2):
            call = {"tool_call_id": f"{index}-{attempt}", "tool_id": "run_operation",
                    "arguments": {"operation_id": f"op-{index}"}}
            result = record_failure(repository, "s", "command", attempt, call,
                                    {"ok": False, "error": "refused", "output": output}, ran_nothing=True)
            assert result["attempts"] == attempt and result["exhausted"] is (attempt == 2)


def test_validation_refusal_names_are_the_input_fault_classes():
    assert {"OperationValidationError", "PlanValidationError", "UnknownOperationError"} <= agent_input_fault_names()
    assert "ToolVisibleError" not in agent_input_fault_names()


def test_the_same_refused_call_repeated_is_still_stopped_by_the_identical_call_guard(tmp_path):
    class Same(Calls):
        async def stream(self, request):
            self.requests += 1
            yield ModelStreamEvent.tool_call_delta(request.request_id, {
                "tool_call_id": f"call-{self.requests}", "tool_id": "propose_invalid", "arguments": {"n": 1}})
            yield ModelStreamEvent.done(request.request_id, "tool_calls")

    async def scenario():
        adapter = Same([])
        core, _, repository = setup(tmp_path, adapter, runtime=registry())
        await core.prompt("完成分析", budget={"max_steps": 12, "max_consecutive_identical_tool_calls": 3,
                                             "timeout_s": 30})
        return adapter.requests
    assert asyncio.run(scenario()) <= 4

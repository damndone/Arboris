"""Only attempts that ran something spend a step's two attempts (2026-12-05, user approved).

In the dev18-ask panel on v1.9.2 the Agent stopped 34 times after two refusals that ran nothing (a read refused for a
wrong id, an operation refused while it was validated), each stop ending the turn and spending a nudge. Codex and
Claude Code answer such a failure with its reason and let the model correct it; the two-attempt stop stays for
executed failures, denials and target decisions, which are what a specification search could tune against.
"""
import asyncio

import pytest

from tests.operation_request_fixtures import execute_tool, tool_definition
from tests.test_agent_core_restart import setup
from workbench.agent.model import ModelStreamEvent
from workbench.agent.recovery import record_failure
from workbench.agent.session import JsonlSessionRepository
from workbench.agent.tools import ToolRegistry, ToolVisibleError, agent_input_fault_names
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
    tools.register(tool_definition("inspect_result", "none", SCHEMA, refused_read))
    tools.register(tool_definition("propose_invalid", "proposal", SCHEMA, refused_at_validation))
    tools.register(tool_definition("run_failing", "proposal", SCHEMA, executed_and_failed))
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


@pytest.mark.parametrize("spec", [
    {"outcome": "wage", "predictors": ["age"], "iv_instruments": ["dist"]},
    {"outcome": "wage", "predictors": ["age"], "iv_endog": "educ", "iv_instruments": ["dist"]},
])
def test_a_family_step_refused_by_its_schema_ran_nothing_and_spends_no_attempt(spec):
    """Live NVIDIA, 2026-12-19: two schema refusals of a model.iv_2sls step (a missing iv_endog, then a scalar where
    a list is declared) were counted as executed failures and spent both attempts of the step."""
    from types import SimpleNamespace

    from tests.test_agent_tool_contract_recovery import _request
    from workbench.agent.operations import OperationRegistry, normalize_operation_target
    from workbench.agent.tool_batches import ran_nothing
    from workbench.agent.toolsets import build_chain_tool_registry

    arguments = _request()
    arguments["changes"] = {"steps": [{"step_id": "iv_2sls", "operation_id": "model.iv_2sls", "spec": spec}]}
    tools = build_chain_tool_registry(
        context_tools=(), proposal_tool_schema=OperationRegistry().proposal_tool_schema,
        update_plan=lambda *_: {}, run_operation=lambda *_: {"ran": True},
        plan_analysis=lambda *_: {}, inspect_analysis_completion=lambda *_: {},
        normalize_target=lambda arguments: normalize_operation_target(OperationRegistry(), arguments))
    result = execute_tool(tools, {"tool_id": "run_operation", "tool_call_id": "c", "arguments": arguments},
        session_id="s")

    assert result.ok is False and result.error == "ToolVisibleError"
    assert "workflow step iv_2sls (model.iv_2sls)" in result.error_details[0]["message"]
    assert ran_nothing(SimpleNamespace(tool_runtime=tools), result)


def test_a_visible_refusal_not_marked_validation_only_still_counts():
    from types import SimpleNamespace

    from workbench.agent.tool_batches import ran_nothing
    from workbench.agent.tools import ToolResult

    result = ToolResult(tool_call_id="c", tool_id="run_operation", ok=False, error="ToolVisibleError",
                        error_details=[{"message": "PLAN_PREFLIGHT_BLOCKED: singular design"}])

    assert not ran_nothing(SimpleNamespace(tool_runtime=ToolRegistry()), result)


def test_one_attempt_budget_per_resolved_node_and_step_survives_replay(tmp_path):
    repo = JsonlSessionRepository(tmp_path)
    repo.create_session("s", chain_id="c", role="chain")

    def fail(i, target, changes):
        args = {"operation_id": "operation.multi_step", "target": {"run_id": "r", **target}, "changes": changes}
        call = {"tool_id": "run_operation", "arguments": args, "tool_call_id": str(i)}
        return record_failure(repo, "s", "c", i, call, {"ok": False, "output": {"status": "failed"}})

    steps = {"steps": [{"operation_id": "test.evidence"}]}
    assert fail(1, {"node_id": "a"}, steps)["attempts"] == 1
    assert fail(2, {"node_id": "b"}, steps)["attempts"] == 1
    for _ in range(2):
        result = fail(3, {"node_ref": "a"}, '{"steps":[{"operation_id":"test.evidence"}]}')
        assert result["exhausted"] and result["attempts"] == 2


def test_intent_and_its_workflow_share_one_limit_but_another_capability_does_not(tmp_path):
    repo = JsonlSessionRepository(tmp_path)
    repo.create_session("s", chain_id="c", role="chain")
    source = {"run_id": "r", "node_ref": "x", "artifact_id": "table"}

    def failed(step, **args):
        return record_failure(repo, "s", "c", step, {"tool_id": "run_operation", "arguments": args},
                              {"ok": False, "output": {"status": "failed"}})

    for step, name in enumerate(("test.evidence", "statistical.explore"), 1):
        intent = {"design": "compose", "goals": [{"capability": name, "bindings": {}}]}
        assert failed(step, source=source, intent=intent)["attempts"] == 1
    assert failed(3, target=source, operation_id="operation.multi_step",
                  changes={"steps": [{"operation_id": "test.evidence"}]})["exhausted"]


def test_resume_pre_normalization_invocation_once(tmp_path):
    from workbench.canonical import sha256_canonical as digest

    repo = JsonlSessionRepository(tmp_path)
    repo.create_session("s", chain_id="c", role="chain")
    args = {"operation_id": "sample", "target": {"run_id": "r", "node_id": "n"}}
    call = {"tool_id": "run_operation", "arguments": args, "tool_call_id": "a"}
    key = digest(["c", 1, "a"])
    old = digest(dict(tool_id="run_operation", operation_id="sample", operations=[],
                      source=dict(run_id="r", node_ref=None, artifact_id=None)))
    repo.append_once("s", "analysis_step_failure", dict(command_id="c", scope_sha256=old, tool_id="run_operation",
                     reason="failed", invocation_sha256=key), key=key, stage="analysis_step_failure")
    for i in (1, 2):
        failed = record_failure(repo, "s", "c", i, call, {"ok": False, "error": "failed"})
        assert failed["attempts"] == i

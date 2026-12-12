"""A loop is named while there is still budget, and at the idle limit the turn stops offering tools.

cs_hetero.open.1 (2026-12-07) sent the same broken `completion` text ten times in sixty requests and sent twenty
calls byte-identical to an earlier one; every refusal read exactly like the first, nothing executed after request
44, and the run ended at the cap with no answer.
"""
from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator

from workbench.agent.core import AgentCore
from workbench.agent.events import AgentEventStream
from workbench.agent.model import ModelRequest, ModelStreamEvent
from workbench.agent.session import JsonlSessionRepository
from workbench.agent.tools import ToolDefinition, ToolRegistry
from workbench.contracts.common.errors import OperationValidationError


class RefusingAdapter:
    """One tool call per request, with the arguments the scenario names."""

    def __init__(self, values: list[str]) -> None:
        self.values = values
        self.requests: list[ModelRequest] = []

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelStreamEvent]:
        self.requests.append(request)
        if len(self.requests) > len(self.values):
            yield ModelStreamEvent.text_delta(request.request_id, "verified part only")
            yield ModelStreamEvent.done(request.request_id, finish_reason="stop")
            return
        yield ModelStreamEvent.tool_call_delta(request.request_id, {
            "tool_call_id": f"sequence-{len(self.requests)}", "tool_id": "propose",
            "arguments": {"changes": self.values[len(self.requests) - 1]}})
        yield ModelStreamEvent.done(request.request_id, finish_reason="tool_calls")


class CountingProject:
    def __init__(self, tmp_path):
        self.repository = JsonlSessionRepository(tmp_path / "workbench")
        self.repository.create_session("session-a", chain_id="chain-a", role="chain")
        self.events = AgentEventStream(tmp_path / "workbench")
        self.tools = ToolRegistry()
        self.calls: list[dict] = []

        def propose(arguments, _context):
            if arguments["changes"] != "accepted":
                raise OperationValidationError("propose needs a real envelope")
            self.calls.append(arguments)
            return {"executed": True}

        self.tools.register(ToolDefinition(tool_id="propose", version="v1", side_effect="proposal", handler=propose,
                                           input_schema={"type": "object",
                                                         "properties": {"changes": {"type": "string"}}}))
        self.agent = AgentCore(self.repository, self.events, None, session_id="session-a",
                               tools=self.tools.descriptors(), tool_runtime=self.tools)

    def payloads(self) -> list[dict]:
        return [json.loads(entry.payload["content"]) for entry in self.repository.get_branch("session-a")
                if entry.entry_type == "message" and entry.payload.get("role") == "tool"]


def test_an_identical_refusal_is_named_as_a_repeat(tmp_path):
    async def scenario():
        project = CountingProject(tmp_path)
        project.agent.adapter = RefusingAdapter(["a", "a", "b", "accepted"])
        await project.agent.prompt("do it", budget={"max_steps": 6})
        payloads = project.payloads()
        assert "refused_before_this_turn" not in payloads[0]
        assert payloads[1]["refused_before_this_turn"] == 2
        assert "repeats one already refused" in payloads[1]["guidance"]
        repeats = [event for event in project.events.replay("session-a")
                   if event.event_type == "loop_guard" and event.payload.get("reason") == "repeated_refusal"]
        assert len(repeats) == 1

    asyncio.run(scenario())


def test_idle_steps_are_counted_and_named_before_the_limit(tmp_path):
    async def scenario():
        project = CountingProject(tmp_path)
        project.agent.adapter = RefusingAdapter(["a", "b", "c", "d", "accepted"])
        await project.agent.prompt("do it", budget={"max_steps": 8})
        payloads = project.payloads()
        assert [payload.get("idle_steps") for payload in payloads[:4]] == [None, None, None, 4]
        assert "produced nothing" in payloads[3]["guidance"]

    asyncio.run(scenario())


def test_the_idle_limit_closes_tools_and_asks_for_the_verified_part(tmp_path):
    async def scenario():
        project = CountingProject(tmp_path)
        adapter = RefusingAdapter(["a", "b", "c", "d", "e", "f", "g", "h", "i"])
        project.agent.adapter = adapter
        await project.agent.prompt("do it", budget={"max_steps": 12, "max_idle_steps": 8})

        wrap_ups = [entry for entry in project.repository.get_branch("session-a")
                    if entry.entry_type == "custom_message" and entry.payload.get("message_type") == "idle_wrap_up"]
        assert len(wrap_ups) == 1
        assert "Proposals and reads are closed" in wrap_ups[0].payload["content"]
        assert adapter.requests[-1].tools == []
        assert project.payloads()[8]["error"] == "proposals_closed"
        assert project.calls == []

    asyncio.run(scenario())


def test_closed_reads_do_not_trigger_impossible_completion_repairs(tmp_path):
    from tests.agent_reply_view import unverified
    from tests.test_agent_completion_recovery import partial

    async def scenario():
        project = CountingProject(tmp_path)
        adapter = RefusingAdapter(list("abcdefgh"))
        project.agent.adapter = adapter
        project.agent.completion_check = partial
        await project.agent.prompt("Finish the analysis", budget={"max_steps": 12, "max_idle_steps": 8})
        assert len(adapter.requests) == 9, "Stop requesting evidence once tools have closed"
        assert not adapter.requests[-1].tools and unverified(project.repository, "session-a")
        assert not any(e.payload.get("message_type") == "completion_recovery"
                       for e in project.repository.get_branch("session-a"))
        await project.agent.prompt("New question", budget={"max_steps": 1})
        assert adapter.requests[9].tools, "Reopen tools for a new command"

    asyncio.run(scenario())


def test_restart_between_idle_closure_and_answer_cannot_reopen_tools(tmp_path):
    import pytest
    from tests.test_agent_core_restart import ProcessLost, setup
    from tests.test_agent_completion_recovery import partial

    class Interrupted(RefusingAdapter):
        async def stream(self, request):
            if not request.tools:
                raise ProcessLost()
            async for event in super().stream(request):
                yield event

    async def scenario():
        tools = CountingProject(tmp_path).tools
        core, store, _ = setup(tmp_path, Interrupted(list("abcdefgh")), runtime=tools, create=False)
        core.attach_tools(tools.descriptors(), tools)
        core.completion_check = partial
        with pytest.raises(ProcessLost):
            await core.prompt("Finish the analysis", budget={"max_steps": 12, "max_idle_steps": 8, "timeout_s": 30})
        turn, = store.list_active()
        adapter = RefusingAdapter([])
        resumed, _, _ = setup(tmp_path, adapter, runtime=tools, create=False)
        resumed.attach_tools(tools.descriptors(), tools)
        resumed.completion_check = partial
        await resumed.resume(turn.turn_id)
        assert not adapter.requests[0].tools, "Resume the same command with its recorded tool closure"
        assert len(adapter.requests) == 1

    asyncio.run(scenario())


class ReadAdapter:
    """One read per request whose arguments differ while the evidence it names does not."""

    def __init__(self, answers: list[dict]) -> None:
        self.answers = answers
        self.requests: list[ModelRequest] = []

    async def stream(self, request: ModelRequest) -> AsyncIterator[ModelStreamEvent]:
        self.requests.append(request)
        index = len(self.requests) - 1
        if index >= len(self.answers):
            yield ModelStreamEvent.text_delta(request.request_id, "verified part only")
            yield ModelStreamEvent.done(request.request_id, finish_reason="stop")
            return
        yield ModelStreamEvent.tool_call_delta(request.request_id, {
            "tool_call_id": f"read-{index}", "tool_id": "read_node",
            "arguments": {"node_ref": f"model:{index}", "answer": self.answers[index]}})
        yield ModelStreamEvent.done(request.request_id, finish_reason="tool_calls")


def test_reads_that_name_no_new_evidence_close_the_turn_too(tmp_path):
    async def scenario():
        project = CountingProject(tmp_path)

        def read_node(arguments, _context):
            return {"node_ref": arguments["node_ref"], "artifact_id": arguments["answer"]["artifact_id"]}

        project.tools.register(ToolDefinition(tool_id="read_node", version="v1", side_effect="none",
                                              handler=read_node,
                                              input_schema={"type": "object", "properties": {
                                                  "node_ref": {"type": "string"},
                                                  "answer": {"type": "object"}}}))
        project.agent.tools = project.tools.descriptors()
        adapter = ReadAdapter([{"artifact_id": "a1"} for _ in range(9)])
        project.agent.adapter = adapter
        await project.agent.prompt("inspect it", budget={"max_steps": 12, "max_idle_steps": 8})

        wrap_ups = [entry for entry in project.repository.get_branch("session-a")
                    if entry.entry_type == "custom_message" and entry.payload.get("message_type") == "idle_wrap_up"]
        assert len(wrap_ups) == 1
        assert adapter.requests[-1].tools == []

    asyncio.run(scenario())


def test_a_new_artifact_id_resets_the_idle_count(tmp_path):
    async def scenario():
        project = CountingProject(tmp_path)

        def read_node(arguments, _context):
            return {"node_ref": arguments["node_ref"], "artifact_id": arguments["answer"]["artifact_id"]}

        project.tools.register(ToolDefinition(tool_id="read_node", version="v1", side_effect="none",
                                              handler=read_node,
                                              input_schema={"type": "object", "properties": {
                                                  "node_ref": {"type": "string"},
                                                  "answer": {"type": "object"}}}))
        project.agent.tools = project.tools.descriptors()
        adapter = ReadAdapter([{"artifact_id": "a1"}, {"artifact_id": "a2"}, {"artifact_id": "a3"},
                               {"artifact_id": "a4"}, {"artifact_id": "a5"}, {"artifact_id": "a6"},
                               {"artifact_id": "a7"}, {"artifact_id": "a8"}])
        project.agent.adapter = adapter
        await project.agent.prompt("inspect it", budget={"max_steps": 10, "max_idle_steps": 4})

        wrap_ups = [entry for entry in project.repository.get_branch("session-a")
                    if entry.entry_type == "custom_message" and entry.payload.get("message_type") == "idle_wrap_up"]
        assert wrap_ups == []
        assert adapter.requests[-1].tools != []

    asyncio.run(scenario())


def test_the_tool_free_wrap_up_still_carries_the_turns_evidence(tmp_path):
    """exp-lane-03d307d3 cs_hetero.open.2: the wrap-up request offered no tools, so every earlier tool
    result was sent as out of scope; asked for the verified part, the Agent had no evidence left and
    said every call had been refused."""
    from workbench.egress import REQUEST_TOOL_OUT_OF_SCOPE

    async def scenario():
        project = CountingProject(tmp_path)

        def read_node(arguments, _context):
            return {"node_ref": arguments["node_ref"], "artifact_id": arguments["answer"]["artifact_id"]}

        for tool_id, handler in (("read_node", read_node), ("inspect_request_details", lambda *_: {})):
            project.tools.register(ToolDefinition(tool_id=tool_id, version="v1", side_effect="none", handler=handler,
                                                  input_schema={"type": "object", "properties": {
                                                      "node_ref": {"type": "string"}, "answer": {"type": "object"}}}))
        project.agent.tools = project.tools.descriptors()
        adapter = ReadAdapter([{"artifact_id": "a1"} for _ in range(9)])
        project.agent.adapter = adapter
        await project.agent.prompt("inspect it", budget={"max_steps": 12, "max_idle_steps": 8})

        wrap_up = adapter.requests[-1]
        assert wrap_up.tools == []
        results = [message for message in wrap_up.messages if message.get("role") == "tool"]
        assert results and not any(message.get(REQUEST_TOOL_OUT_OF_SCOPE) for message in results)
        assert any('"a1"' in str(message.get("content")) for message in results)

    asyncio.run(scenario())


def test_reading_a_new_operation_contract_is_progress_and_rereading_one_is_not(tmp_path):
    """exp-lane-03d307d3 cs_hetero.open.2: five contract reads for five different operations named the same
    run and node, counted as steps that produced nothing, and helped close the turn at eight."""
    from workbench.agent import tool_batches

    class Core:
        _seen_evidence: set = set()

    class Result:
        ok = True

        def __init__(self, schema_id):
            self.output = {"owner_run_id": "r1", "contract": {"schema_id": schema_id, "target": {"run_id": "r1"}}}

    core = Core()
    core._seen_evidence = {"run_id:r1"}
    assert tool_batches._fresh_evidence(core, Result("model.genesis@v1"))
    assert tool_batches._fresh_evidence(core, Result("data.feature_recipe@v1"))
    assert not tool_batches._fresh_evidence(core, Result("model.genesis@v1"))

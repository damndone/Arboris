"""A refusal that repeats is named as a repeat, so a loop is visible before the step budget is gone.

cs_hetero.open.1 (2026-12-07) sent the same broken `completion` text ten times in sixty requests and sent
twenty calls byte-identical to an earlier one; every refusal read exactly like the first.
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
            yield ModelStreamEvent.text_delta(request.request_id, "done")
            yield ModelStreamEvent.done(request.request_id, finish_reason="stop")
            return
        yield ModelStreamEvent.tool_call_delta(request.request_id, {
            "tool_call_id": f"sequence-{len(self.requests)}", "tool_id": "propose",
            "arguments": {"changes": self.values[len(self.requests) - 1]}})
        yield ModelStreamEvent.done(request.request_id, finish_reason="tool_calls")


def _project(tmp_path):
    repository = JsonlSessionRepository(tmp_path / "workbench")
    repository.create_session("session-a", chain_id="chain-a", role="chain")
    events = AgentEventStream(tmp_path / "workbench")
    tools = ToolRegistry()

    def propose(arguments, _context):
        if arguments["changes"] != "accepted":
            raise OperationValidationError("propose needs a real envelope")
        return {"executed": True}

    tools.register(ToolDefinition(tool_id="propose", version="v1", side_effect="proposal", handler=propose,
                                  input_schema={"type": "object", "properties": {"changes": {"type": "string"}}}))
    return repository, events, tools


def _payloads(repository) -> list[dict]:
    return [json.loads(entry.payload["content"]) for entry in repository.get_branch("session-a")
            if entry.entry_type == "message" and entry.payload.get("role") == "tool"]


def test_an_identical_refusal_is_named_as_a_repeat(tmp_path):
    async def scenario():
        repository, events, tools = _project(tmp_path)
        adapter = RefusingAdapter(["a", "a", "b", "accepted"])
        agent = AgentCore(repository, events, adapter, session_id="session-a", tools=tools.descriptors(),
                          tool_runtime=tools)
        await agent.prompt("do it", budget={"max_steps": 6})
        payloads = _payloads(repository)
        assert "refused_before_this_turn" not in payloads[0]
        assert payloads[1]["refused_before_this_turn"] == 2
        assert "repeats one already refused" in payloads[1]["guidance"]
        repeats = [event for event in events.replay("session-a")
                   if event.event_type == "loop_guard" and event.payload.get("reason") == "repeated_refusal"]
        assert len(repeats) == 1

    asyncio.run(scenario())


def test_a_streak_of_refusals_is_named_without_a_result_between_them(tmp_path):
    async def scenario():
        repository, events, tools = _project(tmp_path)
        adapter = RefusingAdapter(["a", "b", "c", "d", "e", "accepted"])
        agent = AgentCore(repository, events, adapter, session_id="session-a", tools=tools.descriptors(),
                          tool_runtime=tools)
        await agent.prompt("do it", budget={"max_steps": 8})
        payloads = _payloads(repository)
        assert [payload.get("refusal_streak") for payload in payloads[:4]] == [None, None, None, 4]
        assert "nothing executed" in payloads[3]["guidance"]
        assert payloads[4]["refusal_streak"] == 5
        assert payloads[5].get("refusal_streak") is None and payloads[5]["ok"] is True

    asyncio.run(scenario())

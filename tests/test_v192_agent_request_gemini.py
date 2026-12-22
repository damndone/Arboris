"""Offline Gemini compatibility through the normal Agent tool loop."""
import asyncio
import json
from dataclasses import replace

import httpx
import pytest

from workbench.agent import model
from workbench.agent.core import AgentCore
from workbench.agent.events import AgentEventStream
from workbench.agent.model import OpenAICompatibleModelAdapter
from workbench.agent.session import JsonlSessionRepository
from workbench.agent.tools import ToolDefinition, ToolRegistry
from workbench.egress import egress_project
from workbench.http.agent_route_projection import _messages
from workbench.llm import client
from workbench.llm.config import LLMConfig
from workbench.llm.gemini import GeminiToolContinuation


GOOGLE = LLMConfig("https://generativelanguage.googleapis.com/v1beta/openai", "test-account",
                   "gemini-3-pro-preview", provider_id="test-google")
SIGNATURE = "b3BhcXVlLXRlc3Qtc2lnbmF0dXJl"
EXTRA = {"google": {"thought_signature": SIGNATURE}}


@pytest.mark.parametrize("change", ["none", "credential", "model", "provider", "endpoint",
                                     "alternate_transport", "conflicting_id", "conflicting_signature",
                                     "arguments", "receipt", "duplicate", "response_model",
                                     "byte_limit", "group_limit", "call_limit", "stop_with_tools"])
def test_split_tool_signature_is_private_to_the_active_tool_turn(tmp_path, monkeypatch, change):
    packets = []
    egress_messages = []
    executed = []
    observed_continuations = []
    core = None
    original_guard = client.guard_outgoing_messages

    def observe_guard(messages, **kw):
        egress_messages.append(json.dumps(messages))
        return original_guard(messages, **kw)

    monkeypatch.setattr(client, "guard_outgoing_messages", observe_guard)

    original_parts = model.provider_request_parts

    def prepare(request, **kw):
        if isinstance(request, model.GeminiToolRequest):
            observed_continuations.append(request.continuation)
        messages, tools = original_parts(request, **kw)
        if len(packets) == 1:
            calls = next(m["tool_calls"] for m in messages if "tool_calls" in m)
            if change == "arguments":
                calls[0]["function"]["arguments"] = '{"altered": true}'
            if change == "receipt":
                next(m for m in messages if m["role"] == "tool")["tool_call_id"] = "wrong-id"
            if change == "duplicate":
                calls.append(dict(calls[0]))
        return messages, tools

    monkeypatch.setattr(model, "provider_request_parts", prepare)

    def handler(request):
        packets.append(json.loads(request.content))
        if len(packets) == 1:
            chunks = [
                {"tool_calls": [{"index": 0, "id": "call-a", "function": {"name": "inspect_schema",
                                "arguments": "{"}}]},
                {"tool_calls": [{"index": 0, "function": {"arguments": "}"}, "extra_content": EXTRA}]},
            ]
            chunks[0]["tool_calls"].append({"index": 1, "id": "call-b", "function": {
                "name": "inspect_schema", "arguments": "{}"}})
            if change == "conflicting_id":
                chunks.append({"tool_calls": [{"index": 0, "id": "conflicting-id"}]})
            if change == "conflicting_signature":
                chunks.append({"tool_calls": [{"index": 0, "extra_content": {
                    "google": {"thought_signature": "conflicting-signature"}}}]})
            stop = "stop" if change == "stop_with_tools" else "tool_calls"
        elif len(packets) == 2 and change == "none":
            chunks = [{"tool_calls": [{"index": 0, "id": "call-c", "function": {
                "name": "read_metadata", "arguments": "{}"},
                "extra_content": {"google": {"thought_signature": "second-batch-signature"}}}]}]
            stop = "tool_calls"
        else:
            chunks = [{"content": "Done."}]
            stop = "stop"
        events = [{"choices": [{"delta": delta, "finish_reason": None}]} for delta in chunks]
        if change == "response_model" and len(packets) == 1:
            events[0]["model"] = "gemini-other"
            events[1]["model"] = GOOGLE.model
        events.append({"choices": [{"delta": {}, "finish_reason": stop}]})
        stream = "".join("data: " + json.dumps(event) + "\n\n" for event in events)
        return httpx.Response(200, content=stream + "data: [DONE]\n\n")

    make_client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: make_client(
        transport=httpx.MockTransport(handler), trust_env=False, **kw))
    repository = JsonlSessionRepository(tmp_path)
    repository.create_session("original", chain_id="chain", role="chain")
    registry = ToolRegistry()
    def execute(arguments, context):
        executed.append(arguments)
        changes = {
            "credential": {"api_key": "second-test-key"},
            "model": {"model": "gemini-other"},
            "provider": {"provider_id": "other"},
            "endpoint": {"base_url": "https://example.org/v1"},
        }
        if change in changes:
            core.adapter.config = replace(GOOGLE, **changes[change])
        if change == "alternate_transport":
            monkeypatch.setattr(client, "_async_client_factory", lambda _: httpx.AsyncClient())
        return {"columns": ["wage"]}

    registry.register(ToolDefinition("inspect_schema", "v1", {"type": "object"}, "none",
                                     execute))

    registry.register(ToolDefinition("read_metadata", "v1", {"type": "object"}, "none",
                                     lambda arguments, context: {"name": "synthetic"}))

    def prompt(config, session_id="original"):
        nonlocal core
        disk = JsonlSessionRepository(tmp_path)
        core = AgentCore(disk, AgentEventStream(tmp_path), OpenAICompatibleModelAdapter(config),
                         session_id=session_id, tools=registry.descriptors(), tool_runtime=registry)
        with egress_project(tmp_path):
            return asyncio.run(core.prompt("Inspect."))

    limits = {"byte_limit": "max_signature_bytes", "group_limit": "max_groups", "call_limit": "max_calls"}
    if change in limits:
        monkeypatch.setattr(GeminiToolContinuation, limits[change], 0)
        prompt(GOOGLE)
        assert len(packets) == 1
        assert executed == []
        assert observed_continuations and all(not state.groups for state in observed_continuations)
        return
    assert prompt(GOOGLE) == "Done."
    assert observed_continuations and all(not state.groups for state in observed_continuations)
    if change == "none":
        assert len(packets) == 3
        groups = [m["tool_calls"] for m in packets[2]["messages"] if m.get("tool_calls")]
        assert groups[0][0].get("extra_content") == EXTRA
        assert "extra_content" not in groups[0][1]
        assert groups[1][0]["extra_content"]["google"]["thought_signature"] == "second-batch-signature"
    assert executed == [{}, {}]
    assert '"wage"' not in json.dumps(packets[1])
    assert "egress_withheld" in json.dumps(packets[1])
    calls = next(m["tool_calls"] for m in packets[1]["messages"] if "tool_calls" in m)
    assert calls[0]["id"] == "call-a", "A late signature fragment cannot replace a completed tool identity"
    assert calls[0].get("extra_content") == (EXTRA if change in {"none", "stop_with_tools"} else None)
    assert "extra_content" not in calls[1]
    assert (SIGNATURE in egress_messages[1]) == (change in {"none", "stop_with_tools"})
    assert all(SIGNATURE.encode() not in f.read_bytes() for f in tmp_path.rglob("*") if f.is_file())
    assert SIGNATURE not in json.dumps(_messages(repository, "original"))
    assert prompt(GOOGLE) == "Done."
    assert SIGNATURE not in json.dumps(packets[-1])
    for config in (replace(GOOGLE, api_key="different-test-account"), replace(GOOGLE, model="gemini-other"),
                   replace(GOOGLE, provider_id="another-profile"), replace(GOOGLE, base_url="https://example.org/v1")):
        assert prompt(config) == "Done."
        assert SIGNATURE not in json.dumps(packets[-1])

import asyncio
from dataclasses import replace
import json

import httpx
import pytest

from workbench.agent.model import OpenAICompatibleModelAdapter, tool_continuation_scope
from workbench.http import llm_routes as routes
from workbench.llm import client
from workbench.llm.config import LLMConfig, _config_from_provider
from workbench.llm.provider_store import _provider_from_dict, provider_public_dict

FORMAT = "anthropic-messages"
TOOLS = [{"type": "function", "function": {"name": "read", "parameters": {"type": "object"}}}]
PROMPT = [{"role": "system", "content": "use receipts"}, {"role": "user", "content": "analyze"}]
COUNTS = {"input_tokens": 3, "cache_read_input_tokens": 5, "cache_creation_input_tokens": 7, "output_tokens": 1}


def config():
    return LLMConfig("https://provider.invalid/v1", "private-key", "custom", api_format=FORMAT,
                     reasoning_efforts=("high",), reasoning_effort="high", supports_vision=True)


def test_saved_provider_default_and_validation():
    old = dict(id="custom", name="Custom", base_url="https://x.example/v1", model="any", api_key="secret")
    assert _provider_from_dict(old).api_format == "openai-chat-completions"
    assert routes._public_provider_dict(_provider_from_dict(old))["api_format"] == "openai-chat-completions"
    native = _provider_from_dict({**old, "api_format": FORMAT})
    assert provider_public_dict(native)["api_format"] == FORMAT
    assert _config_from_provider(native, source="local").api_format == FORMAT
    assert _provider_from_dict(native.to_dict()) == native
    assert routes.ProviderUpsertRequest(**old, api_format=FORMAT).api_format == FORMAT
    assert routes.ModelsDiscoveryRequest(base_url=old["base_url"], api_key="secret", api_format=FORMAT).api_format == FORMAT
    with pytest.raises(ValueError):
        _provider_from_dict({**old, "api_format": "unknown"})


def wire(reason="end_turn"):
    yield {"type": "message_start", "message": {"id": "msg", "model": "custom", "usage": COUNTS}}
    blocks = [({"type": "thinking", "thinking": "", "signature": ""}, [
        {"type": "thinking_delta", "thinking": "opaque"}, {"type": "signature_delta", "signature": "sealed"}]),
        ({"type": "redacted_thinking", "data": "redacted"}, []),
        ({"type": "text", "text": ""}, [{"type": "text_delta", "text": "Here"}])]
    if reason != "end_turn":
        blocks.append(({"type": "tool_use", "id": "call", "name": "read", "input": {}}, [
            {"type": "input_json_delta", "partial_json": '{"x":'}, {"type": "input_json_delta", "partial_json": "2}"}]))
    for index, (block, deltas) in enumerate(blocks):
        yield {"type": "content_block_start", "index": index, "content_block": block}
        for delta in deltas:
            yield {"type": "content_block_delta", "index": index, "delta": delta}
        yield {"type": "content_block_stop", "index": index}
    yield {"type": "message_delta", "delta": {"stop_reason": reason}, "usage": {"output_tokens": 8}}
    yield {"type": "message_stop"}


def transport(monkeypatch, replies):
    sent = []
    original = httpx.AsyncClient

    def handle(request):
        sent.append(json.loads(request.content))
        assert request.url.path == "/v1/messages" and request.headers["x-api-key"] == "private-key"
        assert request.headers["anthropic-version"] == "2023-06-01" and "authorization" not in request.headers
        return httpx.Response(200, content="".join("data: " + json.dumps(p) + "\n\n" for p in next(replies)))

    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: original(transport=httpx.MockTransport(handle), **kw))
    return sent


async def collect(cfg, history=PROMPT, state=None):
    return [item async for item in client.async_stream_chat_completion(
        history, cfg, tools=TOOLS, model_config={"metered_output_limit": 99}, tool_continuation=state)]


def test_streamed_tool_result_roundtrip_is_private_metered_and_scoped(monkeypatch):
    sent = transport(monkeypatch, iter([wire("tool_use"), wire(), wire()]))
    cfg = config()
    adapter = OpenAICompatibleModelAdapter(cfg)
    with tool_continuation_scope(adapter, owner=object(), repository="r", session="s", command="c", ordinary=True) as state:
        assert state is not None
        events = asyncio.run(collect(cfg, state=state))
        assert "opaque" not in str(events) and "sealed" not in str(events)
        assert events[-1]["usage"]["prompt_tokens"] == 15 and events[-1]["usage"]["completion_tokens"] == 8
        assert events[-1]["finish_reason"] == "tool_calls"
        assert events[-2]["tool_call"]["arguments"] == {"x": 2}
        payload = sent[0]
        assert payload["system"] and payload["tools"][0]["input_schema"] == {"type": "object"}
        assert payload["output_config"]["effort"] == "high" and payload["max_tokens"] == 99
        assert payload["cache_control"]["type"] == "ephemeral" and payload["stream"]
        call = {"id": "call", "type": "function", "function": {"name": "read", "arguments": '{"x": 2}'}}
        history = [*PROMPT, {"role": "assistant", "content": "Here", "tool_calls": [call]},
                   {"role": "tool", "tool_call_id": "call", "content": "ok"}]
        assert asyncio.run(collect(cfg, history, state))[-1]["finish_reason"] == "stop"
        assert sent[1]["messages"][-2]["content"][:2] == [
            {"type": "thinking", "thinking": "opaque", "signature": "sealed"},
            {"type": "redacted_thinking", "data": "redacted"}]
        assert sent[1]["messages"][-1]["content"][0]["type"] == "tool_result"
        call["function"]["arguments"] = '{"x": 3}'
        asyncio.run(collect(cfg, history, state))
        assert "sealed" not in str(sent[2])
    assert not state.groups


@pytest.mark.parametrize("reason", ["refusal", "schema_enforcement_failed", "max_tokens"])
def test_incomplete_response_never_executes_tools(monkeypatch, reason):
    transport(monkeypatch, iter([wire(reason)]))
    events = asyncio.run(collect(config()))
    assert not any("tool_call" in event for event in events)
    assert events[-1]["finish_reason"] == ("length" if reason == "max_tokens" else reason)
    assert events[-1]["usage"]["total_tokens"] == 23


def test_truncation_or_no_usage_cannot_release_tools(monkeypatch):
    truncated = list(wire("tool_use"))[:-1]
    incomplete = list(wire("tool_use"))
    incomplete[0]["message"]["usage"] = {}
    transport(monkeypatch, iter([truncated, incomplete]))
    for _ in range(2):
        with pytest.raises(client.LLMUpstreamError):
            asyncio.run(collect(config()))


def test_image_and_nonstream_response_obey_checkpoint(monkeypatch):
    cfg = config()
    sent = []
    def handle(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"id": "m", "stop_reason": "end_turn", "usage": COUNTS,
            "content": [{"type": "text", "text": "ok"}], "model": "custom"})
    monkeypatch.setattr(client, "_client_factory", lambda _: httpx.Client(transport=httpx.MockTransport(handle)))
    def blocked(*args, **kwargs):
        raise client.EgressPolicyError("blocked")
    monkeypatch.setattr(client, "guard_outgoing_messages", blocked)
    with pytest.raises(client.LLMUpstreamError):
        client.chat_completion(PROMPT, cfg)
    assert not sent
    image = {"type": "image_url", "image_url": {"url": "data:image/png;base64,YWJj"}}
    monkeypatch.setattr(client, "guard_outgoing_messages", lambda *a, **kw: [{"role": "user", "content": [image]}])
    answer = client.chat_completion(PROMPT, cfg)
    assert answer["text"] == "ok" and answer["usage"]["total_tokens"] == 16
    assert sent[0]["messages"][0]["content"][0]["source"]["media_type"] == "image/png"
    with pytest.raises(client.LLMUpstreamError):
        client.chat_completion(PROMPT, replace(cfg, supports_vision=False))
    assert len(sent) == 1


@pytest.mark.parametrize("reason", ["refusal", "schema_enforcement_failed"])
def test_agent_registers_a_terminal_failure_and_preserves_real_usage(monkeypatch, reason):
    from workbench.agent.model import ModelRequest

    sent = transport(monkeypatch, iter([wire(reason)]))
    adapter = OpenAICompatibleModelAdapter(config())
    async def run():
        return [event async for event in adapter.stream(ModelRequest(messages=PROMPT))]
    events = asyncio.run(run())
    terminal = events[-1]
    assert terminal.type == "error" and terminal.error == "provider_" + reason
    assert terminal.usage["total_tokens"] == 23 and terminal.provider_request_id == "msg"
    assert len(sent) == 1 and not any(e.tool_call or e.type == "reasoning" for e in events)


def test_saving_an_edit_keeps_the_stored_protocol_and_no_secret():
    request = routes.ProviderUpsertRequest(id="lab", name="Lab", base_url="https://example.org/v1",
        model="m", api_key="private", api_format=FORMAT)
    original = routes._to_provider_record(request)
    updated = routes._to_provider_record(routes.ProviderUpsertRequest(name="new"), provider_id="lab", existing=original)
    public = routes._public_provider_dict(updated)
    assert public["api_format"] == FORMAT and "private" not in str(public)
    assert routes._provider_config(updated).api_format == FORMAT

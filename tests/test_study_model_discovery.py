import httpx
import pytest

from tests.test_llm_model_discovery import discovery


@pytest.mark.parametrize("protocol, source", [
    ("openai-chat-completions", {"name": "Research", "context_length": 128000,
        "architecture": {"input_modalities": ["text", "image"]}, "reasoning_levels": ["high", "medium", "invalid"]}),
    ("anthropic-messages", {"display_name": "Research", "max_input_tokens": 128000,
        "capabilities": {"image_input": {"supported": True}, "effort": {"supported": True,
            "high": {"supported": True}, "low": {"supported": False}, "medium": {"supported": True}}}}),
])
def test_discovery_preserves_only_reported_provider_capabilities(discovery, protocol, source):
    api, store, requests, install = discovery
    install(httpx.Response(200, json={"data": [
        {"id": "m", **source, "supports_named_tool_choice": False, "debug": "secret"},
        {"id": "deepseek-flash"}, {"id": "other", "context_length": True, "supports_vision": "yes"}]}))
    reply = api.post("/llm/providers/models/discover", json={
        "base_url": "https://provider.example/v1", "api_key": "draft-secret", "api_format": protocol})
    assert reply.status_code == 200 and not store.exists()
    named, bare, invalid = reply.json()["models"]
    assert named["display_name"] == "Research" and named["context_window_tokens"] == 128000
    assert named["reasoning_efforts"] == ["medium", "high"] and named["supports_vision"] is True
    assert named["supports_named_tool_choice"] is False
    assert "secret" not in reply.text and bare["display_name"] == bare["request_model"]
    for model in (bare, invalid):
        assert model["context_window_tokens"] is None and model["reasoning_efforts"] == []
        assert not model["supports_vision"] and "supports_named_tool_choice" not in model
    headers = requests[0].headers
    assert (headers.get("x-api-key") == "draft-secret") == (protocol == "anthropic-messages")

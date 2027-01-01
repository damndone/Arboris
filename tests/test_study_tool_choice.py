import pytest

from workbench.agent.model import OpenAICompatibleModelAdapter
from workbench.llm.client import _chat_request_payload
from workbench.llm.config import LLMConfig
from workbench.llm.provider_store import model_from_dict


@pytest.mark.parametrize("model", [
    "gateway/deepseek-flash", "deepseek-v4-flash", "claude-fable-5-1", "claude-fable-5-2",
    "claude-mythos-5-1", "claude-mythos-5-2", "claude-opus-5-5", "claude-opus-5-6",
    "anthropic/claude-sonnet-5.5", "claude-sonnet-5-6",
])
def test_automatic_choice_keeps_the_tool_and_does_not_force_it(model):
    config = LLMConfig("https://relay.example/v1", "unused", model)
    assert not OpenAICompatibleModelAdapter(config).supports_named_tool_choice()
    tools = [{"type": "function", "function": {"name": "inspect"}}]
    payload = _chat_request_payload([{"role": "user", "content": "check"}], config, tools,
                                    model_config={"tool_choice": tools[0]})
    assert payload.get("tool_choice", "auto") == "auto"
    assert payload["tools"] == tools


def test_arbitrary_model_capability_round_trip_and_unrelated_ids():
    record = model_from_dict({"display_name": "Office", "request_model": "custom",
                              "supports_named_tool_choice": False})
    assert model_from_dict(record.to_dict()).supports_named_tool_choice is False
    config = LLMConfig("https://relay.example/v1", "unused", "custom", supports_named_tool_choice=False)
    assert not OpenAICompatibleModelAdapter(config).supports_named_tool_choice()
    for name in ("unsupported-by-name", "claude-opus-5", "claude-opus-5-6-not-that-route"):
        assert OpenAICompatibleModelAdapter(LLMConfig(config.base_url, config.api_key, name)).supports_named_tool_choice()
    with pytest.raises(ValueError):
        model_from_dict({**record.to_dict(), "supports_named_tool_choice": "false"})

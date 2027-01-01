import asyncio
from pathlib import Path

import pytest

from workbench.agent import launcher


def test_launcher_keeps_default_when_safe_and_avoids_nested_checkout(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    default = tmp_path / "Arboris"
    assert launcher.default_parent() == default
    (default / ".git").mkdir(parents=True)
    original = default / "saved"
    original.mkdir()
    assert not launcher.default_parent().resolve().is_relative_to(default)
    assert original.is_dir()
    fallback = launcher.default_parent()
    fallback.symlink_to(default, target_is_directory=True)
    assert not launcher.default_parent().resolve().is_relative_to(default)
    (tmp_path / ".git").write_text("gitdir: elsewhere")
    with pytest.raises(launcher.ProjectRequestError):
        launcher.default_parent()


@pytest.mark.parametrize("last, status", [
    ({"prompt_tokens": 3, "completion_tokens": 2}, "reported"),
    (None, "unavailable"), ({"prompt_tokens": True, "completion_tokens": 0}, "invalid")])
def test_counts_every_call_or_marks_the_turn_unknown(last, status):
    known = {"prompt_tokens": 5, "completion_tokens": 4}
    responses = iter([{"tool_calls": [{"tool_id": "invalid", "tool_call_id": "1", "arguments": {}}],
                       "text": "", "usage": known}, {"text": "ok", "usage": last}])

    async def chat(*args, **kwargs):
        return next(responses)

    reply = asyncio.run(launcher.run_launcher_turn([], None, chat=chat)).to_dict()
    assert reply["usage_status"] == status
    assert reply["usage_by_call"][0] == known
    if status == "reported":
        assert reply["usage"] == {"prompt_tokens": 8, "completion_tokens": 6, "total_tokens": 14}
    else:
        assert reply["usage"] is None


def test_non_streaming_proposal_keeps_counts_and_never_forwards_other_provider_fields(tmp_path, monkeypatch):
    import httpx
    from workbench.llm import client

    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    def handle(request):
        call = {"id": "c", "type": "function", "function": {"name": "create_project", "arguments": '{"name":"paper"}'}}
        return httpx.Response(200, json={"choices": [{"message": {"content": "", "tool_calls": [call]}}],
            "usage": {"prompt_tokens": 91, "completion_tokens": 7, "total_tokens": 98, "debug": "no-egress"}})
    monkeypatch.setattr(client, "_async_client_factory", lambda cfg: httpx.AsyncClient(transport=httpx.MockTransport(handle)))
    cfg = client.LLMConfig("https://example.invalid/v1", "unused", "test")
    result = asyncio.run(launcher.run_launcher_turn([{"role": "user", "content": "new project"}],
        cfg, chat=client.async_chat_completion)).to_dict()
    assert result["proposal"]["name"] == "paper" and result["usage_status"] == "reported"
    assert result["usage"]["total_tokens"] == 98 and "no-egress" not in str(result)

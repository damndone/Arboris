"""Record the primary model's exact words before terminal publication."""
import asyncio
import hashlib

import pytest

from tests.test_agent_core_restart import setup
from workbench.agent.model import ModelStreamEvent


@pytest.mark.parametrize("reason", ["stop", "error", "aborted"])
def test_terminal_marker_uses_original_provider_bytes(tmp_path, reason):
    words = "ANALYSIS COMPLETE  \n"

    class Adapter:
        async def stream(self, request):
            yield ModelStreamEvent.text_delta(request.request_id, words)
            if reason == "error":
                yield ModelStreamEvent.from_error(request.request_id, "provider_error")
            else:
                yield ModelStreamEvent.done(request.request_id, reason)

    core, _, repository = setup(tmp_path, Adapter())
    core.completion_check = lambda: {"status": "partial", "missing": ["report:registered_nonempty"]}
    asyncio.run(core.prompt("Please complete the analysis.", budget={"max_steps": 1, "timeout_s": 30}))
    payload = next(entry.payload for entry in reversed(repository.get_branch("session-a"))
                   if entry.payload.get("role") == "assistant" and entry.payload.get("stop_reason") == reason)
    state = payload["analysis_completion"]
    assert state["model_response_sha256"] == hashlib.sha256(words.encode()).hexdigest()
    assert state["model_marker"] is True
    assert state["server_marker"] is False

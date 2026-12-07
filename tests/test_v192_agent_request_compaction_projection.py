import asyncio

import pytest

from tests.test_agent_compaction import Scripted, exchange, session
from workbench.llm.config import LLMConfig
from workbench.agent.compaction import CompactionPolicy
from workbench.agent.core import AgentCore
from workbench.agent.events import AgentEventStream
from workbench.agent.model import OpenAICompatibleModelAdapter
from workbench.agent.request_details import DETAIL_TOOL


class ProjectedTape(Scripted):
    estimated_input_tokens = OpenAICompatibleModelAdapter.estimated_input_tokens
    reasoning_source = OpenAICompatibleModelAdapter.reasoning_source
    config = LLMConfig(base_url="https://example.test", api_key="offline", model="test",
                       provider_id="test", provider_name="Test", source="local")


@pytest.mark.parametrize(("adapter_type", "history", "description", "expected"), [
    (ProjectedTape, "short", "y", False), (ProjectedTape, "short", "y" * 20000, True),
    (ProjectedTape, "x" * 12000, "y", True), (Scripted, "short", "y" * 20000, True)
], ids=["sent-input-fits", "sent-tool-declaration-overflows", "retained-history-overflows", "unknown-adapter"])
def test_compaction_measures_the_sent_request_or_the_existing_fallback(tmp_path, adapter_type, history, description,
                                                                       expected):
    repo = session(tmp_path)
    exchange(repo, "earlier question", history)
    adapter = adapter_type(["checkpoint", "final"] if expected else ["final"])
    tools = [{"tool_id": name, "description": name, "input_schema": {"type": "object", "properties": props}}
             for name, props in [(DETAIL_TOOL, {}), ("inspect_stats", {"x": {"type": "string", "description": description}})]]
    core = AgentCore(repo, AgentEventStream(tmp_path), adapter, session_id="s", tools=tools,
                     compaction_policy=CompactionPolicy(4000))
    assert asyncio.run(core.prompt("Continue.")) == "final"
    assert len(adapter.requests) == 1 + expected
    assert bool([e for e in repo.get_branch("s") if e.entry_type == "compaction"]) is expected


def test_sent_tool_declarations_and_unpriced_inputs_keep_their_budget():
    from workbench.agent.model import GeminiToolRequest, ModelRequest

    adapter = ProjectedTape([])
    full = {"tool_id": "inspect_stats", "description": "Read a statistic.",
            "input_schema": {"type": "object", "properties": {"x": {"type": "string", "description": "y" * 20000}}}}
    detail = {"tool_id": DETAIL_TOOL, "description": "Read details.", "input_schema": {"type": "object"}}
    tools = [full, detail]
    assert adapter.estimated_input_tokens(ModelRequest(tools=tools)) > 3000
    assert adapter.estimated_input_tokens(GeminiToolRequest(tools=tools)) is None
    image = {"role": "user", "content": "Inspect the attachment.", "attachment_image": {"attachment_id": "photo"}}
    assert adapter.estimated_input_tokens(ModelRequest(messages=[image])) is None

"""Price the model-visible request and preserve the current tool schema and unseen results."""

import asyncio
import json

import pytest
from jsonschema import Draft202012Validator

from tests.test_agent_compaction import Scripted, exchange, session
from tests.test_v192_agent_request_projection import tool_content, append_result, setup
from workbench.agent.compaction import CompactionPolicy
from workbench.agent.core import AgentCore
from workbench.agent.events import AgentEventStream
from workbench.agent.model import ModelRequest, OpenAICompatibleModelAdapter, provider_request_parts
from workbench.agent.request_details import DETAIL_TOOL, first_unseen_result
from workbench.egress import EgressPolicy, save_policy
from workbench.llm.config import LLMConfig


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


@pytest.mark.parametrize("compact", [False, True])
def test_provider_projects_each_snapshot_once_without_reusing_pre_compaction_history(tmp_path, monkeypatch, compact):
    from tests.test_agent_reasoning_passback import _stream
    from workbench.agent import model

    repo = session(tmp_path)
    history = "earlier " * (3500 if compact else 1)
    exchange(repo, "q1", history)
    adapter = OpenAICompatibleModelAdapter(ProjectedTape.config)
    seen = []
    original = model.provider_request_parts

    def project(request, **kwargs):
        seen.append(request.request_id)
        return original(request, **kwargs)

    monkeypatch.setattr(model, "provider_request_parts", project)
    replies = ["checkpoint", "final"] if compact else ["final"]
    sent = _stream(monkeypatch, *[[{"type": "text_delta", "delta": reply}, {"type": "done"}] for reply in replies])
    core = AgentCore(repo, AgentEventStream(tmp_path), adapter, session_id="s",
                     compaction_policy=CompactionPolicy(4000, reserve_tokens=10, keep_recent_tokens=10))
    assert asyncio.run(core.prompt("q2")) == "final"
    assert len(sent) == len(replies)
    assert len(seen) == len(set(seen)), "Reuse the measured projection on the same provider request"
    assert (history in str(sent[-1])) is not compact
    assert any(m.get("name") == "context_compaction" for m in sent[-1]) is compact


def test_overflow_prices_the_request_that_is_actually_retried(tmp_path):
    repo = session(tmp_path)
    exchange(repo, "previous", "answer")
    adapter = ProjectedTape(["!overflow", "summary", "new answer"])
    seen = []

    def estimate(request):
        seen.append(request.request_id)
        return 123 if len(seen) == 1 else 57

    adapter.estimated_input_tokens = estimate
    core = AgentCore(repo, AgentEventStream(tmp_path), adapter, session_id="s",
                     compaction_policy=CompactionPolicy(4000, reserve_tokens=10, keep_recent_tokens=10))
    assert asyncio.run(core.prompt("Continue.")) == "new answer"
    original, _, retry = adapter.requests
    assert seen == [original.request_id, retry.request_id]
    end, = [e for e in core.events.replay("s") if e.event_type == "compaction_end"]
    assert end.payload["tokens_before"] == 123 and end.payload["tokens_after"] == 57


def test_measured_input_cannot_move_between_requests_or_reasoning_sources(monkeypatch):
    from dataclasses import replace
    from tests.test_agent_reasoning_passback import _stream
    from workbench.agent.model import ModelRequest

    adapter = OpenAICompatibleModelAdapter(ProjectedTape.config)
    original = ModelRequest(messages=[{"role": "assistant", "content": "old",
        "reasoning_content": "private", "reasoning_source": adapter.reasoning_source()}])
    done = [{"type": "done", "finish_reason": "stop"}]
    calls = _stream(monkeypatch, done, done, done, done)

    async def send(request, measured):
        return [event async for event in adapter.stream(request, measured=measured)]

    measured = adapter.prepare_text_input(original)
    scoped = replace(original, tools=[{"tool_id": "inspect", "input_schema": {"enum": ["a"]}}])
    before = adapter.prepare_text_input(scoped)
    scoped.tools[0]["input_schema"]["enum"].append("b")
    assert not before.matches(scoped, adapter.reasoning_source())
    changed = replace(original, messages=[{"role": "user", "content": "new"}])
    asyncio.run(send(changed, measured))
    original.messages[0]["reasoning_source"]["model"] = "previous"
    asyncio.run(send(original, measured))
    original.messages[0]["reasoning_source"] = adapter.reasoning_source()
    original.messages[0]["content"] = "corrected"
    del original.messages[0]["reasoning_content"]
    asyncio.run(send(original, measured))
    original.messages[0]["reasoning_content"] = "sensitive"
    measured = adapter.prepare_text_input(original)
    monkeypatch.setattr(adapter, "reasoning_source", lambda: {"model": "other"})
    asyncio.run(send(original, measured))
    assert calls == [changed.messages, *[[{"role": "assistant", "content": content}]
                                         for content in ("old", "corrected", "corrected")]]


def test_measurement_tracks_receipt_metadata_and_plain_text_positions():
    from workbench.agent.model import ModelRequest
    from workbench.egress import OutcomeText
    adapter = OpenAICompatibleModelAdapter(ProjectedTape.config)
    receipt = OutcomeText.publish({"status": "failed"}, ["received"], checks={"verified": False})
    request = ModelRequest(messages=[{"role": "system", "name": "workbench_operation_result", "content": receipt},
                                     {"role": "user", "content": "one"}],
                           tools=[{"tool_id": "run", "description": "two"}, {"tool_id": "read", "description": None}])
    measured = adapter.prepare_text_input(request)
    assert measured.matches(request, adapter.reasoning_source())
    receipt.checks["verified"] = True
    assert not measured.matches(request, adapter.reasoning_source())
    receipt.checks["verified"] = False
    request.tools[0]["description"], request.tools[1]["description"] = None, "two"
    assert not measured.matches(request, adapter.reasoning_source())


@pytest.mark.parametrize(("followup", "recovering"), [
    ([], True),
    ([{"role": "assistant", "content": "", "tool_calls": [
        {"tool_id": "update_plan", "tool_call_id": "edit", "arguments": {}}]},
      {"role": "tool", "tool_call_id": "edit", "name": "update_plan", "content": '{"ok":false}'}], True),
    ([{"role": "user", "content": "Ask an unrelated question."}], False),
])
def test_completion_result_schema_is_declared_in_every_request(tmp_path, monkeypatch, followup, recovering):
    _, registry, _ = setup(tmp_path, monkeypatch)
    tools = registry.descriptors()
    recovery = {"role": "user", "name": "workbench_completion_recovery", "content": "Bind the verified result."}
    _, specs = provider_request_parts(ModelRequest(messages=[recovery, *followup], tools=tools), reasoning_source=None)
    declared = next(t["function"] for t in specs if t["function"]["name"] == "update_plan")["parameters"]
    schema = declared["properties"]["completion_evidence"]
    registered = next(t for t in tools if t["tool_id"] == "update_plan")["input_schema"]
    assert schema == registered["properties"]["completion_evidence"]
    validator = Draft202012Validator(schema)
    ref = {"run_id": "derived", "artifact_id": "result-1"}
    assert validator.is_valid({"results": [ref]})
    assert not validator.is_valid({"bound_result": ref})
    assert not validator.is_valid({"results": [{**ref, "operation": "op", "step_id": "step"}]})
    assert "result-1" not in json.dumps(declared)


SCHEMA = {"columns": [{"name": f"column_{i}", "dtype": "float64", "missing": i} for i in range(80)],
          "rows": 4096}


def test_the_newest_result_reaches_the_model_whole(tmp_path, monkeypatch):
    repo, _, ask = setup(tmp_path, monkeypatch)
    append_result(repo, "chain", "inspect_data_schema", "schema", SCHEMA)
    received = json.loads(tool_content(ask("Which columns are there?", answered=False), "schema"))
    assert received["output"] == SCHEMA and "result_ref" not in received


def test_an_answered_result_shrinks_to_a_reference(tmp_path, monkeypatch):
    repo, _, ask = setup(tmp_path, monkeypatch)
    append_result(repo, "chain", "inspect_data_schema", "schema", SCHEMA)
    ask("Which columns are there?", answered=False)
    later = json.loads(tool_content(ask("Fit the model."), "schema"))
    assert later["result_ref"] and "column_79" not in json.dumps(later)


def test_a_whole_result_still_passes_the_egress_policy(tmp_path, monkeypatch):
    repo, _, ask = setup(tmp_path, monkeypatch)
    save_policy(tmp_path, EgressPolicy(columns={"column_7": "restricted"}))
    append_result(repo, "chain", "inspect_data_schema", "schema", SCHEMA)
    received = json.loads(tool_content(ask("Which columns are there?", answered=False), "schema"))
    restricted = next(c for c in received["output"]["columns"] if c["name"] == "column_7")
    assert restricted["values_withheld"] is True and "missing" not in restricted


def test_every_result_after_the_last_reply_is_unseen():
    messages = [{"role": "user"}, {"role": "assistant"}, {"role": "tool"}, {"role": "assistant"},
                {"role": "tool"}, {"role": "system"}, {"role": "tool"}]
    assert first_unseen_result(messages) == 4
    assert first_unseen_result([{"role": "user"}, {"role": "tool"}]) == 0

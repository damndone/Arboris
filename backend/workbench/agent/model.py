"""Stream-first model contracts for the generic agent core."""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Protocol
from urllib.parse import urlparse
from uuid import uuid4

from workbench.egress import OutcomeText, REQUEST_RESULT_REF, REQUEST_TOOL_OUT_OF_SCOPE, SUMMARY_SCOPE
from workbench.llm.client import (
    CONNECT_RETRY_DELAYS,
    LLMRequestBudgetExceeded,
    LLMToolCallArgumentsError,
    LLMUpstreamError,
    async_stream_chat_completion,
    deepseek_v4_request_config,
    is_nvidia_ultra,
    metered_output_limit,
    provider_stream_wait_s,
)
from workbench.llm.config import LLMConfig
from workbench.llm.gemini import GeminiToolContinuation, supports_tool_signatures


_TRANSIENT_UPSTREAM_STATUSES = frozenset({408, 425, 429, 500, 502, 503, 504})


def _rejected_text_fields(messages):
    """Do not demonstrate malformed structured arguments to the next generation. Keep the refusal and WAL."""
    from .request_details import latest_tool_batch

    omitted = {}
    for end, message in enumerate(messages, 1):
        if message.get("role") != "tool" or end < len(messages) and messages[end].get("role") == "tool":
            continue
        batch = latest_tool_batch(messages, end)
        if not batch:
            continue
        for index, (call, reply) in enumerate(batch[1]):
            args = call.get("arguments")
            text = reply.get("content")
            if (not isinstance(args, dict) or not isinstance(text, str) or "invalid_tool_arguments" not in text
                    or reply.get(REQUEST_RESULT_REF)):
                continue
            try:
                result = json.loads(text)
            except (ValueError, RecursionError):
                continue
            if (not isinstance(result, dict) or result.get("ok") is not False
                    or result.get("error") != "invalid_tool_arguments" or not isinstance(result.get("error_details"), list)):
                continue
            for detail in result["error_details"]:
                if (isinstance(detail, dict) and detail.get("constraint") == "type"
                        and detail.get("actual_type") == "string" and detail.get("expected_type") in ("object", "array")
                        and type(detail.get("text_breaks_at")) is int and isinstance(key := detail.get("path"), str)
                        and isinstance(args.get(key), str)):
                    omitted.setdefault((end - len(batch[1]) - 1, index), set()).add(key)
    return omitted


def _to_openai_wire_messages(
    messages: list[dict[str, Any]],
    *,
    reasoning_source: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Convert internal session messages to the OpenAI chat wire format.

    The session tree stores tool calls in the provider-neutral shape
    `{tool_call_id, tool_id, arguments(dict)}` and tool results with an extra
    `name` field. OpenAI-compatible providers require
    `{id, type, function: {name, arguments(json-string)}}` on the assistant
    message and a bare `{role, tool_call_id, content}` tool message — sending
    the internal shape kills the post-tool turn with an upstream 4xx (found in
    the v1.7 live DeepSeek smoke; the deterministic suite uses fake adapters
    and never crossed this boundary). Proposal/confirmation audit messages can
    be appended while a tool is executing; they are deferred until the
    assistant's contiguous tool-result block is complete.

    An assistant message's private reasoning is sent back only to the provider
    and model that produced it (``reasoning_source``); DeepSeek's thinking mode
    requires it on every later request that carries tools.
    """

    omitted = _rejected_text_fields(messages)

    def arguments(call, position):
        fields = call.get("arguments", {})
        skip = omitted.get(position)
        return {k: v for k, v in fields.items() if k not in skip} if skip else fields

    converted: list[dict[str, Any]] = []
    deferred: list[dict[str, Any]] = []
    pending_tool_call_ids: set[str] = set()

    def convert_message(message: dict[str, Any], index=None) -> dict[str, Any]:
        role = message.get("role")
        if role == "assistant":
            wire: dict[str, Any] = {
                "role": "assistant",
                "content": message.get("content") or "",
            }
            internal_calls = message.get("tool_calls") or []
            if internal_calls:
                wire["tool_calls"] = [
                    {
                        "id": str(call.get("tool_call_id", "")),
                        "type": "function",
                        "function": {
                            "name": str(call.get("tool_id", "")),
                            "arguments": json.dumps(
                                arguments(call, (index, offset)), ensure_ascii=False
                            ),
                        },
                    }
                    for offset, call in enumerate(internal_calls)
                ]
            reasoning = message.get("reasoning_content")
            if (reasoning_source is not None and isinstance(reasoning, str) and reasoning
                    and message.get("reasoning_source") == dict(reasoning_source)):
                wire["reasoning_content"] = reasoning
            return wire
        if role == "tool":
            return {
                "role": "tool",
                "tool_call_id": str(message.get("tool_call_id", "")),
                "content": str(message.get("content", "")),
                **{key: message[key] for key in (REQUEST_RESULT_REF, REQUEST_TOOL_OUT_OF_SCOPE) if key in message},
            }
        if role == "system" and message.get("name") == "workbench_operation_result":
            from .request_details import FitReceipt

            receipt = message.get(REQUEST_RESULT_REF)
            wire = {"role": role, "name": message["name"], "content": message.get("content", "")}
            if SUMMARY_SCOPE in message:
                wire[SUMMARY_SCOPE] = message[SUMMARY_SCOPE]
            if isinstance(receipt, FitReceipt):
                wire["content"] = json.dumps(receipt, ensure_ascii=False, separators=(",", ":"))
            elif receipt is not None:
                wire[REQUEST_RESULT_REF] = receipt
            return wire
        return dict(message)

    for index, message in enumerate(messages):
        role = message.get("role")
        if pending_tool_call_ids and role != "tool":
            deferred.append(message)
            continue

        converted.append(convert_message(message, index))
        if role == "assistant":
            pending_tool_call_ids = {
                str(call.get("tool_call_id", ""))
                for call in (message.get("tool_calls") or [])
                if call.get("tool_call_id")
            }
        elif role == "tool" and pending_tool_call_ids:
            pending_tool_call_ids.discard(str(message.get("tool_call_id", "")))
            if not pending_tool_call_ids:
                converted.extend(convert_message(item) for item in deferred)
                deferred.clear()

    if deferred:
        converted.extend(convert_message(item) for item in deferred)
    return converted


def _to_openai_tool_descriptors(
    tools: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Convert provider-neutral Workbench tools to OpenAI function tools."""

    converted: list[dict[str, Any]] = []
    for tool in tools:
        if "tool_id" not in tool:
            converted.append(dict(tool))
            continue
        converted.append(
            {
                "type": "function",
                "function": {
                    "name": str(tool["tool_id"]),
                    "parameters": dict(tool.get("input_schema") or {}),
                    **(
                        {"description": str(tool["description"])}
                        if tool.get("description")
                        else {}
                    ),
                },
            }
        )
    return converted


@dataclass(slots=True, repr=False)
class StreamProgress:
    """One dispatch's volatile local preview and authoritative late receipt."""

    timed_out: bool = False
    receipt_window_s: float = 0.0
    thought: str = ""
    tool: str = ""
    receipt: dict[str, Any] | None = None

    def preview(self) -> dict[str, str]:
        return {k: v for k, v in (("reasoning", self.thought), ("preparing", self.tool)) if v}


@dataclass(frozen=True)
class ModelRequest:
    request_id: str = field(default_factory=lambda: uuid4().hex)
    messages: list[dict[str, Any]] = field(default_factory=list)
    tools: list[dict[str, Any]] = field(default_factory=list)
    response_schema: dict[str, Any] | None = None
    model_config: Mapping[str, Any] = field(default_factory=dict)
    abort_event: Any | None = None
    turn_key: str | None = None
    check_request_budget: Callable[[], None] | None = field(default=None, repr=False, compare=False)
    on_request_start: Callable[[], None] | None = field(default=None, repr=False, compare=False)
    expanded_tool_schemas: frozenset[str] = frozenset()
    full_workflow_protocol: bool = False
    progress: StreamProgress = field(default_factory=StreamProgress, repr=False, compare=False)
    remaining_budget_s: Callable[[], float | None] | None = field(default=None, repr=False, compare=False)


@dataclass(frozen=True)
class GeminiToolRequest(ModelRequest):
    continuation: GeminiToolContinuation | None = field(default=None, repr=False, compare=False)


_active_tool_continuation = ContextVar("agent_tool_continuation", default=None)


@contextmanager
def tool_continuation_scope(adapter, *, owner, repository, session, command, ordinary):
    """Share private tool metadata only within recursive steps of one live Core command."""
    current = _active_tool_continuation.get()
    eligible = (ordinary and command and type(adapter) is OpenAICompatibleModelAdapter
                and supports_tool_signatures(adapter.config))
    if current is not None and current[0][0] is owner:
        same_scope = current[0] == (owner, repository, session, command, adapter)
        if eligible and same_scope and current[1].config is adapter.config:
            yield current[1]
            return
        current[1].clear()
    if not eligible:
        yield None
        return
    identity = (owner, repository, session, command, adapter)
    continuation = GeminiToolContinuation(adapter.config)
    token = _active_tool_continuation.set((identity, continuation))
    try:
        yield continuation
    finally:
        continuation.clear()
        _active_tool_continuation.reset(token)


def provider_request_parts(request: ModelRequest, *, reasoning_source):
    """Build the wire inputs that the provider client's egress check receives."""
    from .progressive import publish_workflow_forms
    from .request_details import DETAIL_TOOL

    messages, tools = request.messages, request.tools
    if any(tool.get("tool_id") == DETAIL_TOOL for tool in tools):
        messages, tools = publish_workflow_forms(messages, tools)
    return _to_openai_wire_messages(messages, reasoning_source=reasoning_source), _to_openai_tool_descriptors(tools)


def _projection_identity(request):
    """Bind the measurement to nested arguments, provider metadata and declaration order."""
    texts, receipts = [], []

    def structure(rows, fields):
        result = []
        for index, row in enumerate(rows):
            item = row
            for key in fields:
                value = row.get(key)
                if type(value) is str:
                    texts.append((index, key, value))
                    if item is row:
                        item = dict(row)
                    item[key] = None
                elif isinstance(value, OutcomeText):
                    receipts.append((index, key, tuple(getattr(value, field, None) for field in OutcomeText.__slots__)))
            result.append(item)
        return result

    messages = structure(request.messages, ("content", "reasoning_content"))
    tools = structure(request.tools, ("description",))
    visible = json.dumps((messages, tools, receipts), ensure_ascii=False, separators=(",", ":"))
    tags = tuple((id(m), id(m.get("content")), id(m.get(REQUEST_RESULT_REF))) for m in request.messages)
    return hashlib.sha256(visible.encode()).digest(), tags, tuple(texts)


@dataclass(frozen=True, slots=True, repr=False)
class _MeasuredInput:
    request_id: str
    identity: tuple
    source: dict[str, Any]
    messages: list[dict]
    tools: list[dict]
    tokens: int

    def matches(self, request, source):
        return (type(request) is ModelRequest and self.source == source and self.request_id == request.request_id
                and self.identity == _projection_identity(request))


def _measure_text(request, source, *, reuse=False):
    from .compaction import estimate_text_tokens

    if isinstance(request, GeminiToolRequest) or any(m.get("attachment_image") for m in request.messages):
        return None
    messages, tools = provider_request_parts(request, reasoning_source=source)
    wire = {"messages": messages, **({"tools": tools} if tools else {})}
    tokens = estimate_text_tokens(json.dumps(wire, ensure_ascii=False)) + 4 * len(messages)
    return _MeasuredInput(request.request_id, _projection_identity(request), source, messages, tools, tokens) if reuse else tokens


@dataclass(frozen=True)
class ModelStreamEvent:
    type: str
    request_id: str
    delta: str = ""
    tool_call: dict[str, Any] | None = None
    finish_reason: str | None = None
    provider_request_id: str | None = None
    usage: dict[str, Any] | None = None
    error: str | None = None
    reasoning_source: dict[str, Any] | None = None

    @classmethod
    def text_delta(cls, request_id: str, delta: str) -> "ModelStreamEvent":
        return cls(type="text_delta", request_id=request_id, delta=delta)

    @classmethod
    def tool_call_delta(
        cls, request_id: str, tool_call: dict[str, Any]
    ) -> "ModelStreamEvent":
        return cls(type="tool_call_delta", request_id=request_id, tool_call=tool_call)

    @classmethod
    def reasoning(cls, request_id: str, text: str, source: dict[str, Any]) -> "ModelStreamEvent":
        """The provider's private reasoning for this response; never user-visible."""

        return cls(type="reasoning", request_id=request_id, delta=text, reasoning_source=source)

    @classmethod
    def done(cls, request_id: str, finish_reason: str = "stop") -> "ModelStreamEvent":
        return cls(type="done", request_id=request_id, finish_reason=finish_reason)

    @classmethod
    def from_error(cls, request_id: str, message: str) -> "ModelStreamEvent":
        return cls(type="error", request_id=request_id, error=message)

    @classmethod
    def retrying(cls, request_id: str, message: str) -> "ModelStreamEvent":
        """The provider failed before any output; the adapter tries again."""

        return cls(type="retry", request_id=request_id, error=message)


_RECEIPT_GRACE_S = 30.0


async def _collect_receipt(stream, pending, progress: StreamProgress):
    """Finish just the already dispatched request. No output can reach the tool loop."""
    try:
        async with asyncio.timeout(progress.receipt_window_s):
            item = await pending
            while item.get("type") != "done":
                item = await anext(stream)
            progress.receipt = item
    except (TimeoutError, StopAsyncIteration, LLMUpstreamError, LLMToolCallArgumentsError):
        return


async def _next_stream_item_or_signal(
    stream: AsyncIterator[dict[str, Any]],
    abort_event: Any | None,
    timeout_s: float,
    metering: StreamProgress | None = None,
) -> tuple[str, dict[str, Any] | None]:
    """Wait for provider progress, cancellation, or the idle boundary."""

    next_item = asyncio.create_task(stream.__anext__())
    abort_waiter = (
        asyncio.create_task(abort_event.wait())
        if abort_event is not None
        else None
    )
    try:
        waiters = {next_item}
        if abort_waiter is not None:
            waiters.add(abort_waiter)
        completed, _ = await asyncio.wait(
            waiters,
            timeout=timeout_s,
            return_when=asyncio.FIRST_COMPLETED,
        )
        if not completed or abort_waiter in completed:
            if metering is not None and metering.timed_out:
                await _collect_receipt(stream, next_item, metering)
            return ("timeout" if not completed else "aborted"), None
        try:
            return "item", next_item.result()
        except StopAsyncIteration:
            return "eof", None
    except asyncio.CancelledError:
        if metering is not None and metering.timed_out and not next_item.cancelled() and metering.receipt is None:
            await _collect_receipt(stream, next_item, metering)
        raise
    finally:
        if not next_item.done():
            next_item.cancel()
        await asyncio.gather(next_item, return_exceptions=True)
        if abort_waiter is not None:
            if not abort_waiter.done():
                abort_waiter.cancel()
            await asyncio.gather(abort_waiter, return_exceptions=True)


async def _wait_or_abort(seconds: float, abort_event: Any | None) -> bool:
    """Wait, unless the person stops the turn first; True when stopped."""

    if abort_event is None:
        await asyncio.sleep(seconds)
        return False
    try:
        await asyncio.wait_for(abort_event.wait(), timeout=seconds)
    except asyncio.TimeoutError:
        return False
    return True


def _error_label(exc: LLMUpstreamError) -> str:
    label = type(exc).__name__
    if exc.upstream_status is not None:
        label += f":upstream_{exc.upstream_status}"
    if getattr(exc, "context_overflow", False):
        label += ":context_overflow"
    return label


class ModelAdapter(Protocol):
    """Provider adapter boundary consumed by AgentCore."""

    def stream(self, request: ModelRequest) -> AsyncIterator[ModelStreamEvent]:
        """Yield normalized deltas, tool calls, completion, or an error."""


class OpenAICompatibleModelAdapter:
    """Adapt OpenAI-compatible public SSE to the normalized stream contract."""

    defer_request_start = True

    retry_delays_s: tuple[float, ...] = CONNECT_RETRY_DELAYS
    stall_retry_delays_s: tuple[float, ...] = (5.0, 15.0)

    def __init__(self, config: LLMConfig, *, idle_timeout_s: float | None = None) -> None:
        self.config = config
        if idle_timeout_s is None:
            idle_timeout_s = provider_stream_wait_s(config, default_s=90.0)
        if idle_timeout_s <= 0:
            raise ValueError("idle_timeout_s must be positive")
        self.idle_timeout_s = float(idle_timeout_s)
        self._stall_retries: dict[str, int] = {}

    def _take_stall_retry(self, request: ModelRequest) -> float | None:
        """The wait before the next fresh request after a stall, while this turn has one left."""

        key = request.turn_key or request.request_id
        used = self._stall_retries.get(key, 0)
        if used >= len(self.stall_retry_delays_s):
            return None
        if len(self._stall_retries) > 64:
            self._stall_retries.pop(next(iter(self._stall_retries)))
        self._stall_retries[key] = used + 1
        return self.stall_retry_delays_s[used]

    @property
    def request_wait_s(self) -> float:
        return provider_stream_wait_s(self.config, default_s=self.idle_timeout_s)

    def reasoning_source(self) -> dict[str, Any]:
        """Which provider and model private reasoning belongs to; it is sent to no other."""

        return {"provider_id": self.config.provider_id, "base_url": self.config.base_url, "model": self.config.model}

    def estimated_input_tokens(self, request: ModelRequest) -> int | None:
        """Estimate the adapter's projected text input before the egress/send boundary."""
        return _measure_text(request, self.reasoning_source())

    def prepare_text_input(self, request: ModelRequest):
        """Return the measured projection for this dispatch, ahead of the normal egress checks."""
        if (getattr(self.stream, "__func__", None) is OpenAICompatibleModelAdapter.stream
                and getattr(self.estimated_input_tokens, "__func__", None) is OpenAICompatibleModelAdapter.estimated_input_tokens):
            return _measure_text(request, self.reasoning_source(), reuse=True)
        return None

    def supports_named_tool_choice(self) -> bool:
        """Return whether this provider accepts a named ``tool_choice``.

        DeepSeek V4 thinking models reject the field. The official NVIDIA
        Ultra route compiles named tools into a grammar that rejects schema
        constraints such as ``not``. Both routes accept tool declarations in
        automatic mode, so the planner can still publish the single typed tool.
        """

        if is_nvidia_ultra(self.config):
            return False
        provider = self.config.provider_name.casefold()
        host = (urlparse(self.config.base_url).hostname or "").casefold()
        model = self.config.model.casefold()
        is_deepseek = "deepseek" in provider or host == "api.deepseek.com"
        return not (is_deepseek and model.startswith("deepseek-v4"))

    def planning_request_config(self) -> dict[str, Any]:
        """Return a bounded provider-specific config for typed planning.

        DeepSeek V4 enables high-effort thinking by default. Notebook planning
        already supplies bounded evidence and requires a typed tool call, so a
        non-thinking request avoids spending several minutes on private
        reasoning that cannot be shown or used as evidence. The generic
        adapter leaves other providers unchanged.
        """

        return deepseek_v4_request_config(self.config)

    async def stream(self, request: ModelRequest, *, measured=None) -> AsyncIterator[ModelStreamEvent]:
        abort_event = request.abort_event
        if abort_event is not None and abort_event.is_set():
            yield ModelStreamEvent.from_error(request.request_id, "aborted")
            return
        metering = request.progress if self.config.requires_stream_usage else None
        if metering is not None:
            metering.receipt_window_s = min(_RECEIPT_GRACE_S, self.config.timeout_s)
        source = self.reasoning_source()
        if measured is not None and measured.matches(request, source):
            wire_messages, wire_tools = measured.messages, measured.tools
        else:
            wire_messages, wire_tools = provider_request_parts(request, reasoning_source=source)
        attempt_budget = 1 + len(self.retry_delays_s)
        attempt = -1
        stall_wait: float | None = None
        while attempt + 1 < attempt_budget or stall_wait is not None:
            if stall_wait is not None:
                if await _wait_or_abort(stall_wait, abort_event):
                    yield ModelStreamEvent.from_error(request.request_id, "aborted")
                    return
                stall_wait = None
            else:
                attempt += 1
                if attempt:
                    await asyncio.sleep(self.retry_delays_s[attempt - 1])
                    if abort_event is not None and abort_event.is_set():
                        yield ModelStreamEvent.from_error(request.request_id, "aborted")
                        return
            request.progress.thought = request.progress.tool = ""
            reported_activity = False
            public_progress = False
            meaningful_deadline = (asyncio.get_running_loop().time() + self.idle_timeout_s
                                   if is_nvidia_ultra(self.config) else None)
            reasoning_parts: list[str] = []
            stream = None
            try:
                if request.check_request_budget is not None:
                    request.check_request_budget()
                controls = request.model_config
                if metering is not None and request.remaining_budget_s is not None:
                    controls = {**controls, "metered_output_limit": metered_output_limit(request.remaining_budget_s())}
                request_config = {"model_config": controls} if controls else {}
                if request.check_request_budget is not None or request.on_request_start is not None:
                    request_config.update(check_request_budget=request.check_request_budget,
                                          on_request_start=request.on_request_start)
                if isinstance(request, GeminiToolRequest):
                    request_config["tool_continuation"] = request.continuation
                stream = async_stream_chat_completion(
                    wire_messages,
                    self.config,
                    tools=wire_tools if request.tools else None,
                    **request_config,
                )
                while True:
                    remaining = (max(0.0, meaningful_deadline - asyncio.get_running_loop().time())
                                 if meaningful_deadline is not None else self.idle_timeout_s)
                    if meaningful_deadline is not None and remaining <= 0:
                        signal, item = "timeout", None
                    else:
                        signal, item = await _next_stream_item_or_signal(stream, abort_event, remaining, metering)
                    if signal == "timeout":
                        if metering is None and not public_progress and (wait := self._take_stall_retry(request)) is not None:
                            yield ModelStreamEvent.retrying(request.request_id, "provider_no_progress")
                            stall_wait = wait
                            break
                        yield ModelStreamEvent.from_error(
                            request.request_id, "provider_no_progress"
                        )
                        return
                    if signal == "aborted":
                        yield ModelStreamEvent.from_error(request.request_id, "aborted")
                        return
                    if signal == "eof":
                        break
                    if abort_event is not None and abort_event.is_set():
                        yield ModelStreamEvent.from_error(request.request_id, "aborted")
                        return
                    event_type = item.get("type")
                    if meaningful_deadline is not None and (
                        event_type == "text_delta" and isinstance(item.get("delta"), str) and item["delta"].strip()
                        or event_type == "tool_call"
                        or event_type == "provider_activity" and (
                            item.get("meaningful") is True
                            or isinstance(item.get("reasoning"), str) and item["reasoning"].strip()
                        )
                    ):
                        meaningful_deadline = asyncio.get_running_loop().time() + self.idle_timeout_s
                    if event_type == "text_delta":
                        delta = item.get("delta")
                        if isinstance(delta, str) and delta:
                            public_progress = True
                            yield ModelStreamEvent.text_delta(request.request_id, delta)
                    elif event_type == "tool_call":
                        tool_call = item.get("tool_call")
                        if isinstance(tool_call, dict):
                            public_progress = True
                            yield ModelStreamEvent.tool_call_delta(request.request_id, tool_call)
                    elif event_type == "provider_activity":
                        if not reported_activity and (item.get("meaningful") is True
                                or isinstance(item.get("reasoning"), str) and item["reasoning"].strip()):
                            yield ModelStreamEvent(type="activity", request_id=request.request_id)
                            reported_activity = True
                        if item.get("public") is True:
                            public_progress = True
                        if isinstance(item.get("reasoning"), str):
                            reasoning_parts.append(item["reasoning"])
                            request.progress.thought = (request.progress.thought + item["reasoning"])[-2048:]
                        tool = item.get("tool_id")
                        if tool and any(t.get("tool_id") == tool for t in request.tools):
                            request.progress.tool = tool
                    elif event_type == "done":
                        finish_reason = item.get("finish_reason")
                        if reasoning_parts:
                            yield ModelStreamEvent.reasoning(request.request_id, "".join(reasoning_parts), source)
                        yield ModelStreamEvent(
                            type="done",
                            request_id=request.request_id,
                            finish_reason=finish_reason if isinstance(finish_reason, str) else "stop",
                            provider_request_id=item.get("provider_request_id"),
                            usage=item.get("usage"),
                        )
                        return
                if stall_wait is not None:
                    continue
                raise LLMUpstreamError("LLM provider ended the stream without a completion")
            except LLMRequestBudgetExceeded:
                raise
            except LLMToolCallArgumentsError:
                yield ModelStreamEvent.from_error(
                    request.request_id, "provider_tool_arguments_invalid"
                )
                return
            except LLMUpstreamError as exc:
                if (
                    attempt + 1 < attempt_budget
                    and (exc.retryable or exc.upstream_status is not None or metering is None and not exc.transport_failure)
                    and not public_progress
                    and (
                        exc.upstream_status is None
                        or exc.upstream_status in _TRANSIENT_UPSTREAM_STATUSES
                    )
                ):
                    yield ModelStreamEvent.retrying(request.request_id, _error_label(exc))
                    continue
                yield ModelStreamEvent.from_error(request.request_id, _error_label(exc))
                return
            except Exception as exc:
                yield ModelStreamEvent.from_error(request.request_id, type(exc).__name__)
                return
            finally:
                request.progress.thought = request.progress.tool = ""
                if stream is not None:
                    await stream.aclose()


class CancellableOpenAICompatibleModelAdapter(OpenAICompatibleModelAdapter):
    """Backward-compatible name for the shared async streaming adapter."""

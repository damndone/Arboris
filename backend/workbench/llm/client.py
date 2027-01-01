"""HTTP transport and guarded requests for configured language model providers."""
from __future__ import annotations

import asyncio
import json
import os
import re
import ssl
from io import StringIO
from collections.abc import AsyncIterator, Mapping
from typing import Any, Callable
from urllib.parse import urlparse

import httpx

from ..canonical import load_request_json
from ..egress import EgressPolicyError, guard_outgoing_messages
from . import anthropic
from .gemini import ScopedToolContinuation, collect_signature
from .config import LLMConfig
from .provider_store import REASONING_EFFORTS, default_efforts, default_named_choice, takes_reasoning_effort

# Test seam: monkeypatch to inject httpx.MockTransport-backed clients.
_client_factory: Callable[[LLMConfig], httpx.Client] = lambda config: httpx.Client(
    timeout=config.timeout_s
)
_async_client_factory: Callable[[LLMConfig], httpx.AsyncClient] = (
    lambda config: httpx.AsyncClient(timeout=config.timeout_s)
)

_product_async_client_factory = _async_client_factory


CONNECT_RETRY_DELAYS = (1.0, 3.0)


class ConnectionTrace:
    """Accept only a complete, direct TCP/TLS failure tied to this exact exception."""

    def __init__(self):
        self.events = []
        self.failure = None

    async def __call__(self, name, info):
        if len(self.events) < 5:
            self.events.append(name)
            self.failure = info.get("exception")

    def failed_phase(self, exc):
        if not isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout)) or self.failure is None:
            return None
        if exc is not self.failure and exc.__cause__ is not self.failure:
            return None
        if self.events == ["connection.connect_tcp.started", "connection.connect_tcp.failed"]:
            return "connect_tcp"
        if self.events == ["connection.connect_tcp.started", "connection.connect_tcp.complete",
                           "connection.start_tls.started", "connection.start_tls.failed"]:
            return "start_tls"
        return None

    def retryable(self, exc):
        if not self.failed_phase(exc):
            return False
        for _ in range(8):
            if isinstance(exc, ssl.SSLCertVerificationError):
                return False
            exc = exc.__cause__ or exc.__context__
            if exc is None:
                return True
        return False


class LLMRequestBudgetExceeded(RuntimeError):
    """The Core cannot admit a new request within its existing turn budget."""

    def __init__(self, *, remaining_s: float, required_s: float, timeout_s: float,
                 configured_wait_s: float | None = None) -> None:
        super().__init__("provider_request_budget")
        self.details = {"remaining_s": remaining_s, "required_s": required_s, "timeout_s": timeout_s,
                        "configured_wait_s": required_s if configured_wait_s is None else configured_wait_s}
        self.request_started = False


async def _start_agent_request(request: httpx.Request) -> None:
    """Check, then checkpoint an actual send; no budget or authority lives here.

    The evaluation recorder invokes this after its queue, before reserving usage.
    Ordinary HTTP clients invoke it as their final request hook before transport.
    """
    check = request.extensions.get("workbench_check_request_budget")
    if check is not None:
        check()
    start = request.extensions.get("workbench_request_start")
    if start is not None:
        start()


async def _agent_request_hook(request: httpx.Request) -> None:
    if request.extensions.get("workbench_transport_starts_request"):
        # The recorder owns a queue inside its transport. Only its post-queue
        # boundary can checkpoint the send; this hook is a read-only precheck.
        check = request.extensions.get("workbench_check_request_budget")
        if check is not None:
            check()
    else:
        await _start_agent_request(request)


class LLMNotConfiguredError(Exception):
    """Raised when base_url/api_key/model are not all set."""


class LLMUpstreamError(Exception):
    """Provider returned non-2xx, failed in transport, or sent a bad body."""

    def __init__(
        self,
        message: str,
        upstream_status: int | None = None,
        *,
        retryable: bool = False,
        context_overflow: bool = False,
    ) -> None:
        super().__init__(message)
        self.upstream_status = upstream_status
        self.retryable = retryable
        # The provider said the request is longer than the model accepts; the
        # Agent compacts its conversation and tries once more.
        self.context_overflow = context_overflow

    @property
    def model_error_details(self) -> dict[str, Any]:
        reason = {404: "model_unavailable", 410: "model_retired"}.get(self.upstream_status)
        return {"upstream_status": self.upstream_status, **({"reason": reason} if reason else {})}

    @property
    def read_timeout(self) -> bool:
        return isinstance(self.__cause__, (httpx.ReadTimeout, TimeoutError))

    @property
    def transport_failure(self) -> bool:
        return isinstance(self.__cause__, (httpx.TransportError, TimeoutError))


# How OpenAI-compatible providers word a request that exceeds the model's
# context ("maximum context length is 65536 tokens", "context_length_exceeded",
# "prompt is too long", "超过最大长度"). Only the classification is kept.
_CONTEXT_OVERFLOW = re.compile(
    r"context[ _-]?(?:length|window)|maximum (?:context|prompt)|too many tokens|prompt is too long"
    r"|exceeds? (?:the )?(?:model'?s? )?(?:maximum|max|context|token)|上下文|超过最大长度",
    re.IGNORECASE,
)


def is_context_overflow(status: int, body: bytes) -> bool:
    return status in {400, 413, 422} and bool(_CONTEXT_OVERFLOW.search(body[:4000].decode("utf-8", "replace")))


class LLMToolCallArgumentsError(LLMUpstreamError):
    """Provider completed a tool call whose arguments are not a JSON object."""


def is_deepseek_v4(config: LLMConfig) -> bool:
    """Whether the configured model is DeepSeek V4, by its id, also behind a gateway.

    Gateways prefix a vendor (Magpie/WorkBuddy: ``workbuddy-ai/deepseek-v4.1-flash``)
    and run on other hosts, so neither the provider name nor the host identifies it.
    """

    return takes_reasoning_effort(config.model)


def deepseek_v4_request_config(config: LLMConfig) -> dict[str, Any]:
    """Return bounded, provider-owned controls for DeepSeek V4 requests.

    DeepSeek V4 enables high-effort private reasoning by default. Workbench's
    typed Notebook planner and evidence-bound Report writer both need bounded
    public responses, so they share this adapter policy instead of each caller
    guessing provider controls independently. No thinking is stated only as
    ``thinking: disabled``: the Magpie/WorkBuddy gateway thinks whenever
    ``reasoning_effort`` is present, whatever its value, even beside
    ``thinking: disabled`` (probe 2026-10-22).
    """

    # "deepseek-flash" is the V4.1 Flash alias this Workbench is configured with;
    # matching only "deepseek-v4*" left planner, report writer and conversation
    # summaries in default high-effort thinking with a bounded output.
    if is_deepseek_v4(config):
        return {"thinking": {"type": "disabled"}, "max_tokens": 8192}
    return {}


# A streaming provider sends bytes continuously (tokens, reasoning or
# keep-alives). Seen live: DeepSeek connections that went silent for the whole
# 60 s timeout before failing, so each retry cost a minute. Silence this long
# means the connection is dead; give up and let the adapter retry.
STREAM_SILENCE_S = 30.0


def is_nvidia_ultra(config: LLMConfig) -> bool:
    """The exact official Ultra route with provider-specific controls."""
    return (config.base_url.rstrip("/") == "https://integrate.api.nvidia.com/v1"
            and config.model == "nvidia/nemotron-3-ultra-550b-a55b")


def accepts_named_choice(config: LLMConfig) -> bool:
    return (config.supports_named_tool_choice is not False
            and default_named_choice(config.model))


def provider_stream_wait_s(config: LLMConfig, *, default_s: float) -> float:
    """Honor NVIDIA's configured queue wait at both streaming boundaries."""
    if urlparse(config.base_url).hostname == "integrate.api.nvidia.com":
        return config.timeout_s
    return default_s


def _stream_timeout(config: LLMConfig) -> httpx.Timeout:
    # Only silence after the connection is up is shortened: connecting can
    # legitimately be slow (a TLS handshake took 10-14 s in the same session).
    # NVIDIA's free hosted models may queue before sending any response headers
    # or tokens. Honor that provider's configured wait instead of silently
    # replacing it with the short silence limit used by the other providers.
    read = provider_stream_wait_s(config, default_s=min(config.timeout_s, STREAM_SILENCE_S))
    return httpx.Timeout(config.timeout_s, read=read)


def _positive_int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


def reported_capabilities(raw_model: Mapping[str, Any]) -> dict[str, Any]:
    """What a model list says about a model, when it says it (Magpie/WorkBuddy, OpenRouter-style
    fields): its context window, the thinking efforts it accepts, and image input. A field the
    provider does not report is left out, so nothing is guessed."""

    found: dict[str, Any] = {}
    name = raw_model.get("display_name") or raw_model.get("name")
    if isinstance(name, str) and name.strip():
        found["display_name"] = name.strip()
    capabilities = raw_model.get("capabilities")
    capabilities = capabilities if isinstance(capabilities, Mapping) else {}
    for source, target in (("image_input", "supports_vision"), ("named_tool_choice", "supports_named_tool_choice")):
        value = capabilities.get(source)
        flag = value.get("supported") if isinstance(value, Mapping) else raw_model.get(target)
        if type(flag) is bool:
            found[target] = flag
    window = next((_positive_int(raw_model.get(key)) for key in ("context_length", "context_window", "max_input_tokens")
                   if _positive_int(raw_model.get(key))), None)
    if window:
        found["context_window_tokens"] = window
    levels = raw_model.get("reasoning_levels")
    if not isinstance(levels, list):
        supported = raw_model.get("supported_reasoning_levels")
        levels = [item.get("effort") for item in supported if isinstance(item, Mapping)] if isinstance(supported, list) else None
    effort = capabilities.get("effort")
    if not isinstance(levels, list) and isinstance(effort, Mapping):
        levels = [k for k, v in effort.items() if isinstance(v, Mapping) and v.get("supported") is True
                  and effort.get("supported") is not False]
    if isinstance(levels, list):
        found["reasoning_efforts"] = [level for level in REASONING_EFFORTS if level in levels]
    elif raw_model.get("reasoning") is False:
        found["reasoning_efforts"] = []
    modalities = raw_model.get("modalities")
    architecture = raw_model.get("architecture")
    inputs = modalities.get("input") if isinstance(modalities, Mapping) else raw_model.get("input_modalities")
    if inputs is None and isinstance(architecture, Mapping):
        inputs = architecture.get("input_modalities")
    if isinstance(inputs, list):
        found["supports_vision"] = "image" in inputs and found.get("supports_vision", True)
    return found


def _headers(config):
    if config.messages_api:
        return {"x-api-key": config.api_key, "anthropic-version": "2023-06-01"}
    return {"Authorization": f"Bearer {config.api_key}"}


def _endpoint(config):
    return config.base_url.rstrip("/") + ("/messages" if config.messages_api else "/chat/completions")


def _wire_payload(payload, config, continuation=None):
    if not config.messages_api:
        return payload
    try:
        return anthropic.request(payload, config, continuation)
    except (LookupError, ValueError, TypeError, AttributeError, RecursionError) as exc:
        raise LLMUpstreamError("Invalid Messages request") from exc


def fetch_models(config: LLMConfig) -> list[dict[str, Any]]:
    """GET {base_url}/models and return the provider's model summaries."""
    if not config.base_url.strip() or not config.api_key.strip():
        raise LLMNotConfiguredError("Provider base URL and API key are required to fetch models.")
    try:
        with _client_factory(config) as client:
            response = client.get(
                f"{config.base_url.rstrip('/')}/models",
                headers=_headers(config),
                timeout=config.timeout_s,
            )
    except httpx.TransportError as exc:
        raise LLMUpstreamError(
            f"LLM provider request failed: {type(exc).__name__}",
            retryable=True,
        ) from exc
    except (httpx.HTTPError, ValueError) as exc:
        raise LLMUpstreamError(
            f"LLM provider request failed: {type(exc).__name__}"
        ) from exc

    if response.status_code < 200 or response.status_code >= 300:
        raise LLMUpstreamError(
            "LLM provider returned an error: "
            f"{response.status_code}",
            upstream_status=response.status_code,
        )

    try:
        payload = response.json()
        raw_models = payload["data"]
        if not isinstance(raw_models, list):
            raise TypeError
        models: list[dict[str, Any]] = []
        model_ids: set[str] = set()
        for raw_model in raw_models:
            if not isinstance(raw_model, dict):
                raise TypeError
            model_id = raw_model["id"]
            owned_by = raw_model.get("owned_by", "")
            if not isinstance(model_id, str) or not model_id.strip():
                raise TypeError
            if model_id in model_ids:
                raise TypeError
            if not isinstance(owned_by, str):
                raise TypeError
            model_ids.add(model_id)
            models.append({"id": model_id, "owned_by": owned_by, **reported_capabilities(raw_model)})
    except (ValueError, KeyError, TypeError) as exc:
        raise LLMUpstreamError(
            "LLM provider returned an unexpected models response shape"
        ) from exc
    return models


def chat_completion(
    messages: list[dict[str, Any]],
    config: LLMConfig,
    *,
    tools: list[dict[str, Any]] | None = None,
    model_config: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """POST Chat Completions and normalize text plus optional tool calls."""
    if not config.is_configured():
        raise LLMNotConfiguredError(config.configuration_error_message())
    request_payload = _chat_request_payload(messages, config, tools, model_config=model_config)
    try:
        with _client_factory(config) as client:
            response = client.post(
                _endpoint(config),
                headers={**_headers(config), "Content-Type": "application/json"},
                json=_wire_payload(request_payload, config),
                timeout=config.timeout_s,
            )
    except httpx.TransportError as exc:
        raise LLMUpstreamError(
            f"LLM provider request failed: {type(exc).__name__}",
            retryable=True,
        ) from exc
    except (httpx.HTTPError, ValueError) as exc:
        raise LLMUpstreamError(f"LLM provider request failed: {type(exc).__name__}") from exc

    return _normalize_chat_completion_response(response, config)


async def async_chat_completion(
    messages: list[dict[str, Any]],
    config: LLMConfig,
    *,
    tools: list[dict[str, Any]] | None = None,
    model_config: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Cancellable async variant used by long-running Agent workflows."""

    if not config.is_configured():
        raise LLMNotConfiguredError(config.configuration_error_message())
    request_payload = _chat_request_payload(messages, config, tools, model_config=model_config)
    try:
        async with _async_client_factory(config) as client:
            response = await client.post(
                _endpoint(config),
                headers={**_headers(config), "Content-Type": "application/json"},
                json=_wire_payload(request_payload, config),
                timeout=config.timeout_s,
            )
    except httpx.TransportError as exc:
        raise LLMUpstreamError(
            f"LLM provider request failed: {type(exc).__name__}",
            retryable=True,
        ) from exc
    except (httpx.HTTPError, ValueError) as exc:
        raise LLMUpstreamError(f"LLM provider request failed: {type(exc).__name__}") from exc

    return _normalize_chat_completion_response(response, config)


def metered_output_limit(remaining_s: float | None) -> int:
    """Plan bounded output in 16-second blocks at 32 tokens/s. Only the provider can report actual usage."""
    if remaining_s is None:
        return 16384
    seconds = min(1024, max(0, remaining_s))
    return max(1, 32 * (int(seconds) // 16 * 16 if seconds >= 16 else int(seconds)))


def valid_token_usage(usage: Any) -> bool:
    return isinstance(usage, dict) and all(type(usage.get(k)) is int and usage[k] >= 0
                                           for k in ("prompt_tokens", "completion_tokens"))


async def async_stream_chat_completion(
    messages: list[dict[str, Any]],
    config: LLMConfig,
    *,
    tools: list[dict[str, Any]] | None = None,
    model_config: Mapping[str, Any] | None = None,
    tool_continuation: ScopedToolContinuation | None = None,
    check_request_budget: Callable[[], None] | None = None,
    on_request_start: Callable[[], None] | None = None,
    accept_text_json: bool = False,
) -> AsyncIterator[dict[str, Any]]:
    """Yield normalized public Chat Completions SSE events.

    The public ``content`` stream is deliberately distinct from any
    provider-specific hidden reasoning fields. Workbench records only text
    placed in the normal assistant response channel and complete typed tool
    calls required by the Agent contract.
    """

    if not config.is_configured():
        raise LLMNotConfiguredError(config.configuration_error_message())
    client_factory = _async_client_factory
    if tool_continuation is not None:
        if tool_continuation.config is not config or client_factory is not _product_async_client_factory:
            tool_continuation.clear()
            tool_continuation = None
        elif not config.messages_api:
            messages = tool_continuation.project(messages)
    remaining_signature_bytes = (tool_continuation.max_signature_bytes - tool_continuation.signature_bytes
                                 if tool_continuation is not None else 0)
    from ..research_actions import bind_visible_columns, column_scope

    with column_scope() as visible:
        request_payload = _chat_request_payload(messages, config, tools, model_config=model_config, stream=True)
    native = anthropic.Stream() if config.messages_api else None
    tool_fragments: dict[int, dict[str, Any]] = {}
    model = config.model
    finish_reason: str | None = None
    metered = config.requires_stream_usage
    completed_usage: dict[str, Any] | None = None
    incomplete_receipt = False
    provider_request_id: str | None = None
    tail_deadline: float | None = None
    tail_lines = 0
    response = None
    trace = ConnectionTrace()
    try:
        async with client_factory(config) as client:
            client.event_hooks["request"].append(_agent_request_hook)
            if check_request_budget is not None:
                check_request_budget()
            async with client.stream(
                "POST",
                _endpoint(config),
                headers={**_headers(config), "Content-Type": "application/json"},
                json=_wire_payload(request_payload, config, tool_continuation),
                timeout=_stream_timeout(config),
                extensions={
                    "workbench_check_request_budget": check_request_budget,
                    "workbench_request_start": on_request_start,
                    "trace": trace,
                },
            ) as response:
                if response.status_code < 200 or response.status_code >= 300:
                    body = await response.aread() if response.status_code in {400, 413, 422} else b""
                    raise LLMUpstreamError(
                        "LLM provider returned an error: "
                        f"{response.status_code}",
                        upstream_status=response.status_code,
                        context_overflow=is_context_overflow(response.status_code, body),
                    )
                from ..agent.prefetch_design import acknowledge_design_delivery
                acknowledge_design_delivery(request_payload["messages"])
                if (accept_text_json and not tools and tool_continuation is None
                        and response.headers.get("content-type", "").partition(";")[0].strip().lower() == "application/json"):
                    await response.aread()
                    reply = _normalize_chat_completion_response(response, config, text_only=True)
                    if reply.get("tool_calls") or not reply["text"]:
                        raise LLMUpstreamError("Expected a text response")
                    if metered and not valid_token_usage(reply.get("usage")):
                        raise LLMUpstreamError("Response ended without valid token usage")
                    yield {"type": "text_delta", "delta": reply.pop("text")}
                    yield {"type": "done", "finish_reason": "stop", **reply}
                    return
                lines = response.aiter_lines()
                while True:
                    try:
                        if tail_deadline is None:
                            line = await anext(lines)
                        else:
                            tail_lines += 1
                            if tail_lines > 256:
                                raise LLMUpstreamError("Provider usage trailer exceeded its line bound")
                            remaining = tail_deadline - asyncio.get_running_loop().time()
                            line = await asyncio.wait_for(anext(lines), timeout=max(0, remaining))
                    except StopAsyncIteration:
                        break
                    if not line or line.startswith(":"):
                        continue
                    if not line.startswith("data:"):
                        continue
                    raw_data = line[5:].strip()
                    if raw_data == "[DONE]":
                        break
                    try:
                        payload = load_request_json(raw_data)
                        if not isinstance(payload, dict) or "error" in payload:
                            raise TypeError
                        if native is not None:
                            payload = native.consume(payload)
                            if payload is None:
                                continue
                        if isinstance(payload.get("id"), str) and payload["id"]:
                            provider_request_id = payload["id"]
                        usage = payload.get("usage")
                        incomplete_receipt = False
                        if metered and payload.get("choices") == [] and isinstance(usage, dict):
                            incomplete_receipt = valid_token_usage(usage)
                            if finish_reason is not None:
                                if completed_usage is not None and completed_usage != usage:
                                    raise LLMUpstreamError("Conflicting final token usage")
                                completed_usage = usage
                            continue
                        if finish_reason is not None:
                            raise LLMUpstreamError("Unexpected data after stream completion")
                        choice = payload["choices"][0]
                        if not isinstance(choice, dict):
                            raise TypeError
                        delta = choice.get("delta") or {}
                        if not isinstance(delta, dict):
                            raise TypeError
                    except (ValueError, LookupError, TypeError, AttributeError, RecursionError) as exc:
                        raise LLMUpstreamError(
                            "LLM provider returned an unexpected streaming response shape"
                        ) from exc
                    candidate_model = payload.get("model")
                    if isinstance(candidate_model, str) and candidate_model:
                        model = candidate_model
                        if tool_continuation is not None and model != config.model:
                            tool_continuation.clear()
                            tool_continuation = None
                    content = delta.get("content")
                    if isinstance(content, str) and content:
                        yield {"type": "text_delta", "delta": content}
                    if delta.get("reasoning_content") is not None:
                        # Keep private reasoning out of the public stream while
                        # preserving a provider-activity signal for retry
                        # control in the generic adapter. The text travels with
                        # it: DeepSeek requires it back on later requests that
                        # carry tools (the adapter keeps it private).
                        reasoning = delta.get("reasoning_content")
                        yield {"type": "provider_activity",
                               **({"reasoning": reasoning} if isinstance(reasoning, str) and reasoning else {})}
                    raw_tool_calls = delta.get("tool_calls") or []
                    if not isinstance(raw_tool_calls, list):
                        raise LLMUpstreamError(
                            "LLM provider returned an unexpected streaming response shape"
                        )
                    meaningful_tool_progress = False
                    for raw_tool_call in raw_tool_calls:
                        if metered and isinstance(raw_tool_call, dict):
                            index = raw_tool_call.get("index")
                            previous = tool_fragments.get(index, {}) if type(index) is int else {}
                            function = raw_tool_call.get("function") or {}
                            if isinstance(function, dict):
                                arguments = function.get("arguments")
                                meaningful_tool_progress |= (
                                    isinstance(arguments, str) and bool(arguments.strip())
                                    or bool(raw_tool_call.get("id")) and raw_tool_call.get("id") != previous.get("tool_call_id")
                                    or bool(function.get("name")) and function.get("name") != previous.get("tool_id")
                                )
                        if tool_continuation is None:
                            _merge_stream_tool_call(tool_fragments, raw_tool_call)
                        else:
                            remaining_signature_bytes -= _merge_stream_tool_call(
                                tool_fragments, raw_tool_call, signature_budget=remaining_signature_bytes)
                    if raw_tool_calls and (metered or any(
                        _is_json_argument_prefix(fragment["arguments"].getvalue())
                        for fragment in tool_fragments.values()
                    )):
                        name = next((part.get("tool_id") for part in reversed(tool_fragments.values())
                                     if part.get("tool_id")), None)
                        yield {"type": "provider_activity", "public": True,
                               **({"tool_id": name} if name else {}),
                               **({"meaningful": meaningful_tool_progress} if metered else {})}
                    finish_reason = choice.get("finish_reason")
                    if finish_reason is not None:
                        if not isinstance(finish_reason, str) or not finish_reason:
                            raise LLMUpstreamError("Invalid streaming finish reason")
                        completed_usage = usage if isinstance(usage, dict) else None
                        if not metered or native is not None:
                            break
                        tail_deadline = asyncio.get_running_loop().time() + config.timeout_s
    except LLMUpstreamError:
        raise
    except (httpx.HTTPError, ValueError, TimeoutError) as exc:
        raise LLMUpstreamError(
            f"LLM provider request failed: {type(exc).__name__}",
            retryable=response is None and trace.retryable(exc),
        ) from exc
    if finish_reason is None:
        raise LLMUpstreamError("LLM provider ended the stream without a completion", retryable=incomplete_receipt)
    if metered and not valid_token_usage(completed_usage):
        raise LLMUpstreamError("Stream ended without valid token usage")
    if native and (finish_reason == "tool_calls" and not tool_fragments or finish_reason == "stop" and tool_fragments):
        raise LLMUpstreamError("Inconsistent tool stop reason")
    discard = (native and finish_reason != "tool_calls") or (metered and finish_reason == "length")
    calls = [] if discard else _complete_stream_tool_calls(tool_fragments)
    if calls and visible:
        bind_visible_columns(calls, visible)
    if tool_continuation is not None:
        if calls and finish_reason == "stop":
            finish_reason = "tool_calls"
        if native and calls and native.signed:
            tool_continuation.remember_group(calls, (json.dumps(native.signed, ensure_ascii=False),))
        elif not native:
            tool_continuation.remember(calls, tool_fragments if finish_reason == "tool_calls" else {})
    for call in calls:
        yield {"type": "tool_call", "tool_call": call}
    yield {"type": "done", "finish_reason": finish_reason, "model": model,
           **({"usage": completed_usage} if completed_usage is not None else {}),
           **({"provider_request_id": provider_request_id} if provider_request_id else {})}


def _chat_request_payload(
    messages: list[dict[str, Any]],
    config: LLMConfig,
    tools: list[dict[str, Any]] | None,
    *,
    model_config: Mapping[str, Any] | None = None,
    stream: bool = False,
) -> dict[str, Any]:
    # The single egress checkpoint: every provider call is built here.
    try:
        guarded = guard_outgoing_messages(
            messages,
            base_url=config.base_url,
            provider_id=config.provider_id,
            model=config.model,
            data_location=config.data_location,
        )
    except EgressPolicyError as exc:
        # A broken policy blocks the call; it never falls back to sending more.
        raise LLMUpstreamError(f"Data-sharing policy is invalid: {exc}") from exc
    offered_tools = {tool.get("function", {}).get("name") for tool in tools or ()}
    if any(message.get("name") in {"workbench_data_prefetch", "workbench_initial_plan"} for message in guarded):
        from ..agent.prefetch_design import project_guarded_prefetch
        guarded = [project_guarded_prefetch(message, offered_tools=offered_tools) for message in guarded]
        if "inspect_operation_contract" in offered_tools:
            from ..agent.refusal_workflow import project_contract_retry
            guarded = project_contract_retry(guarded, tools)
    if guarded and guarded[-1].get("name") in {"workbench_fit_contract", "workbench_source_address"}:
        from ..agent.prefetch_design import bind_visible_contract
        guarded = bind_visible_contract(guarded, offered_tools)
    if guarded and guarded[-1].get("role") == "tool" and "update_plan" in offered_tools:
        from ..agent.prefetch_design import project_inspected_plan
        guarded = project_inspected_plan(guarded, offered_tools)
    if any("attachment_image" in message for message in guarded):
        from ..services.attachments import expand_images
        from ..egress import current_project
        project = current_project()
        guarded = expand_images(guarded, project, supports_vision=bool(config.supports_vision) and project is not None)
    payload: dict[str, Any] = {
        "model": config.model,
        "messages": guarded,
        "stream": stream,
    }
    if stream and config.requires_stream_usage:
        payload["stream_options"] = {"include_usage": True}
    if tools:
        payload["tools"] = tools
        if is_nvidia_ultra(config):
            payload["parallel_tool_calls"] = True
    if model_config:
        # Only server-owned, provider-neutral request controls cross this
        # boundary. The planner never forwards arbitrary model parameters.
        for key in ("tool_choice", "thinking", "reasoning_effort", "max_tokens"):
            if key in model_config:
                payload[key] = model_config[key]
    choice = payload.get("tool_choice")
    if choice not in (None, "none", "auto") and not accepts_named_choice(config):
        payload.pop("tool_choice")
    efforts = config.reasoning_efforts if config.reasoning_efforts is not None else default_efforts(config.model)
    if efforts and "thinking" not in payload and "reasoning_effort" not in payload:
        # The effort is always stated: a gateway serving the same model
        # (Magpie/WorkBuddy) otherwise answers without thinking.
        effort = agent_reasoning_effort(config)
        # WorkBuddy's DeepSeek route treats any reasoning_effort as enabling
        # thinking. Other compatible providers (including NVIDIA) accept the
        # standard "none" value and must not receive DeepSeek-only controls.
        if effort == "none" and is_deepseek_v4(config):
            payload["thinking"] = {"type": "disabled"}
        else:
            payload["reasoning_effort"] = effort
    if is_nvidia_ultra(config):
        # Official ChatRequest schema: max_tokens is supported, 1..32768
        # (documented default 16384). These are Workbench's bounded defaults;
        # a caller's explicit limit stays authoritative, including validation.
        payload.setdefault("max_tokens", 8192 if payload.get("reasoning_effort") == "none" else 32768)
    if stream and config.requires_stream_usage:
        limit = (model_config or {}).get("metered_output_limit")
        if type(limit) is int and limit > 0:
            requested = payload.get("max_tokens", limit)
            if type(requested) is int and requested > 0:
                payload["max_tokens"] = min(limit, requested)
        payload.setdefault("max_tokens", metered_output_limit(None))
    return payload


def agent_reasoning_effort(config: LLMConfig | None = None) -> str:
    """Effort for requests that do not bound it: WORKBENCH_REASONING_EFFORT, else the
    model's choice in the Agent's model menu, else the documented V4 default ``high``.

    Evaluation runs set the variable to compare a strong configuration (``max``)
    and a weak one (``none``, no thinking) on the same tasks, whatever is stored.
    """

    stored = config.reasoning_effort if config is not None else None
    efforts = (config.reasoning_efforts if config is not None and config.reasoning_efforts is not None
               else default_efforts(config.model) if config is not None else ())
    # The documented V4 default, else the strongest effort the model lists.
    default = "high" if not efforts or "high" in efforts else efforts[-1]
    value = os.environ.get("WORKBENCH_REASONING_EFFORT", "").strip().lower() or stored or default
    if value not in REASONING_EFFORTS:
        raise LLMUpstreamError(f"WORKBENCH_REASONING_EFFORT must be one of {', '.join(REASONING_EFFORTS)}")
    return value


def _merge_stream_tool_call(
    fragments: dict[int, dict[str, Any]],
    raw_tool_call: Any,
    *,
    signature_budget: int | None = None,
) -> int:
    if not isinstance(raw_tool_call, dict):
        raise LLMUpstreamError("LLM provider returned an unexpected streaming response shape")
    index = raw_tool_call.get("index")
    if isinstance(index, bool) or not isinstance(index, int) or index < 0:
        raise LLMUpstreamError("LLM provider returned an unexpected streaming response shape")
    if index not in fragments:
        fragments[index] = {"arguments": StringIO()}
    fragment = fragments[index]
    size = collect_signature(fragment, raw_tool_call, signature_budget) if signature_budget is not None else 0
    function = raw_tool_call.get("function") or {}
    if not isinstance(function, dict):
        raise LLMUpstreamError("LLM provider returned an unexpected streaming response shape")
    for key, value in (("tool_call_id", raw_tool_call.get("id")), ("tool_id", function.get("name"))):
        if value is not None:
            if (signature_budget is not None and not function and key == "tool_call_id"
                    and key in fragment and value != fragment[key] and isinstance(value, str) and value):
                continue
            if not isinstance(value, str) or not value or fragment.get(key, value) != value:
                raise LLMUpstreamError("LLM provider returned an inconsistent tool identity")
            fragment[key] = value
    arguments = function.get("arguments")
    if arguments is not None:
        if not isinstance(arguments, str):
            raise LLMUpstreamError("LLM provider returned an unexpected streaming response shape")
        fragment["arguments"].write(arguments)
    return size


def _is_json_argument_prefix(raw_arguments: str) -> bool:
    """Tell a recoverable partial JSON prefix from an invalid payload."""

    trimmed = raw_arguments.rstrip()
    if not trimmed:
        return True
    try:
        parsed = json.loads(trimmed)
    except json.JSONDecodeError as exc:
        if "Unterminated string" in exc.msg:
            return True
        return exc.pos >= len(trimmed)
    except (RecursionError, ValueError):
        return False
    return isinstance(parsed, dict)


def _complete_stream_tool_calls(fragments):
    return _verified_calls((item.get("tool_call_id"), item.get("tool_id"), item["arguments"].getvalue() or "{}")
                           for _, item in sorted(fragments.items()))


def _verified_calls(calls):
    """Validate every identity and argument before the first call becomes executable."""
    completed = []
    seen = set()
    for call_id, name, arguments in calls:
        if (not isinstance(call_id, str) or not call_id or call_id in seen
                or not isinstance(name, str) or not name):
            raise LLMUpstreamError("LLM provider returned an invalid or repeated tool identity")
        seen.add(call_id)
        if isinstance(arguments, str):
            try:
                arguments = load_request_json(arguments)
            except (ValueError, RecursionError) as exc:
                raise LLMToolCallArgumentsError("LLM provider returned invalid tool-call arguments") from exc
        if not isinstance(arguments, dict):
            raise LLMToolCallArgumentsError("LLM provider returned non-object tool-call arguments")
        completed.append({"tool_call_id": call_id, "tool_id": name, "arguments": arguments})
    return completed


def _normalize_chat_completion_response(
    response: httpx.Response,
    config: LLMConfig,
    *,
    text_only: bool = False,
) -> dict[str, Any]:
    if response.status_code < 200 or response.status_code >= 300:
        raise LLMUpstreamError(
            "LLM provider returned an error: "
            f"{response.status_code}",
            upstream_status=response.status_code,
        )
    try:
        payload = load_request_json(response.content)
        if config.messages_api:
            reason = anthropic.finish(payload["stop_reason"])
            if reason not in ("stop", "tool_calls"):
                raise LLMUpstreamError("provider_" + reason)
            blocks = payload["content"]
            text = "".join(b["text"] for b in blocks if b["type"] == "text")
            calls = _verified_calls((b["id"], b["name"], b["input"]) for b in blocks if b["type"] == "tool_use")
            if bool(calls) != (reason == "tool_calls"):
                raise TypeError
            return {"text": text, "model": payload.get("model") or config.model,
                    "usage": anthropic.usage(payload["usage"]), **({"tool_calls": calls} if calls else {})}
        choice = payload["choices"][0]
        if text_only and (not isinstance(choice, dict) or choice.get("finish_reason", "stop") != "stop"):
            raise LLMUpstreamError("Provider did not complete its text response")
        message = choice["message"]
        if not isinstance(message, dict):
            raise TypeError
        text = message.get("content") or ""
        if not isinstance(text, str):
            raise TypeError
        raw_tool_calls = message.get("tool_calls") or []
        if not isinstance(raw_tool_calls, list):
            raise TypeError
        calls = []
        for raw in raw_tool_calls:
            if not isinstance(raw, dict) or not isinstance(raw.get("function"), dict):
                raise TypeError
            function = raw["function"]
            calls.append((raw.get("id"), function.get("name"), function.get("arguments", {})))
        tool_calls = _verified_calls(calls)
    except (ValueError, LookupError, TypeError, RecursionError) as exc:
        raise LLMUpstreamError(
            "LLM provider returned an unexpected response shape"
        ) from exc
    model = payload.get("model")
    if not isinstance(model, str) or not model:
        model = config.model
    result = {"text": text, "model": model}
    if "usage" in payload:
        result["usage"] = payload["usage"]
    if tool_calls:
        result["tool_calls"] = tool_calls
    return result

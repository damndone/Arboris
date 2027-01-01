"""Private, in-memory continuation of one Google OpenAI-compatible tool exchange."""

from collections import Counter
from hashlib import sha256
import json

from .config import LLMConfig


def supports_tool_signatures(config: LLMConfig) -> bool:
    return (config.base_url.rstrip("/") == "https://generativelanguage.googleapis.com/v1beta/openai"
            and config.model.startswith("gemini-"))


def _group_digest(calls):
    return sha256(json.dumps(calls, sort_keys=True, ensure_ascii=False).encode()).digest()


class GeminiToolSignatureLimitError(RuntimeError):
    """Stop the command before executing tools whose continuation cannot be kept."""


class ScopedToolContinuation:
    """Bounded private state for a single nested AgentCore command."""

    max_groups = 128
    max_signature_bytes = 4 * 1024 * 1024
    max_calls = 1024

    def __init__(self, config: LLMConfig):
        self.config = config
        self.clear()

    def clear(self):
        self.groups = {}
        self.signature_bytes = 0
        self.call_count = 0

    def remember_group(self, calls, signatures):
        if not any(signatures):
            return
        wire_calls = [{"id": call["tool_call_id"], "type": "function", "function": {
            "name": call["tool_id"], "arguments": json.dumps(call["arguments"], ensure_ascii=False)}}
            for call in calls]
        key = _group_digest(wire_calls)
        size = sum(len(value.encode()) for value in signatures if value)
        if (len(self.groups) >= self.max_groups or self.signature_bytes + size > self.max_signature_bytes
                or self.call_count + len(calls) > self.max_calls):
            raise GeminiToolSignatureLimitError("Tool continuation exceeds the per-command limit")
        if key in self.groups:
            self.groups[key] = None
            return
        self.groups[key] = signatures
        self.signature_bytes += size
        self.call_count += len(calls)

    def project(self, messages):
        if not self.groups:
            return messages
        start = next((i + 1 for i in range(len(messages) - 1, -1, -1)
                      if messages[i].get("role") == "user"), len(messages))
        counts = Counter(call.get("id") for message in messages if message.get("role") == "assistant"
                         for call in message.get("tool_calls", []))
        projected = list(messages)
        for index in range(start, len(messages)):
            message = messages[index]
            calls = message.get("tool_calls")
            if message.get("role") != "assistant" or not calls:
                continue
            signatures = self.groups.get(_group_digest(calls))
            if not signatures:
                continue
            ids = [call.get("id") for call in calls]
            if any(counts[call_id] != 1 for call_id in ids):
                continue
            results = []
            for offset in range(index + 1, len(messages)):
                result = messages[offset]
                if result.get("role") != "tool":
                    break
                results.append(result.get("tool_call_id"))
            if results != ids:
                continue
            projected[index] = self.attach(message, calls, signatures)
        return projected


class GeminiToolContinuation(ScopedToolContinuation):
    def remember(self, calls, fragments):
        signatures = tuple(fragments[index].get("signature") for index in sorted(fragments))
        self.remember_group(calls, signatures)

    def attach(self, message, calls, signatures):
        signed = [dict(call, extra_content={"google": {"thought_signature": signature}}) if signature else call
                  for call, signature in zip(calls, signatures, strict=True)]
        return dict(message, tool_calls=signed)


def collect_signature(fragment, raw_call, remaining_bytes):
    function = raw_call.get("function")
    if ((raw_call.get("id") and fragment.get("tool_call_id", raw_call["id"]) != raw_call["id"])
            or (isinstance(function, dict) and function.get("name")
                and fragment.get("tool_id", function["name"]) != function["name"])):
        fragment["signature"] = None
    extra = raw_call.get("extra_content")
    google = extra.get("google") if isinstance(extra, dict) else None
    if not isinstance(google, dict) or "thought_signature" not in google:
        return 0
    signature = google["thought_signature"]
    if (not isinstance(signature, str) or not signature
            or fragment.get("signature", signature) != signature):
        fragment["signature"] = None
        return 0
    if "signature" in fragment:
        return 0
    size = len(signature.encode())
    if size > remaining_bytes:
        raise GeminiToolSignatureLimitError("Tool continuation exceeds the per-command limit")
    fragment["signature"] = signature
    return size

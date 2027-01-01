"""Anthropic Messages translation at the guarded provider boundary."""
from __future__ import annotations

import re
from typing import Any

from ..canonical import load_request_json
from .gemini import ScopedToolContinuation


def _content(value, vision):
    if isinstance(value, str):
        return [{"type": "text", "text": value}] if value.strip() else []
    blocks = []
    for part in value or ():
        if part.get("type") == "text" and isinstance(part.get("text"), str):
            blocks.extend(_content(part["text"], False))
            continue
        image = part.get("image_url") if part.get("type") == "image_url" else None
        url = image.get("url") if isinstance(image, dict) else None
        match = re.fullmatch(r"data:(image/(?:jpeg|png|gif|webp));base64,([A-Za-z0-9+/]+={0,2})", url or "")
        if not vision or not match:
            raise ValueError("Unsupported or unapproved image")
        blocks.append({"type": "image", "source": {"type": "base64", "media_type": match[1], "data": match[2]}})
    return blocks


class _Signed(dict):
    signed_blocks: list


class Continuation(ScopedToolContinuation):
    def attach(self, message, calls, signatures):
        signed = _Signed(message)
        signed.signed_blocks = load_request_json(signatures[0])
        return signed


def request(payload, config, continuation):
    out = {"model": config.model, "max_tokens": payload.get("max_tokens", 8192), "stream": payload["stream"],
           "messages": [], "cache_control": {"type": "ephemeral"}}
    messages = payload["messages"]
    if continuation:
        messages = continuation.project(messages)
    for message in messages:
        role = message["role"]
        blocks = _content(message.get("content"), config.supports_vision and role == "user")
        if role == "system":
            if blocks:
                out.setdefault("system", []).extend(blocks)
            continue
        if role == "tool":
            role = "user"
            blocks = [{"type": "tool_result", "tool_use_id": message["tool_call_id"], "content": blocks}]
        elif role == "assistant":
            for call in message.get("tool_calls") or ():
                function = call["function"]
                args = function["arguments"]
                args = load_request_json(args) if isinstance(args, str) else args
                if not isinstance(args, dict):
                    raise ValueError("Invalid tool input")
                blocks.append({"type": "tool_use", "id": call["id"], "name": function["name"], "input": args})
            if continuation:
                for index, block in getattr(message, "signed_blocks", ()):
                    blocks.insert(index, block)
        elif role != "user":
            raise ValueError("Unsupported message role")
        if blocks:
            if out["messages"] and out["messages"][-1]["role"] == role:
                out["messages"][-1]["content"].extend(blocks)
            else:
                out["messages"].append({"role": role, "content": blocks})
    if payload.get("tools"):
        for tool in payload["tools"]:
            fn = tool["function"]
            out.setdefault("tools", []).append({"name": fn["name"], "description": fn.get("description", ""),
                                               "input_schema": fn.get("parameters", {"type": "object"})})
        choice = payload.get("tool_choice")
        if isinstance(choice, dict):
            out["tool_choice"] = {"type": "tool", "name": choice["function"]["name"]}
        elif choice:
            out["tool_choice"] = {"type": "any" if choice == "required" else choice}
    effort = payload.get("reasoning_effort")
    if effort and effort != "none":
        out["output_config"] = {"effort": effort}
        out["thinking"] = {"type": "adaptive"}
    if effort == "none" or (payload.get("thinking") or {}).get("type") == "disabled":
        out["thinking"] = {"type": "disabled"}
    return out


def usage(raw):
    base, output = raw["input_tokens"], raw["output_tokens"]
    read, write = raw.get("cache_read_input_tokens", 0), raw.get("cache_creation_input_tokens", 0)
    if any(type(v) is not int or v < 0 for v in (base, output, read, write)):
        raise ValueError("Invalid token counts")
    prompt = base + read + write
    return {"prompt_tokens": prompt, "completion_tokens": output, "total_tokens": prompt + output,
            "prompt_tokens_details": {"cached_tokens": read}, "cache_creation_input_tokens": write}


def finish(reason):
    return {"end_turn": "stop", "stop_sequence": "stop", "tool_use": "tool_calls", "max_tokens": "length",
            "refusal": "refusal", "schema_enforcement_failed": "schema_enforcement_failed",
            "model_context_window_exceeded": "length"}[reason]


class Stream:
    def __init__(self):
        self.header = None
        self.block = None
        self.index = -1
        self.reason = None
        self.signed = []
        self.private_bytes = 0
        self.done = False

    def consume(self, event):
        kind = event["type"]
        delta: dict[str, Any] = {}
        if kind == "ping":
            return None
        if kind == "message_start" and self.header is None:
            self.header = event["message"]
            self.counts = dict(self.header["usage"])
            self.counts.pop("output_tokens", None)
        elif not self.header or self.done:
            raise ValueError("Missing or repeated message")
        elif kind == "message_delta" and self.block is None and not self.reason:
            self.reason = finish(event["delta"]["stop_reason"])
            for key, value in event["usage"].items():
                if key in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens") and (
                        key in self.counts and self.counts[key] != value):
                    raise ValueError("Conflicting input token counts")
                self.counts[key] = value
        elif kind == "message_stop" and self.reason:
            self.done = True
        elif self.reason:
            raise ValueError("Data after final delta")
        elif kind == "content_block_start" and self.block is None and event["index"] == self.index + 1:
            self.index += 1
            self.block = dict(event["content_block"])
            category = self.block["type"]
            if category == "tool_use":
                if self.block["input"] != {}:
                    raise ValueError("Unexpected initial tool input")
                delta["tool_calls"] = [{"index": self.index, "id": self.block["id"],
                                        "function": {"name": self.block["name"]}}]
            elif category == "text":
                delta["content"] = self.block["text"]
            elif category not in ("thinking", "redacted_thinking"):
                raise ValueError("Unsupported content")
        elif self.block is None or event["index"] != self.index:
            raise ValueError("Unexpected content block index")
        elif kind == "content_block_stop":
            if self.block["type"] in ("thinking", "redacted_thinking"):
                if self.block["type"] == "thinking" and not self.block.get("signature"):
                    raise ValueError("Incomplete thinking block")
                if self.block["type"] == "redacted_thinking":
                    self.private_bytes += len(self.block["data"].encode())
                    if self.private_bytes > Continuation.max_signature_bytes:
                        raise ValueError("Private continuation too large")
                self.signed.append((self.index, self.block))
            self.block = None
        elif kind == "content_block_delta":
            part = event["delta"]
            tag = (self.block["type"], part["type"])
            if tag == ("tool_use", "input_json_delta"):
                delta["tool_calls"] = [{"index": self.index, "function": {"arguments": part["partial_json"]}}]
            elif tag == ("text", "text_delta"):
                delta["content"] = part["text"]
            elif tag in (("thinking", "thinking_delta"), ("thinking", "signature_delta")):
                key = part["type"].removesuffix("_delta")
                self.private_bytes += len(part[key].encode())
                if self.private_bytes > Continuation.max_signature_bytes:
                    raise ValueError("Private continuation too large")
                self.block[key] = self.block.get(key, "") + part[key]
                delta["reasoning_content"] = ""
            else:
                raise ValueError("Unexpected delta")
        else:
            raise ValueError("Unexpected event")
        result = {"id": self.header["id"], "model": self.header["model"],
                  "choices": [{"delta": delta, "finish_reason": self.reason if self.done else None}]}
        if self.done:
            result["usage"] = usage(self.counts)
        return result

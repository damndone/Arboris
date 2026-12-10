"""The structured results a conversation carries, for answer checks that need more than numbers.

Results reach the model as tool output (JSON), as confirmation outcomes (JSON), or inside an
outcome message after its "Results (...): " line. The Agent's own replies are never evidence.
"""
from __future__ import annotations

import json
from collections.abc import Iterator, Mapping, Sequence
from typing import Any

_RESULTS_LINE = "\nResults ("


def _decoded(text: str) -> Iterator[Any]:
    try:
        yield json.loads(text)
        return
    except ValueError:
        pass
    start = text.find(_RESULTS_LINE)
    while start >= 0:
        opening = text.find("): ", start)
        if opening < 0:
            return
        try:
            value, _ = json.JSONDecoder().raw_decode(text, opening + 3)
            yield value
        except ValueError:
            pass
        start = text.find(_RESULTS_LINE, opening)


def payloads(messages: Sequence[Mapping[str, Any]]) -> Iterator[Any]:
    """Every structured result given to the model, in order."""
    for message in messages:
        if message.get("role") == "assistant":
            continue
        content = message.get("content")
        if isinstance(content, (dict, list)):
            yield content
        elif isinstance(content, str) and content[:1] in "{[" or isinstance(content, str) and _RESULTS_LINE in content:
            yield from _decoded(content)


def mappings(value: Any) -> Iterator[dict[str, Any]]:
    stack = [value]
    while stack:
        current = stack.pop()
        if isinstance(current, dict):
            yield current
            stack.extend(current.values())
        elif isinstance(current, list):
            stack.extend(current)


def tool_call_text(messages: Sequence[Mapping[str, Any]]) -> str:
    """The arguments of every tool call the Agent made, as one text."""
    return "\n".join(json.dumps(message.get("tool_calls"), ensure_ascii=False, default=str)
                     for message in messages if message.get("role") == "assistant" and message.get("tool_calls"))

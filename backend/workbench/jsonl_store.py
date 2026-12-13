"""Small atomic JSONL primitives shared by the Agent, run event and capability stores."""

from __future__ import annotations

import io
import json
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from .native_research_runtime import journal


def jsonl_lines(raw: str | bytes, *, keepends: bool = False) -> list:
    """The lines of a JSON Lines text or byte string, split at ``\\n`` only.

    ``str.splitlines()`` also splits at U+2028, U+2029 and U+0085, which
    ``json.dumps(..., ensure_ascii=False)`` leaves raw inside strings, so one
    such character cut a record in two. A final line without a newline is kept
    (with ``keepends`` it is the one line that does not end in ``\\n``).
    """

    newline = b"\n" if isinstance(raw, bytes) else "\n"
    pieces = raw.split(newline)
    lines = [piece + newline for piece in pieces[:-1]] if keepends else pieces[:-1]
    if pieces[-1]:
        lines.append(pieces[-1])
    return lines


def iter_jsonl(path: Path) -> Iterator[dict[str, Any]]:
    if path.exists():
        with path.open(encoding="utf-8") as handle:
            yield from _records(handle)


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    return list(iter_jsonl(path))


def parse_jsonl(contents: str | bytes) -> list[dict[str, Any]]:
    text = contents.decode("utf-8") if isinstance(contents, bytes) else contents
    return list(_records(io.StringIO(text, newline=None)))


def _records(lines):
    """Universal newlines preserve embedded Unicode separators. Only a torn final line is ignored."""
    for index, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError as exc:
            if not line.endswith("\n"):
                break
            raise ValueError(f"invalid JSONL record at line {index}") from exc
        if not isinstance(value, dict):
            raise ValueError(f"JSONL record at line {index} is not an object")
        yield value


@contextmanager
def _exclusive_jsonl_lock(path: Path) -> Iterator[None]:
    with journal(path):
        yield


@contextmanager
def jsonl_writer(path: Path):
    """Keep the same lock while reading a state and publishing its successor."""
    with journal(path) as publish:
        yield lambda value: publish(json.dumps(value, ensure_ascii=False, sort_keys=True).encode("utf-8"))


def append_jsonl_atomic(path: Path, value: dict[str, Any]) -> None:
    with jsonl_writer(path) as publish:
        publish(value)

"""Small atomic JSONL primitives shared by the Agent, run event and capability stores."""

from __future__ import annotations

import io
import json
import shutil
import fcntl
import os
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator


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
    """Serialize read-then-replace appends across worker processes."""

    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_name(f".{path.name}.lock")
    with lock_path.open("a+", encoding="utf-8") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


@contextmanager
def jsonl_writer(path: Path):
    """Hold the file lock across reading the current state and publishing its successor."""
    def publish(value):
        line = (json.dumps(value, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as handle:
            if path.exists():
                with path.open("rb") as source:
                    shutil.copyfileobj(source, handle)
            handle.write(line)
        os.replace(handle.name, path)

    with _exclusive_jsonl_lock(path):
        yield publish


def append_jsonl_atomic(path: Path, value: dict[str, Any]) -> None:
    with jsonl_writer(path) as publish:
        publish(value)

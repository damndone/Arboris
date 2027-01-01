"""Small atomic JSONL primitives shared by the Agent, run event and capability stores."""

from __future__ import annotations

import errno
import io
import json
import os
import stat
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator
from uuid import uuid4

from .canonical import load_request_json
from .native_research_runtime import journal


REOPEN_LIMIT = 32


def journal_generation(info):
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("Use a private regular file for the journal")
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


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


def iter_jsonl(path: Path, *, strict: bool = False, require_terminator: bool = False) -> Iterator[dict[str, Any]]:
    if path.exists():
        with journal_file(path, mode="r") as handle:
            yield from _records(handle, strict=strict, require_terminator=require_terminator)


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    return list(iter_jsonl(path))


def parse_jsonl(
    contents: str | bytes, *, strict: bool = False, require_terminator: bool = False,
) -> list[dict[str, Any]]:
    text = contents.decode("utf-8") if isinstance(contents, bytes) else contents
    return list(_records(io.StringIO(text, newline=None), strict=strict, require_terminator=require_terminator))


def _records(lines, *, strict=False, require_terminator=False):
    """Keep Unicode separators intact. Strict consumers also refuse torn or ambiguous rows."""
    decode = load_request_json if strict else json.loads
    for index, line in enumerate(lines, 1):
        if require_terminator and not line.endswith("\n"):
            raise ValueError(f"Incomplete record at line {index}. Reconcile the ledger before analysis.")
        if not line.strip():
            continue
        try:
            value = decode(line)
        except json.JSONDecodeError as exc:
            if not strict and not line.endswith("\n"):
                break
            raise ValueError(f"invalid JSONL record at line {index}") from exc
        if not isinstance(value, dict):
            raise ValueError(f"JSONL record at line {index} is not an object")
        yield value


@contextmanager
def exclusive_jsonl_lock(path: Path) -> Iterator[None]:
    with journal(path):
        yield


class JournalChangedError(ValueError):
    """A journal no longer belongs to the reviewed session."""


@contextmanager
def journal_directory(parent, *, create=False):
    flags = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY
    if create:
        parent.parent.mkdir(parents=True, exist_ok=True)
    try:
        root = os.open(parent.parent, flags)
        try:
            name = parent.name or "."
            if create:
                try:
                    os.mkdir(name, 0o700, dir_fd=root)
                except FileExistsError:
                    pass
            folder = os.open(name, flags, dir_fd=root)
        finally:
            os.close(root)
    except OSError as error:
        if error.errno not in (errno.ELOOP, errno.ENOTDIR):
            raise
        raise JournalChangedError("Invalid journal directory") from error
    try:
        _check_folder(parent, folder)
        yield folder
        _check_folder(parent, folder)
    finally:
        os.close(folder)


def _check_folder(parent, folder):
    if parent.parent.is_symlink() or not os.path.samestat(parent.lstat(), os.fstat(folder)):
        raise JournalChangedError("Journal directory changed")


def append_bytes(fd, raw):
    os.lseek(fd, 0, os.SEEK_END)
    view = memoryview(raw)
    while view:
        written = os.write(fd, view)
        if written <= 0:
            raise OSError(errno.EIO, "Journal write made no progress")
        view = view[written:]


def replace_document(folder, name, raw):
    """Publish one complete local document in the directory its owner already holds."""
    if not name or Path(name).name != name or name == "..":
        raise ValueError("Use a local document name")
    temporary = f".{uuid4().hex}.tmp"
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=folder)
    try:
        append_bytes(fd, raw)
        os.fsync(fd)
        if journal_generation(os.fstat(fd)) != journal_generation(
            os.stat(temporary, dir_fd=folder, follow_symlinks=False)
        ):
            raise JournalChangedError("The staged document changed")
        os.replace(temporary, name, src_dir_fd=folder, dst_dir_fd=folder)
    except BaseException:
        try:
            if os.path.samestat(os.fstat(fd), os.stat(temporary, dir_fd=folder, follow_symlinks=False)):
                os.unlink(temporary, dir_fd=folder)
        except OSError:
            pass
        raise
    finally:
        os.close(fd)
    os.fsync(folder)


def read_identified_document(path: Path, key: str, expected: str) -> dict[str, Any]:
    """Load a single journal sidecar with the same identity check for direct and indexed reads."""
    try:
        with journal_file(path) as source:
            row = load_request_json(source.read())
    except OSError as error:
        if error.errno != errno.ELOOP:
            raise
        raise JournalChangedError("Check the document identity before continuing") from error
    if not expected or not isinstance(row, dict) or row.get(key) != expected:
        raise JournalChangedError(f"Check the {key} identity against the stored filename before continuing")
    return row


def journal_version(path):
    if path.parent.is_symlink() or path.parent.parent.is_symlink():
        raise JournalChangedError("Invalid journal directory")
    return journal_generation(path.lstat())


def _open_published(folder, name, flags):
    """Open the published file, again when a writer replaced it between opening and checking it.

    A replaced file has no link left. Any other link count than one is still refused.
    """
    for _ in range(REOPEN_LIMIT):
        fd = os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
        try:
            info = os.fstat(fd)
            if info.st_nlink:
                journal_generation(info)
                return fd
        except BaseException:
            os.close(fd)
            raise
        os.close(fd)
    raise JournalChangedError("The document kept changing while it was opened")


@contextmanager
def journal_file(path, *, mode="rb"):
    flags = os.O_RDWR if "+" in mode else os.O_RDONLY
    with journal_directory(path.parent) as folder:
        fd = _open_published(folder, path.name, flags)
        with os.fdopen(fd, mode, encoding=None if "b" in mode else "utf-8") as stream:
            yield stream


@contextmanager
def confirmed_log_removal(path: Path, *, metadata: bool = False):
    """Remove exactly one reviewed journal and its optional session metadata on normal exit."""
    parent = path.parent
    if path.suffix != ".jsonl":
        raise JournalChangedError("Invalid journal directory")
    names = [path.name]
    if metadata:
        names.append(path.with_suffix(".meta.json").name)

    def snapshot():
        _check_folder(parent, folder)
        current = {}
        for name in names:
            try:
                info = os.stat(name, dir_fd=folder, follow_symlinks=False)
            except FileNotFoundError:
                continue
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise JournalChangedError("A reviewed journal must be a regular file with a single link")
            current[name] = info.st_dev, info.st_ino, info.st_ctime_ns, info.st_size
        return current

    with journal_directory(parent) as folder, exclusive_jsonl_lock(path):
        reviewed = snapshot()
        yield
        if snapshot() != reviewed:
            raise JournalChangedError("Journal changed during review")
        for name in reviewed:
            os.unlink(name, dir_fd=folder)
        os.fsync(folder)


@contextmanager
def jsonl_writer(path: Path, *, batch: bool = False, events: bool = False):
    """Keep the same lock while reading a state and publishing its successor."""
    def encode(value):
        return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False).encode("utf-8")

    with journal(path, batch=batch, events=events) as publish:
        if batch:
            yield lambda records: publish(b"\n".join(map(encode, records)))
        else:
            yield lambda value: publish(encode(value))


def append_jsonl_atomic(path: Path, value: dict[str, Any]) -> None:
    with jsonl_writer(path) as publish:
        publish(value)

"""Local source editions of a saved report and references to its frozen fact snapshot."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import re
import stat
from uuid import uuid4
import zipfile

from .services.manual_report_text import VALUE_MARKER, format_fact_value, resolve
from .report_tex_preview import compile_tex, ReportSourceError

MAX_SOURCE_BYTES = 2_000_000
_FORMATS = {"markdown", "html", "tex", "docx", "pdf-print"}
_MARKERS = re.compile(r"\[\[([vc]):([\w.-]+)\]\]|\\wbcite\{([\w.-]+)\}", re.ASCII)


def _source_bytes(source: str) -> bytes:
    if not isinstance(source, str) or not source.strip():
        raise ReportSourceError("REPORT_SOURCE_INVALID", "Enter report source before saving or previewing.")
    data = source.encode("utf-8")
    if len(data) > MAX_SOURCE_BYTES:
        raise ReportSourceError("REPORT_SOURCE_INVALID", "Report source exceeds 2,000,000 UTF-8 bytes.")
    return data


def initial_report_source(tex_zip: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(tex_zip)) as bundle:
        item = bundle.getinfo("report.tex")
        if item.file_size > MAX_SOURCE_BYTES:
            raise ReportSourceError("REPORT_SOURCE_INVALID", "The exported TeX source exceeds the editor limit.")
        return bundle.read(item).decode("utf-8")


def report_source_evidence(text: str, facts: list[dict]) -> list[dict]:
    """Locate explicit references in source lines; a citation does not validate prose."""
    by_id = {fact["id"]: fact for fact in facts}
    positions = {fact["id"]: i for i, fact in enumerate(facts)}
    if len(by_id) != len(facts):
        raise ReportSourceError("REPORT_SOURCE_INVALID", "The saved snapshot contains duplicate fact identifiers.")
    rows = []
    for line, excerpt in enumerate(text.splitlines(), 1):
        if not excerpt.strip():
            continue
        references = []
        unresolved = []
        for match in _MARKERS.finditer(excerpt):
            kind, marker, tex_marker = match.groups()
            identity = resolve(marker, by_id) if kind == "v" else (tex_marker or marker)
            if identity not in by_id:
                unresolved.append(match.group())
                continue
            references.append({"marker": match.group(), "column": match.start() + 1, "end_column": match.end() + 1,
                               "pointer": f"/facts/{positions[identity]}/value",
                               "fact": by_id[identity]})
        rows.append({"line": line, "excerpt": excerpt, "references": references, "unresolved": unresolved,
                     "status": "unresolved" if unresolved else "cited" if references else "uncited"})
    return rows


def _key(value: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 512:
        raise ReportSourceError("REPORT_SOURCE_INVALID", "The report or request identifier is invalid.")
    return hashlib.sha256(value.encode()).hexdigest()


@contextmanager
def _edition_directory(run_root: Path, kind: str, report_id: str, *, create: bool):
    if kind not in {"manual", "ai"}:
        raise ReportSourceError("REPORT_SOURCE_INVALID", "Unknown report kind.")
    parts = ("report_sources", kind, _key(report_id))
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    directory = os.open(run_root, flags)
    try:
        for part in parts:
            if create:
                try:
                    os.mkdir(part, 0o700, dir_fd=directory)
                except FileExistsError:
                    pass
            child = os.open(part, flags, dir_fd=directory)
            os.close(directory)
            directory = child
        fcntl.flock(directory, fcntl.LOCK_EX if create else fcntl.LOCK_SH)
        yield directory
    finally:
        os.close(directory)


def _read(directory: int, name: str) -> dict:
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > 6 * MAX_SOURCE_BYTES + 16384:
            raise ReportSourceError("REPORT_SOURCE_INVALID", "The stored source revision is invalid.")
        return json.load(stream)


def list_source_revisions(run_root: Path, report_kind: str, report_id: str) -> list[dict]:
    try:
        with _edition_directory(run_root, report_kind, report_id, create=False) as directory:
            records = [_read(directory, name) for name in os.listdir(directory) if name.endswith(".json")]
    except FileNotFoundError:
        return []
    return sorted(records, key=lambda record: record["created_at"], reverse=True)


def save_source_revision(run_root: Path, report_kind: str, report_id: str, format: str, source: str,
                         parent_revision_id: str | None, request_id: str, source_fingerprint: str) -> dict:
    _source_bytes(source)
    if format not in _FORMATS:
        raise ReportSourceError("REPORT_SOURCE_INVALID", "Unsupported report source format.")
    identity = _key(request_id)
    with _edition_directory(run_root, report_kind, report_id, create=True) as directory:
        names = sorted(n for n in os.listdir(directory) if n.startswith(format + ".") and n.endswith(".json"))
        fields = {"run_id": run_root.name, "report_kind": report_kind, "report_id": report_id, "format": format,
                  "source": source, "parent_revision_id": parent_revision_id, "request_id": request_id,
                  "source_fingerprint": source_fingerprint}
        existing = next((name for name in names if name.endswith("." + identity + ".json")), None)
        if existing:
            record = _read(directory, existing)
            if any(record[k] != v for k, v in fields.items()):
                raise ReportSourceError("REPORT_SOURCE_CONFLICT", "This request already saved a different source revision.")
            return record
        head = _read(directory, names[-1]) if names else None
        if parent_revision_id != (head["revision_id"] if head else None):
            raise ReportSourceError("REPORT_SOURCE_CONFLICT", "A newer source revision exists. Reopen it before saving.")
        if head and head["source_fingerprint"] != source_fingerprint:
            raise ReportSourceError("REPORT_SOURCE_CONFLICT", "The report evidence changed since the edited version.")
        number = head["revision_number"] + 1 if head else 1
        record = {**fields, "revision_id": uuid4().hex, "revision_number": number,
                  "created_at": datetime.now(timezone.utc).isoformat()}
        temporary = "." + uuid4().hex
        fd = os.open(temporary, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600, dir_fd=directory)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump(record, stream, ensure_ascii=False, allow_nan=False)
                stream.flush()
                os.fsync(stream.fileno())
            name = f"{format}.{number:012d}.{identity}.json"
            os.replace(temporary, name, src_dir_fd=directory, dst_dir_fd=directory)
            os.fsync(directory)
        finally:
            try:
                os.unlink(temporary, dir_fd=directory)
            except FileNotFoundError:
                pass
        return record


def compile_report_source(source: str, tex_zip: bytes) -> bytes:
    return compile_tex(_source_bytes(source), tex_zip)


def annotate_value_markers(text: str, facts_by_id: dict) -> str:
    """Render a value with its stored citation so editable TeX retains the binding."""
    def substitute(match):
        identity = resolve(match[1], facts_by_id)
        if identity is None:
            return match[0]
        return f"{format_fact_value(facts_by_id[identity])} [[c:{identity}]]"
    return VALUE_MARKER.sub(substitute, text)

"""Local source editions of a saved report and references to its frozen fact snapshot."""
from __future__ import annotations

from bisect import bisect_right
from collections import Counter, defaultdict
from contextlib import contextmanager
from decimal import Decimal
from datetime import datetime, timezone
import fcntl
import hashlib
import io
import json
import math
import os
from pathlib import Path
import re
import stat
from uuid import uuid4
import zipfile

from .services.manual_report_text import VALUE_MARKER, format_fact_value, resolve
from .report_tex_preview import compile_tex, render_registered_svg, ReportSourceError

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


_TEX_CITE = re.compile(r"\\wbcite\{([A-Za-z0-9._-]+)\}")
_NUMBER_AT_END = re.compile(
    r"(?<![\w.,+−-])([+−-]?(?:(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|\.\d+)"
    r"(?:[eE][+-]?\d{1,3})?)[ \t]*(?:\r?\n[ \t]*)?\Z", re.ASCII)
_RELATION = re.compile(r"(?:[<>≤≥]|\\(?:leq?|geq?|lt|gt|approx))\s*$")


def _matches_precision(display: str, value: int | float) -> bool:
    number = Decimal(display.replace(",", "").replace("−", "-"))
    precision = Decimal(1).scaleb(number.as_tuple().exponent)
    return abs(number - Decimal(str(value))) <= precision / 2


def _tex_number_sites(source: str, values: dict) -> dict:
    """Index only literal numeric tokens directly attached to an exported citation."""
    sites = defaultdict(list)
    breaks = [match.start() for match in re.finditer("\n", source)]
    body = re.search(r"\\begin\{document\}", source)
    start = body.end() if body else 0
    # Keep offsets while excluding TeX comments and the exporter's literal code blocks.
    masked = re.sub(r"\\begin\{verbatim\}.*?\\end\{verbatim\}|(?<!\\)%[^\n]*",
                    lambda m: " " * len(m[0]), source, flags=re.DOTALL)
    for match in _TEX_CITE.finditer(masked, start):
        identity = match[1]
        if identity not in values:
            continue
        previous = masked[max(start, match.start() - 160):match.start()]
        numeral = _NUMBER_AT_END.search(previous)
        display = None
        if numeral and not _RELATION.search(previous[:numeral.start()]):
            display = numeral[1]
        left = previous[:numeral.start()] if numeral else previous
        left = re.split(r"\n\s*\n|[.;!?&]", left)[-1]
        right = re.split(r"\n\s*\n|[.;!?&]", masked[match.end():match.end() + 100])[0]
        context = (tuple(re.findall(r"\w+", left)[-4:]), tuple(re.findall(r"\w+", right)[:4]))
        sites[identity].append((context, display, bisect_right(breaks, match.start()) + 1))
    return sites


def edited_tex_value_changes(source: str, tex_zip: bytes) -> list[dict]:
    """Compare existing bound displays; free prose and ambiguous sites carry no numeric judgment."""
    if not _TEX_CITE.search(source):
        return []
    with zipfile.ZipFile(io.BytesIO(tex_zip)) as bundle:
        if "evidence-index.json" not in bundle.namelist():
            return []
        original = bundle.read("report.tex").decode("utf-8")
        if original == source:
            return []
        evidence = json.loads(bundle.read("evidence-index.json"))
    values = {fact["id"]: fact["value"] for fact in evidence.get("facts", {}).values()
              if type(fact.get("value")) is int or (type(fact.get("value")) is float and math.isfinite(fact["value"]))}
    before = _tex_number_sites(original, values)
    warnings = []
    for identity, current_sites in _tex_number_sites(source, values).items():
        original_sites = before.get(identity, [])
        originals = defaultdict(list)
        for context, display, _ in original_sites:
            originals[context].append(display)
        current_counts = Counter(context for context, _, _ in current_sites)
        for context, current, line in current_sites:
            candidates = originals.get(context, [])
            # Repeated passages with indistinguishable bindings are safe only if their
            # count and original display agree. Never pair by source line or order.
            if not candidates or len(candidates) != current_counts[context] or len(set(candidates)) != 1:
                continue
            previous = candidates[0]
            value = values[identity]
            if (not previous or not current or current == previous or not _matches_precision(previous, value)
                    or _matches_precision(current, value)):
                continue
            warnings.append({"marker": r"\wbcite{" + identity + "}", "fact_id": identity,
                             "original_display": previous, "current_display": current,
                             "source_value": value, "line": line})
    return sorted(warnings, key=lambda change: change["line"])


def _tex_comparison_note(changes: list[dict]) -> str:
    if not changes:
        return ""
    lines = [r"\AtBeginDocument{\noindent\textbf{Edited values and their saved sources}\par"]
    for change in changes:
        # Only numeric tokens and the validated integer line number enter the TeX.
        lines.append(r"\noindent " + f"Source line {change['line']}: the edited text displays "
                     f"{change['current_display']}. The original displayed {change['original_display']}. "
                     f"The saved value is {change['source_value']}." + r"\par")
    return "\n".join([*lines, r"\medskip}", ""])


def edited_tex_bundle(source: str, tex_zip: bytes) -> bytes:
    """Produce an independently compilable package and preserve the author's exact UTF-8 edit."""
    authored = _source_bytes(source)
    note = _tex_comparison_note(edited_tex_value_changes(source, tex_zip))
    result = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(tex_zip)) as original, zipfile.ZipFile(result, "w", zipfile.ZIP_DEFLATED) as out:
        names = {name.casefold() for name in original.namelist()}
        vectors = [name for name in original.namelist() if re.fullmatch(r"figures/[A-Za-z0-9._-]+\.svg", name)]
        wrapped = bool(note or vectors)
        if (wrapped and "report-author.tex" in names) or any(name.casefold() + ".pdf" in names for name in vectors):
            raise ReportSourceError("REPORT_SOURCE_INVALID", "Existing filenames overlap the editable TeX support files.")
        if vectors:
            # The XeTeX driver reads image dimensions from Gin@base + Gin@ext.
            note += (r"\makeatletter\AddToHook{package/graphicx/after}{"
                     r"\def\Gread@wbsvg{\def\Gin@ext{.svg.pdf}\Gread@pdf}"
                     r"\let\Ginclude@wbsvg\Ginclude@pdf"
                     r"\DeclareGraphicsRule{.svg}{wbsvg}{.svg.pdf}{\noexpand\Gin@base.svg.pdf}}"
                     r"\makeatother" + "\n")
        for item in original.infolist():
            if item.filename == "report.tex":
                out.writestr(item, (note + r"\input{report-author.tex}" + "\n").encode() if wrapped else authored)
                continue
            data = original.read(item)
            out.writestr(item, data)
            if item.filename in vectors:
                out.writestr(item.filename + ".pdf", render_registered_svg(data))
        if wrapped:
            out.writestr("report-author.tex", authored)
        out.comment = original.comment
    return result.getvalue()


def compile_report_source(source: str, tex_zip: bytes) -> bytes:
    authored = _source_bytes(source)
    note = _tex_comparison_note(edited_tex_value_changes(source, tex_zip))
    return compile_tex(note.encode() + authored, tex_zip)


def annotate_value_markers(text: str, facts_by_id: dict) -> str:
    """Render a value with its stored citation so editable TeX retains the binding."""
    def substitute(match):
        identity = resolve(match[1], facts_by_id)
        if identity is None:
            return match[0]
        return f"{format_fact_value(facts_by_id[identity])} [[c:{identity}]]"
    return VALUE_MARKER.sub(substitute, text)

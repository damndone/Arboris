"""The Agent reads and writes a run's report through the same versioned store a person uses.

A saved version is a new immutable record: the report's evidence, the run and every earlier
version stay as they are. Prose may only show values through markers bound to the run's facts,
including a fitted model's sample size. Other numbers must already be in this conversation.
"""
from __future__ import annotations

import json
import re
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

from ..services.manual_report_text import report_sample_size_labels
from . import numeric_grounding
from .bounds import head, listed
from .session import JsonlSessionRepository
from .tools import ToolDefinition, ToolVisibleError
from ..api_errors import WorkbenchAPIError

_MARKER = re.compile(r"(?<!\[)\[\[(?:v|c|fig):[A-Za-z0-9._-]+\]\](?!\])")
_TABLE_ROW = re.compile(r"^[ \t]*\|", re.MULTILINE)
_RUN_ID = {"type": "string", "minLength": 1, "maxLength": 200, "description": "The run the report belongs to."}
#: Enough to write from; the Agent can read any single result in full with its other tools.
_MAX_FACTS = 64
_MAX_TEXT = 40_000
_MODEL_BINDING_FIELDS = {"model/id", "model/nobs", "inference/nobs_basis"}


def _version(record: dict[str, Any]) -> dict[str, Any]:
    return {"report_id": record["id"], "kind": "written", "author": record["author"], "created_at": record["created_at"],
            "revision_number": record["revision_number"], "title": record["title"], "characters": len(record["text"])}


def _generated(record: dict[str, Any]) -> dict[str, Any]:
    return {"report_id": record.get("id"), "kind": "generated", "author": record.get("model") or "report writer",
            "created_at": record.get("generatedAt"), "characters": len(record.get("text") or "")}


def _fact(fact: dict[str, Any]) -> dict[str, Any]:
    keys = ("id", "label", "value")
    if _fact_priority(fact) < 3:
        keys += ("field", "source")
    return {key: fact[key] for key in keys if key in fact}


def _fact_priority(fact: dict[str, Any]) -> int:
    field = fact.get("field", "")
    if field in _MODEL_BINDING_FIELDS:
        return 0
    if field.startswith("post_estimation/") and field.count("/") == 1:
        return 1
    if field.startswith("coefficient/") and field.rsplit("/", 1)[-1] in {
        "estimate", "std_error", "ci_lower", "ci_upper", "p_value",
    }:
        return 2
    return 3


def _table_evidence(text: str) -> tuple[str, set[str]]:
    """Give the sample-size validator the row and column labels lost at pipe boundaries."""
    if not _TABLE_ROW.search(text):
        return "", set()
    from ..report_export import report_markdown_tables
    tables = report_markdown_tables(text)
    if sum(len(rows) + 1 for rows in tables) != len(_TABLE_ROW.findall(text)):
        raise ToolVisibleError("REPORT_TABLE_UNSUPPORTED: use matching pipe-delimited columns and a Markdown separator row.")
    def count_label(cell):
        label = cell.strip(" *_`")[-60:] + ": "
        return label if report_sample_size_labels(label, len(label), len(label)) else ""

    labeled_rows = []
    integers = set()
    for header, *rows in tables:
        labels = [count_label(cell) for cell in header]
        for row in rows:
            integers.update(cell for cell in row if re.fullmatch(r"[+−-]?(?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)", cell))
            row_label = count_label(row[0])
            if row_label or any(labels):
                labeled_rows.append(" | ".join(
                    (label or (row_label if i else "")) + value
                    for i, (label, value) in enumerate(zip(labels, row))))
    return "\n".join(labeled_rows), integers


def _report_store():
    """Imported when a tool runs: importing the report service here, while the tool registry loads,
    builds the workflow step registry before the imputation methods have registered themselves."""
    from ..report_store import list_ai_reports
    from ..repository.run_repository import _resolve_run_root
    from ..services import manual_reports
    return SimpleNamespace(list_ai_reports=list_ai_reports, resolve=_resolve_run_root, manual=manual_reports)


def validate_report_intent(project_root, intent):
    from .report_intent import selection
    store = _report_store()
    run = store.resolve(str(project_root), intent["run_id"])
    selection(intent, store.manual.build_manual_report_draft(run),
              store.manual.list_manual_reports(run), store.list_ai_reports(run))


def report_read_tool(project_root, *, session_id: str) -> ToolDefinition:
    def read_reports(arguments: dict[str, Any], context) -> dict[str, Any]:
        if context.session_id != session_id:
            raise ToolVisibleError("REPORT_SESSION_MISMATCH: use the current session's tools.")
        store = _report_store()
        run_root = store.resolve(str(project_root), arguments["run_id"])
        written = store.manual.list_manual_reports(run_root)
        generated = store.list_ai_reports(run_root)
        versions = sorted([*map(_version, written), *map(_generated, generated)],
                          key=lambda item: str(item["created_at"]), reverse=True)
        intent = getattr(context, "metadata", {}).get("report_intent")
        wanted = arguments.get("report_id")
        chosen = next((r for r in [*written, *generated] if r.get("id") == wanted), None) if wanted else None
        if wanted and chosen is None:
            saved, unlisted = head((item["report_id"] for item in versions), 16)
            raise ToolVisibleError(f"REPORT_NOT_FOUND: no version {wanted} in this run. Saved versions: "
                                   + (json.dumps(saved) if saved else "none") + (f" and {unlisted} more" if unlisted else "")
                                   + ". Omit report_id to read the newest version, or the draft built from the run's "
                                   "computed evidence when none is saved.")
        try:
            draft = store.manual.build_manual_report_draft(run_root)
        except WorkbenchAPIError as exc:
            saved, unlisted = head((item["report_id"] for item in versions), 16)
            raise ToolVisibleError(
                f"REPORT_DRAFT_UNAVAILABLE {exc.code}: {exc.message} This run's report draft cannot be built, so "
                "read_reports cannot read it. Read the computed results directly with inspect_result_summary or "
                "inspect_operation_artifact" + (f"; saved report versions: {json.dumps(saved)}" if saved else "")
                + (f" and {unlisted} more" if unlisted else "")
                + ". Sending the same call again gives the same refusal.") from exc
        if intent:
            from ..report_quality import JOURNAL_MIN_CJK_CHARACTERS, JOURNAL_MIN_LATIN_WORDS, JOURNAL_REQUIRED_SECTIONS
            from .report_intent import selection
            if wanted and wanted != intent.get("report_id"):
                raise ToolVisibleError("REPORT_VERSION_MISMATCH: read the version selected by the person.")
            latest, evidence = selection(intent, draft, written, generated)
            return {"report_standard": intent["report_standard"], "required_sections": list(JOURNAL_REQUIRED_SECTIONS),
                    "minimum_latin_words": JOURNAL_MIN_LATIN_WORDS, "minimum_cjk_characters": JOURNAL_MIN_CJK_CHARACTERS,
                    "text_omitted": max(0, len(latest["text"]) - _MAX_TEXT) if latest else 0,
                    "report_id": intent.get("report_id"), "text": (latest["text"][:_MAX_TEXT] if latest else ""),
                    "facts": [_fact(f) for f in evidence["facts"]], "figures": evidence["figures"],
                    "limitations": draft["limitations"]}
        newest_id = versions[0]["report_id"] if versions else None
        latest = chosen or next((r for r in [*written, *generated] if r["id"] == newest_id), None)
        text = latest["text"] if latest else draft["text"]
        evidence = next((r for r in written if r["source_fingerprint"] == draft["source_fingerprint"]), draft)
        if chosen and "source_fingerprint" in chosen:
            evidence = chosen
        facts = sorted(evidence["facts"], key=_fact_priority)
        return {"versions": versions, "evidence_changed": bool(written) and written[0]["source_fingerprint"] != draft["source_fingerprint"],
                "report_id": latest.get("id") if latest else None, "title": (latest or draft).get("title"),
                "facts": [_fact(fact) for fact in facts[:_MAX_FACTS]],
                "facts_omitted": max(0, len(facts) - _MAX_FACTS),
                "text": text[:_MAX_TEXT], "text_omitted": max(0, len(text) - _MAX_TEXT),
                "limitations": (latest or draft).get("limitations", draft["limitations"])}

    return ToolDefinition(
        tool_id="read_reports", version="v1", side_effect="none",
        scope_requirements=("project",), max_output_budget=48_000,
        description="Read a run's report: every saved version, the text of the newest or a named one (a draft from the "
                    "computed evidence when none is saved), and the facts it can cite. A value in report text is written "
                    "as its marker, [[v:<fact id>]]. Sample sizes use the fitted model's model/nobs fact and its recorded basis.",
        input_schema={"type": "object", "required": ["run_id"], "additionalProperties": False, "properties": {
            "run_id": _RUN_ID, "report_id": {"type": "string", "minLength": 1, "maxLength": 200}}},
        handler=read_reports)


def report_save_tool(project_root, *, session_id: str) -> ToolDefinition:
    def save_report_version(arguments: dict[str, Any], context) -> dict[str, Any]:
        if context.session_id != session_id:
            raise ToolVisibleError("REPORT_SESSION_MISMATCH: use the current session's tools.")
        store = _report_store()
        run_root = store.resolve(str(project_root), arguments["run_id"])
        repository = JsonlSessionRepository(Path(project_root) / "workbench")
        message_types = frozenset({"message", "custom_message"})
        messages = [entry.payload for entry in repository.get_branch(session_id, payload_entry_types=message_types)
                    if entry.entry_type in message_types]
        prose = _MARKER.sub("", arguments["text"])
        if "[v:" in prose:
            raise ToolVisibleError("REPORT_MARKER_MALFORMED: a value marker has two brackets on each side, [[v:<fact id>]]. "
                                   "Nothing was saved.")
        count_text, table_integers = _table_evidence(arguments["text"])
        findings = numeric_grounding.check(prose, messages)
        unverified = [finding.text for finding in findings if finding.kind != "group_comparison"]
        problems = []
        if unverified:
            problems.append("REPORT_NUMBER_UNVERIFIED: these numbers are in no result of this conversation: "
                            + listed(unverified, 12) + ". Read them first, or write them as [[v:<fact id>]].")
        try:
            draft = store.manual.build_manual_report_draft(run_root)
            written = store.manual.list_manual_reports(run_root)
            # A revision keeps its parent's evidence; after the evidence changes, a new report starts.
            parent = next((r for r in written if r["source_fingerprint"] == draft["source_fingerprint"]), None)
            evidence = parent or draft
            intent = getattr(context, "metadata", {}).get("report_intent")
            if intent:
                from .report_intent import selection, validate_text
                chosen, evidence = selection(intent, draft, written, store.list_ai_reports(run_root))
                parent = chosen if chosen and "source_fingerprint" in chosen else None
                validate_text(arguments["text"], evidence)
            if count_text or unverified:
                from ..services.manual_report_text import agent_sample_size_error, model_sample_size_bases
                bases = model_sample_size_bases(draft["facts"], run_root.name)
                body = "\n".join((arguments["text"], count_text)) if unverified else count_text
                issue = agent_sample_size_error(arguments["title"], body, {f["id"]: f for f in evidence["facts"]},
                                                run_root.name, bases, require_model_id=len(bases) > 1)
                if issue:
                    problems.append(f"REPORT_SAMPLE_SIZE_UNBOUND: {issue}")
            if table_integers:
                observed = numeric_grounding.evidence_from_messages(messages)
                unsupported = [str(literal)[:80] for literal in sorted(table_integers)
                               if not observed.supports_integer(Decimal(literal.replace(",", "").replace("−", "-")))]
                if unsupported:
                    problems.append("REPORT_NUMBER_UNVERIFIED: no result supports table values "
                                    + listed(unsupported, 12) + ".")
            if problems:
                raise ToolVisibleError(" ".join(problems) + (
                    " Nothing was saved; correct every problem listed here in one revision." if len(problems) > 1 else ""))
            saved = store.manual.save_manual_report(run_root, store.manual.ManualReportRequest(
                id=f"mrpt_{uuid4().hex}", source_fingerprint=draft["source_fingerprint"], title=arguments["title"],
                text=arguments["text"], parent_report_id=parent["id"] if parent else None,
                fact_ids=[fact["id"] for fact in evidence["facts"]],
                figure_ids=[figure["artifact_id"] for figure in evidence["figures"]]), author="agent")
        except WorkbenchAPIError as exc:
            raise ToolVisibleError(" ".join([*problems, f"{exc.code}: {exc.message}"])) from exc
        record = saved["record"]
        return {"saved": True, **({"report_standard": "journal_full_v1", "source_report_id": intent.get("report_id")} if intent else {}),
                "report_id": record["id"], "revision_number": record["revision_number"],
                "note": "The person sees this version in Report review; earlier versions stay available."}

    return ToolDefinition(
        tool_id="save_report_version", version="v1", side_effect="report_version",
        scope_requirements=("project", "chain"), max_output_budget=2_000,
        description="Save report text as a new version of this run's report, when the person asks to write or revise it. "
                    "Start from read_reports. Use headings, paragraphs, bullets and rectangular Markdown tables. Show results through "
                    "[[v:<fact id>]] markers. For a sample size, put the fitted model's model/nobs marker in the body. "
                    "Use the recorded nobs_basis for its label, such as units for unit-based estimates. "
                    "With multiple models, put the corresponding model/id marker on the same line as each sample size. "
                    "Other numbers must already be in a result you received. The person sees the new version in Report review.",
        input_schema={"type": "object", "required": ["run_id", "title", "text"], "additionalProperties": False, "properties": {
            "run_id": _RUN_ID, "title": {"type": "string", "minLength": 1, "maxLength": 300},
            "text": {"type": "string", "minLength": 1, "maxLength": 200_000}}},
        handler=save_report_version)

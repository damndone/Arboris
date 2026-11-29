"""Resolve the person's selected report evidence at admission, read and save."""
from ..report_quality import validate_report_quality
from ..services.manual_report_text import VALUE_MARKER, resolve
from .tools import ToolVisibleError


def selection(intent, draft, written, generated):
    if (intent["report_standard"] != "journal_full_v1" or intent["run_id"] != draft["run_id"]
            or intent["source_fingerprint"] != draft["source_fingerprint"]):
        raise ToolVisibleError("REPORT_SOURCE_CHANGED: reopen the selected run's current report evidence.")
    selected = {}
    for key, field, identity in (("facts", "fact_ids", "id"), ("figures", "figure_ids", "artifact_id")):
        inventory = {item[identity]: item for item in draft[key]}
        ids = intent[field]
        if len(ids) != len(set(ids)) or any(i not in inventory for i in ids):
            raise ToolVisibleError(f"REPORT_SELECTION_INVALID: select unique registered {key} in this snapshot.")
        selected[key] = [inventory[i] for i in ids]
    wanted = intent.get("report_id")
    chosen = next((item for item in [*written, *generated] if item["id"] == wanted), None)
    if wanted and chosen is None:
        raise ToolVisibleError("REPORT_VERSION_UNAVAILABLE: the selected version is absent from this run.")
    if chosen and "source_fingerprint" in chosen and (chosen["source_fingerprint"] != draft["source_fingerprint"]
            or any(chosen[k] != v for k, v in selected.items())):
        raise ToolVisibleError("REPORT_REVISION_SELECTION_CHANGED: a written revision must retain its evidence.")
    return chosen, selected


def validate_text(text, selected):
    by_id = {f["id"]: f for f in selected["facts"]}
    def citation(match):
        identity = resolve(match.group(1), by_id)
        if not identity:
            raise ToolVisibleError("REPORT_SELECTION_INVALID: a displayed value is outside the selected evidence.")
        value = by_id[identity]["value"]
        marker = f"[[c:{identity}]]"
        return f"{value} {marker}" if type(value) in (int, float) else marker
    # Validate numerical claims against their registered values before export formatting.
    quality = validate_report_quality(VALUE_MARKER.sub(citation, text), fact_ids=frozenset(by_id),
        fact_table=tuple(selected["facts"]), figure_ids=frozenset(f["artifact_id"] for f in selected["figures"]),
        report_standard="journal_full_v1", require_figure_markers=False)
    if not quality.is_exportable:
        issues = list(dict.fromkeys(v.code + ": " + v.message for v in quality.violations))
        raise ToolVisibleError("REPORT_QUALITY_INCOMPLETE: " + " / ".join(issues)[:2800])
    return quality.status

def has_saved_version(repository, session_id, command_id, intent):
    entries = repository.get_branch(session_id, payload_entry_types=frozenset({"tool_receipt"}))
    for entry in reversed(entries):
        if entry.entry_type != "tool_receipt" or entry.session_id != session_id:
            continue
        receipt = entry.payload
        if receipt["command_id"] != command_id or receipt["tool_id"] != "save_report_version":
            continue
        result = receipt["tool_result"]
        output = result.get("output") or {}
        if (result["ok"] and output.get("saved") and output.get("report_id")
                and output.get("report_standard") == intent["report_standard"]
                and output.get("source_report_id") == intent.get("report_id")):
            return True
    return False

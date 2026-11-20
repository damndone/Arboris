"""Publish the full-analysis delivery decision separately from the provider's words."""

from __future__ import annotations

import hashlib
import re

from .completion import _verification_scope, qualify_completion_claims
from .recovery import same_analysis_request


# Exact, case-sensitive contract of the evaluation driver and its historical tapes.
MARKERS = ("分析完成", "ANALYSIS COMPLETE")
STATUS_LINES = {"zh": "Workbench：分析完成", "en": "Workbench: ANALYSIS COMPLETE"}
_REPORT_GAPS = {"report:registered_nonempty", "report:result_sources"}


def model_marker_evidence(text):
    return {"model_marker": any(marker in text for marker in MARKERS),
            "model_response_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()}


def report_only(check):
    missing = set(check.get("missing") or ())
    return (check.get("status") == "partial" and bool(missing) and missing <= _REPORT_GAPS
            and (check.get("compose_report") or {}).get("operation_id") == "report.compose")


def applies_to_request(check, text):
    from .task_requirements import CONTINUATION
    continuing = bool(text and CONTINUATION.fullmatch(text.strip()))
    sources = check.get("analysis_request_sha256") or ()
    return check.get("scope") != "question" and (continuing or same_analysis_request(text, sources))


def decide(payload, language, *, current_request=True, await_review=False, review_blocked=False):
    """Render only a checked stop. Re-rendering on review or restart preserves original marker evidence."""
    check = payload.get("completion_check") or {}
    old = payload.get("analysis_completion") or {}
    state = {key: old[key] for key in ("model_marker", "model_response_sha256") if key in old}
    content = payload["content"].rstrip()
    if old.get("server_marker"):
        for line in STATUS_LINES.values():
            content = content.removesuffix("\n\n" + line).rstrip()
    report = check.get("assembled_report") or {}
    verified = (check.get("status") == "requirements_met" and check.get("missing") == []
                and all(isinstance(report.get(key), str) and report[key] for key in ("run_id", "artifact_id"))
                and isinstance(report.get("sha256"), str) and re.fullmatch("[0-9a-f]{64}", report["sha256"]))
    safe = (current_request and check.get("scope") != "question" and verified and not review_blocked
            and payload.get("stop_reason") == "stop" and not payload.get("tool_calls")
            and not payload.get("error") and not payload.get("numeric_check") and not payload.get("method_check"))
    if safe:
        if await_review:
            status = "awaiting_review"
        else:
            status = "completed"
            scope = _verification_scope(check, language)
            if scope.strip() not in content:
                content += scope
            content = content.rstrip() + "\n\n" + STATUS_LINES[language]
    else:
        status = "partial" if current_request else "out_of_scope"
        if check.get("scope") == "question":
            status = "question"
        if payload.get("numeric_check") or payload.get("method_check") or payload.get("error") or review_blocked:
            wording = "交付状态待核验" if language == "zh" else "delivery status unverified"
            content = qualify_completion_claims(content, wording)
    payload["content"] = content
    payload["analysis_completion"] = {**state, "status": status, "server_marker": status == "completed",
                                     **({"report": report} if verified else {})}

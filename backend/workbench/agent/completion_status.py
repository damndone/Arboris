"""Publish the full-analysis delivery decision separately from the provider's words."""

from __future__ import annotations

import hashlib
import re

from .completion import _verification_scope, qualify_completion_claims


# Exact, case-sensitive contract of the evaluation driver and its historical tapes.
MARKERS = ("分析完成", "ANALYSIS COMPLETE")
STATUS_LINES = {"zh": "Workbench：分析完成", "en": "Workbench: ANALYSIS COMPLETE"}
_REPORT_GAPS = {"report:registered_nonempty", "report:result_sources"}
_CONTINUE_ANALYSIS = re.compile(
    r"(?:please\s+)?(?:continue(?:\s+and\s+(?:complete|finish))?|resume|finish|complete)"
    r"\s+(?:(?:the|this|our|previous|original|remaining)\s+)*(?:analysis|research)(?:\s+and\s+(?:the\s+)?report)?"
    r"|(?:请)?(?:继续[，,\s]*(?:把)?|接着做|做完|完成)(?:(?:这项|该项|原来(?:的)?|这次|原|全部|完整)?"
    r"(?:分析|研究)(?:做完|完成)?)(?:和报告)?", re.I)
_DELIVERY_FOLLOWUP = re.compile(
    r"(?:when|once|after)\s+(?:it|everything|the (?:analysis|research))\s+(?:is\s+)?"
    r"(?:done|complete|completed|finished)[,\s]+(?:please\s+)?(?:reply|respond|summari[sz]e|give|provide)\b"
    r"|(?:全部|分析|研究)?(?:完成|结束)后[，,\s]*(?:请)?(?:回复|答复|总结|给出)", re.I)


def model_marker_evidence(text):
    return {"model_marker": any(marker in text for marker in MARKERS),
            "model_response_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest()}


def report_only(check):
    missing = set(check.get("missing") or ())
    return (check.get("status") == "partial" and bool(missing) and missing <= _REPORT_GAPS
            and (check.get("compose_report") or {}).get("operation_id") == "report.compose")


def _request_sources(check):
    sources = check.get("analysis_request_sha256")
    if (not isinstance(sources, (list, tuple)) or not sources or len(sources) > 9
            or not all(isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value) for value in sources)):
        return ()
    return sources


def applies_to_request(check, text):
    from ..canonical import sha256_canonical
    from .task_requirements import CONTINUATION

    sources = _request_sources(check)
    if check.get("scope") == "question" or not sources or not isinstance(text, str) or not text.strip():
        return False
    if re.search(r"停止|暂停|取消|\b(?:stop|pause|cancel)\b", text, re.I):
        return False
    if sha256_canonical(text) in sources or CONTINUATION.fullmatch(text.strip()):
        return True
    # Match an instruction to finish the same work. A request naming a new
    # population, specification or data source needs its own declaration.
    if re.search(r"[?？]|\b(?:only|instead)\b|(?:仅|只)(?:想|需|要|回答|告诉)", text, re.I):
        return False
    first, *remainder = re.split(r"[.!。！]+", text.strip(), maxsplit=1)
    return bool(_CONTINUE_ANALYSIS.fullmatch(first.strip())
                and (not remainder or not remainder[0].strip() or _DELIVERY_FOLLOWUP.match(remainder[0].strip())))


def request_bindings_overlap(saved, current):
    return bool(set(_request_sources(saved)).intersection(_request_sources(current)))


def same_delivery_request(saved, current, text):
    return (request_bindings_overlap(saved, current)
            and applies_to_request(saved, text) and applies_to_request(current, text))


def candidate_content(payload):
    content = payload["content"]
    if (payload.get("analysis_completion") or {}).get("server_marker"):
        for line in STATUS_LINES.values():
            content = content.rstrip().removesuffix("\n\n" + line)
    return content


def decide(payload, language, *, current_request=True, await_review=False, review_blocked=False):
    """Render only a checked stop. Re-rendering on review or restart preserves original marker evidence."""
    check = payload.get("completion_check") or {}
    unverified_answer = check.get("scope") == "question" and bool(payload.get("numeric_check"))
    if unverified_answer:
        check = {**check, "status": "partial",
                 "missing": list(dict.fromkeys([*check.get("missing", []), "question:answer_numbers_unverified"])),
                 "next_step": "Correct the final answer using the verified results."}
        payload["completion_check"] = check
    old = payload.get("analysis_completion") or {}
    state = {key: old[key] for key in ("model_marker", "model_response_sha256") if key in old}
    content = candidate_content(payload).rstrip()
    report = check.get("assembled_report") or {}
    verified = (check.get("status") == "requirements_met" and check.get("missing") == []
                and all(isinstance(report.get(key), str) and report[key] for key in ("run_id", "artifact_id"))
                and isinstance(report.get("sha256"), str) and re.fullmatch("[0-9a-f]{64}", report["sha256"]))
    safe = (current_request and _request_sources(check) and check.get("scope") != "question" and verified and not review_blocked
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
            missing_receipt = check.get("recovery_scope") == "focused_evidence" and bool(check.get("missing"))
            status = "partial" if unverified_answer or missing_receipt else "question"
        if payload.get("numeric_check") or payload.get("method_check") or payload.get("error") or review_blocked:
            wording = "交付状态待核验" if language == "zh" else "delivery status unverified"
            content = qualify_completion_claims(content, wording)
    payload["content"] = content
    payload["analysis_completion"] = {**state, "status": status, "server_marker": status == "completed",
                                     **({"report": report} if verified else {})}

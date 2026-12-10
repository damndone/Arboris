"""What a fit's own checks found, carried with the fit so the Agent sees it in the turn it fits.

The check library has already judged each fit when the run finishes (``checks_<model_id>.json``).
Before this, the Agent saw those judgements only when it asked for them with
inspect_result_summary or inspect_diagnostics. This projects them, and a numeric self-check of the
returned estimates, into the receipt. It reads only files the run wrote, never the data, and
changes no judgement: a fit with a failing check stays a valid, citable fit.
"""
from __future__ import annotations

import json
import math
from collections import Counter
from pathlib import Path
from typing import Any
from .bounds import listed

ATTENTION = ("fails", "needs_reason", "caution")
SUMMARY_CHARS = 160
MODEL_BYTES = 600
RECEIPT_BYTES = 1536
FIELD = "checks_needing_attention"
UNUSABLE_INFERENCE = "This fit's standard errors, tests and intervals are not usable."


def _size(value: Any) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str).encode())


def _number(value: Any) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _numeric_findings(model: dict[str, Any]) -> list[dict[str, Any]]:
    not_finite, zero_error, outside = [], [], []
    for row in model.get("coefficients") or ():
        if not isinstance(row, dict) or not isinstance(row.get("term"), str):
            continue
        estimate, error = _number(row.get("estimate")), _number(row.get("std_error"))
        lower, upper = _number(row.get("ci_lower")), _number(row.get("ci_upper"))
        values = [value for value in (estimate, error, lower, upper) if value is not None]
        if any(not math.isfinite(value) for value in values):
            not_finite.append(row["term"])
        elif error == 0:
            zero_error.append(row["term"])
        elif None not in (estimate, lower, upper) and not lower <= estimate <= upper:
            outside.append(row["term"])
    findings = []
    if not_finite:
        findings.append({"check_id": "estimates.finite", "status": "fails",
                         "summary": "Non-finite estimate, standard error or interval for: " + listed(not_finite, 6)})
    if zero_error:
        findings.append({"check_id": "estimates.standard_error_positive", "status": "caution",
                         "summary": "Standard error exactly zero for: " + listed(zero_error, 6)})
    if outside:
        findings.append({"check_id": "estimates.interval_contains_estimate", "status": "caution",
                         "summary": "The interval does not contain the estimate for: " + listed(outside, 6)})
    return findings


def _library_checks(run_root: Path, model_id: str) -> list[dict[str, Any]]:
    path = run_root / "model_results" / f"checks_{model_id}.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    checks = payload.get("checks") if isinstance(payload, dict) else None
    return [item for item in checks or () if isinstance(item, dict) and isinstance(item.get("status"), str)]


def _item(check: dict[str, Any]) -> dict[str, Any]:
    item = {"check_id": str(check.get("check_id") or "")[:60], "status": check["status"],
            "summary": str(check.get("summary") or "")[:SUMMARY_CHARS]}
    if isinstance(check.get("remedy"), str) and check["remedy"]:
        item["remedy"] = str(check["remedy"])[:SUMMARY_CHARS]
    return item


def fit_attention(run_root: Path, model: dict[str, Any]) -> dict[str, Any] | None:
    """The fit's checks that need attention, worst first, within MODEL_BYTES; None when all hold."""
    model_id, run_id = model.get("model_id"), model.get("run_id")
    if not isinstance(model_id, str) or not model_id or not isinstance(run_id, str) or not run_id:
        return None
    library = _library_checks(run_root, model_id)
    counts = Counter(check["status"] for check in library if check["status"] not in ATTENTION)
    flagged = [check for check in library if check["status"] in ATTENTION]
    items = [_item(check) for check in flagged] + _numeric_findings(model)
    if not items:
        return None
    items.sort(key=lambda item: ATTENTION.index(item["status"]))
    attention: dict[str, Any] = {"items": items}
    if counts:
        attention["other_checks"] = dict(sorted(counts.items()))
    suppressing = next((check for check in flagged if check.get("suppresses_inference") is True), None)
    if suppressing is not None:
        remedy = suppressing.get("remedy")
        attention["next_step"] = " ".join(part for part in (
            UNUSABLE_INFERENCE, str(remedy)[:SUMMARY_CHARS] if isinstance(remedy, str) else None) if part)
        for item in items:
            if item["check_id"] == str(suppressing.get("check_id") or "")[:60]:
                item.pop("remedy", None)
    read_with = f"inspect_diagnostics with owner_run_id {run_id}, op_node_id model:{model_id}"
    while _size(attention) > MODEL_BYTES and len(attention["items"]) > 1:
        attention["items"] = attention["items"][:-1]
        attention["items_not_shown"] = attention.get("items_not_shown", 0) + 1
        attention["read_all_with"] = read_with
    if _size(attention) > MODEL_BYTES:
        attention.pop("other_checks", None)
    overflow = _size(attention) - MODEL_BYTES
    if overflow > 0:
        first = attention["items"][0]
        first["summary"] = first["summary"][:max(40, len(first["summary"]) - overflow)]
    return attention if _size(attention) <= MODEL_BYTES else None


def split_attention(models: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The models without their attention field, and each model's attention addressed by run and model."""
    stripped, attention = [], []
    for model in models:
        stripped.append({key: value for key, value in model.items() if key != FIELD})
        found = model.get(FIELD)
        if isinstance(found, dict) and isinstance(found.get("items"), list):
            attention.append({"run_id": model.get("run_id"), "model_id": model.get("model_id"), **found})
    return stripped, attention


def receipt_attention(attention: list[dict[str, Any]]) -> list[dict[str, Any]] | None:
    """The receipt's fit_checks within RECEIPT_BYTES: all of it, else only failing checks, else nothing."""
    if attention and _size(attention) > RECEIPT_BYTES:
        attention = [{**entry, "items": [item for item in entry["items"] if item.get("status") == "fails"],
                      "read_all_with": f"inspect_diagnostics with owner_run_id {entry['run_id']}, "
                                       f"op_node_id model:{entry['model_id']}"}
                     for entry in attention]
        attention = [entry for entry in attention if entry["items"]]
    return attention if attention and _size(attention) <= RECEIPT_BYTES else None


FIT_CHECKS_LINE = "Fit checks needing attention (each fit's own checks; read them all with inspect_diagnostics): "


def published_attention(results: Any, estimates: Any) -> tuple[Any, Any, list[dict[str, Any]]]:
    """The workflow results and refit estimates without their attention fields, and every fit's attention.

    A step that does not fit the outcome message's room is named, not shown; its fits' checks must
    still reach the Agent, so they are gathered from every step before any is left out.
    """
    attention: list[dict[str, Any]] = []

    def stripped(value: Any) -> Any:
        if not isinstance(value, dict) or not isinstance(value.get("models"), list):
            return value
        models, found = split_attention([model for model in value["models"] if isinstance(model, dict)])
        attention.extend(found)
        return {**value, "models": models}

    if isinstance(results, list):
        results = [{**step, "model_estimates": stripped(step["model_estimates"])}
                   if isinstance(step, dict) and "model_estimates" in step else step for step in results]
    return results, stripped(estimates), attention


def fit_checks_line(attention: list[dict[str, Any]]) -> str | None:
    """The outcome message's line carrying every fit's attention, within the receipt budget."""
    kept = receipt_attention(attention)
    return FIT_CHECKS_LINE + json.dumps(kept, ensure_ascii=False, separators=(",", ":")) if kept else None


def read_fit_checks(content: str) -> list[dict[str, Any]] | None:
    """The fit checks an outcome message published, when they are well formed and within budget."""
    for line in content.split("\n"):
        if not line.startswith(FIT_CHECKS_LINE):
            continue
        try:
            found = json.loads(line[len(FIT_CHECKS_LINE):])
        except ValueError:
            return None
        well_formed = isinstance(found, list) and found and all(
            isinstance(entry, dict) and isinstance(entry.get("run_id"), str) and isinstance(entry.get("model_id"), str)
            and isinstance(entry.get("items"), list) and entry["items"]
            and all(isinstance(item, dict) and item.get("status") in ATTENTION for item in entry["items"])
            for entry in found)
        return found if well_formed and _size(found) <= RECEIPT_BYTES else None
    return None

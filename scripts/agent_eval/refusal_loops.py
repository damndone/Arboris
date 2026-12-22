"""Rank the refusals recorded on provider tapes by the calls they wasted in repeats.

Reads recorded tapes only (zero provider calls). A refusal is repeated when the next call of the
same tool is refused again (any signature), before any accepted call of that tool. A refusal is copyable when it carries a structured
correction the Agent can send back. The ranking shows every refusal class at once, across all
rounds given, so a batch of general fixes can be checked before any live round.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import gzip
import json
from pathlib import Path
import re

CORRECTION_KEYS = frozenset({
    "corrected_changes", "replacement_ref", "evidence_corrections", "keep_steps", "example_arguments_patch",
    "completion_refs", "corrected_arguments", "suggested_arguments", "valid_values", "update_plan",
})
_VOLATILE = re.compile(r"\b\w*\d\w*\b|'[^']*'|\"[^\"]*\"|\bstep \w+")


def _json(text: str):
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return None


def refusal(content) -> dict | None:
    """The refusal payload of a tool result, or None when the call was accepted."""
    body = content if isinstance(content, dict) else _json(content if isinstance(content, str) else json.dumps(content))
    if not isinstance(body, dict):
        return None
    output = body.get("output")
    if body.get("ok") is False:
        return body
    if isinstance(output, dict) and (isinstance(output.get("error"), str) or output.get("saved") is False):
        return output
    if body.get("bounded_recovery"):
        return body
    return None


def _message(payload: dict) -> str:
    details = payload.get("error_details")
    if isinstance(details, list) and details and isinstance(details[0], dict):
        detail = details[0]
        return str(detail.get("message") or detail.get("constraint") or detail)
    if isinstance(payload.get("error"), str) and payload["error"] not in ("invalid_tool_arguments",):
        return payload["error"]
    if payload.get("bounded_recovery"):
        return "bounded_recovery: " + str(payload["bounded_recovery"].get("reason", ""))
    return str(payload.get("error_code") or payload.get("error") or "")


def signature(tool: str, payload: dict) -> str:
    code = payload.get("error_code")
    text = _VOLATILE.sub("#", _message(payload))[:90]
    return f"{tool} | {code + ' | ' if isinstance(code, str) else ''}{text}"


def copyable(payload: dict) -> bool:
    def walk(value, depth=0):
        if depth > 4:
            return False
        if isinstance(value, dict):
            return any(key in CORRECTION_KEYS or walk(item, depth + 1) for key, item in value.items())
        if isinstance(value, list):
            return any(walk(item, depth + 1) for item in value[:20])
        return False
    return walk(payload)


def _last_request(tape: Path) -> dict | None:
    opener = gzip.open if tape.suffix == ".gz" else open
    last = None
    with opener(tape, "rt") as handle:
        for line in handle:
            row = _json(line)
            if not isinstance(row, dict) or row.get("status") != 200:
                continue
            request = row.get("request")
            request = _json(request) if isinstance(request, str) else request
            if isinstance(request, dict) and request.get("messages"):
                last = request
    return last


def calls(messages: list[dict]):
    """(tool name, refusal payload or None) for every answered tool call, in order."""
    results = {m.get("tool_call_id"): m.get("content") for m in messages if m.get("role") == "tool"}
    for message in messages:
        for call in message.get("tool_calls") or ():
            name = (call.get("function") or {}).get("name", "?")
            if call.get("id") in results:
                yield name, refusal(results[call["id"]])


def scan(roots: list[Path]):
    stats = defaultdict(lambda: {"total": 0, "repeated": 0, "copyable": 0, "tasks": set(), "sample": ""})
    tapes = sorted({tape for root in roots for pattern in ("provider_tape.jsonl", "provider_tape.jsonl.gz")
                    for tape in root.rglob(pattern)})
    totals = Counter()
    for tape in tapes:
        request = _last_request(tape)
        if request is None:
            continue
        task = tape.parent.name
        totals["tapes"] += 1
        previous: dict[str, bool] = {}
        for tool, payload in calls(request["messages"]):
            totals["calls"] += 1
            if payload is None:
                previous[tool] = False
                continue
            key = signature(tool, payload)
            entry = stats[key]
            entry["total"] += 1
            entry["copyable"] += copyable(payload)
            entry["tasks"].add(task)
            entry["sample"] = entry["sample"] or json.dumps(payload, ensure_ascii=False)[:300]
            if previous.get(tool):
                entry["repeated"] += 1
                totals["repeated"] += 1
            totals["refusals"] += 1
            previous[tool] = True
    return totals, stats


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("roots", nargs="+", type=Path)
    parser.add_argument("--top", type=int, default=30)
    parser.add_argument("--json", type=Path, help="also write the full ranking here")
    args = parser.parse_args(argv)
    totals, stats = scan(args.roots)
    ranked = sorted(stats.items(), key=lambda item: (-item[1]["repeated"], -item[1]["total"], item[0]))
    print(f"tapes {totals['tapes']}, tool calls {totals['calls']}, refusals {totals['refusals']}, "
          f"repeated refusals {totals['repeated']}")
    for key, entry in ranked[:args.top]:
        print(f"{entry['repeated']:4d} repeated {entry['total']:4d} total {entry['copyable']:4d} copyable "
              f"{len(entry['tasks']):3d} tasks  {key}")
    if args.json:
        args.json.write_text(json.dumps([{**entry, "signature": key, "tasks": sorted(entry["tasks"])}
                                         for key, entry in ranked], ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Re-read the hash-pinned A01 sentinel recordings offline. --json emits per-exchange evidence."""
from __future__ import annotations

import argparse
from collections import Counter, deque
from contextlib import contextmanager
import gzip
import hashlib
import json
from itertools import combinations
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SOURCE = ROOT.parent / "workbench-v1.9.1/local/agent-eval"
MANIFEST = ROOT / "docs/superpowers/evaluations/2026-11-20-v1.9.2-a0-replay.json"
DEV = Path("m5-dev-nvidia-de0dfba3-five-20261120/nvidia/tasks")
AUTO = Path("nvidia-auto-de0dfba3-panel-20261120/tasks")
QR = Path("candidate-de0dfba3-qr55-20261120/qr55/qrdata40/ask")
FIXED = [DEV / f"binary_logit.{variant}" for variant in ("goal.r1", "open.r1", "open.r2", "open.r3", "specific.r1")]
FIXED.append(AUTO / "panel_fe.specific.r1")
FIXED.extend(QR / f"qrdata.{n}" / "tasks" / f"qrdata.{n}.r1" for n in ("108", "355", "368", "380"))


def encoded(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def open_tape(path: Path):
    return gzip.open(path, "rb") if path.suffix == ".gz" else path.open("rb")


def tape_digest(path: Path, *, request_pins=None) -> str:
    checksum = hashlib.sha256()
    with open_tape(path) as stream:
        for line in stream:
            checksum.update(line)
            if request_pins is not None and not line.isspace():
                row = json.loads(line)
                if row.get("status") == 200:
                    request_pins.append({"request_sha256": row["request_sha256"]})
    return checksum.hexdigest()


def tool_results(entries: list) -> dict:
    """Count a call once across the receipt and assistant-history tool message."""
    results = {}
    emitted = []
    for number, entry in enumerate(entries, 1):
        kind, payload = entry["entry_type"], entry["payload"]
        if kind == "message" and payload.get("role") == "assistant":
            emitted.extend(call["tool_call_id"] for call in payload.get("tool_calls", []))
        if kind == "tool_receipt":
            result, tool = payload["tool_result"], payload["tool_id"]
        elif kind == "message" and payload.get("role") == "tool":
            result, tool = json.loads(payload["content"]), payload["name"]
        else:
            continue
        call = payload["tool_call_id"]
        if not isinstance(result.get("ok"), bool):
            raise ValueError(f"missing tool outcome at entry {number}")
        previous = results.get(call)
        if previous and (previous["result"] != result or previous["tool"] != tool):
            raise ValueError(f"tool receipt and message disagree at entry {number}")
        if previous is None or kind == "tool_receipt":
            results[call] = {"result": result, "tool": tool, "entry": number}
    if Counter(emitted) != Counter(results.keys()):
        raise ValueError("emitted tool call IDs and recorded results differ")
    return results


CAUSES = (
    ("broken JSON", "malformed_json"),
    ("'proposal_ref' was unexpected", "legacy_proposal_ref"),
    ("Bind the exact proposal", "unbound_plan_step"),
    ("'target' is a required property", "missing_envelope"),
    ("'preconditions' is a required property", "missing_preconditions"),
    ("greater than the maximum", "limit_exceeded"),
    ("Additional properties are not allowed", "unexpected_field"),
    ("ACTIVE_HEAD_MISMATCH", "incorrect_head"),
    ("compares groups; paired_columns", "wrong_paired_test"),
    ("data.subset spec is missing required field(s): columns", "subset_columns"),
    ("each model branch requires a branch_id", "missing_branch_id"),
    ("did requires entity_col and time_col", "did_panel_identity"),
    ("does not declare a source", "missing_workflow_source"),
    ("it must be one of inputs", "undeclared_recipe_input"),
)


def refusal_cause(result: dict) -> str:
    message = result["error_details"][0]["message"]
    for text, cause in CAUSES:
        if text in message:
            return cause
    raise ValueError(f"unclassified refusal: {message}")


def response_calls(raw: str) -> list[tuple[str, str]]:
    """SSE tool-call fragments are indexed within one response, including batched inspection."""
    calls = {}
    for line in raw.split("\n"):
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if not data or data == "[DONE]":
            continue
        for choice in json.loads(data).get("choices", []):
            for part in (choice.get("delta") or {}).get("tool_calls") or []:
                call = calls.setdefault(part["index"], ["", ""])
                call[0] += part.get("id") or ""
                call[1] += (part.get("function") or {}).get("name") or ""
    return [tuple(calls[k]) for k in sorted(calls)]


def measure_request(row: dict) -> dict:
    request = row["request"]
    wire = encoded(request)
    if len(wire) != row["request_bytes"] or digest(wire) != row["request_sha256"]:
        raise ValueError("wire length or SHA-256 disagrees with recorder")
    sizes = Counter()
    if "tools" in request:
        sizes["tools"] = len(encoded(request["tools"]))
    for message in request["messages"]:
        sizes[message["role"]] += len(encoded(message))
    sizes["envelope"] = len(wire) - sum(sizes.values())
    usage = row.get("usage") or {}
    return {"bytes": dict(sizes), "prompt": usage.get("prompt_tokens"),
            "cached": (usage.get("prompt_tokens_details") or {}).get("cached_tokens"),
            "completion": usage.get("completion_tokens"),
            "reasoning": (usage.get("completion_tokens_details") or {}).get("reasoning_tokens")}


def prefix_change(earlier: dict, later: dict) -> dict:
    old, new = earlier["messages"], later["messages"]
    shared = next((i for i, (a, b) in enumerate(zip(old, new)) if a != b), min(len(old), len(new)))
    return {"shared_messages": shared, "append_only": shared == len(old),
            "tools_changed": earlier.get("tools") != later.get("tools")}


def triggers(new_messages: list) -> list[str]:
    flags = []
    for message in new_messages:
        if message["role"] != "user":
            continue
        content = message.get("content") or ""
        if content.startswith(("请继续，把这项分析做完", "Please continue and finish the analysis")):
            flags.append("driver_nudge")
        elif content.startswith("Workbench: use the recorded decisions and execution receipts"):
            flags.append("approval_resume")
        elif content.startswith("The delivery gate still reports partial completion"):
            flags.append("delivery_gate")
    return flags


def action_kind(calls: list, reviewer: bool) -> str:
    names = {name for _, name in calls}
    if reviewer:
        return "review"
    if not names:
        return "answer"
    if "run_operation" in names:
        return "proposal"
    if "update_plan" in names:
        return "plan"
    if names & {"inspect_analysis_completion", "read_reports"}:
        return "completion_check"
    return "inspect"


def _nested_error(result: dict) -> bool:
    output = result.get("output")
    return result["ok"] and isinstance(output, dict) and bool(output.get("error"))


def qr_audit(source: Path) -> tuple[dict, str]:
    refusals, records, calls, nested = [], [], 0, 0
    for path in sorted((source / QR).glob("qrdata.*/tasks/qrdata.*/record.json")):
        content = path.read_bytes()
        record = json.loads(content)
        if path.parent.name != f"{record['task_id']}.r{record['repeat']}" or path.parents[2].name != record["task_id"]:
            raise ValueError(f"unexpected QR recording identity: {path}")
        records.append([str(path.relative_to(source)), digest(content)])
        results = tool_results(record["conversation"]["entries"])
        calls += len(results)
        for order, (call_id, info) in enumerate(results.items(), 1):
            result = info["result"]
            nested += _nested_error(result)
            if result["ok"] is False:
                refusals.append({"id": path.parent.name, "entry": info["entry"], "call": order, "call_id": call_id,
                                 "cause": refusal_cause(result), "error": result["error"], "tool": info["tool"],
                                 "detail": result["error_details"][0]["message"]})
    return {"positions": len(records), "calls": calls, "nested_errors": nested, "refusals": refusals,
            "record_hashes": records}, digest(encoded(records))


def recording_path(directory: Path) -> Path:
    paths = [p for p in (directory / "provider_tape.jsonl", directory / "provider_tape.jsonl.gz") if p.is_file()]
    if len(paths) != 1:
        raise ValueError(f"expected exactly one tape in {directory}")
    return paths[0]


@contextmanager
def replay_position(source: Path, position_id: str, *, request_log: Path | None = None):
    """Install the existing offline provider for one position after checking both raw sources.

    Use the original recorded mode, execution policy, seed, prompt and project rules.
    The optional log belongs in the caller's new replay output, never in the source round.
    """
    from agent_eval.recorder import provider_tape

    pins = json.loads(MANIFEST.read_bytes())["positions"]
    pin = next((item for item in pins if item["id"] == position_id), None)
    if pin is None:
        raise ValueError(f"{position_id} is not in the fixed set")
    directory = source / pin["directory"]
    path = recording_path(directory)
    if request_log is not None and request_log.resolve().is_relative_to(source.resolve()):
        raise ValueError("a replay cannot write to the source rounds")
    requests = deque()
    with (directory / "record.json").open("rb") as record:
        if (hashlib.file_digest(record, "sha256").hexdigest() != pin["record_sha256"]
                or tape_digest(path, request_pins=requests) != pin["tape_sha256"]):
            raise ValueError(f"raw evidence changed for {position_id}")
    if len(requests) != pin["requests"]:
        raise ValueError(f"answered exchange count changed for {position_id}")
    with provider_tape(directory / "provider_tape.jsonl", mode="replay", answered_only=True, request_log=request_log) as tape:
        tape.queue = requests
        yield tape


def _position(source: Path, relative: Path) -> tuple[dict, dict, dict]:
    directory = source / relative
    tape = recording_path(directory)
    record_bytes = (directory / "record.json").read_bytes()
    record = json.loads(record_bytes)
    if directory.name != f"{record['task_id']}.r{record['repeat']}":
        raise ValueError(f"unexpected recorded position: {relative}")
    conversation = record["conversation"]
    results = tool_results(conversation["entries"])
    requests, transitions, seen = [], [], set()
    first, previous, primary = {}, {}, {}
    after_refusal = False
    tape_hash = hashlib.sha256()
    with open_tape(tape) as stream:
        for number, line in enumerate(stream, 1):
            tape_hash.update(line)
            row = json.loads(line)
            if row["task"] != directory.name or row["status"] != 200 or "event-stream" not in row["content_type"]:
                raise ValueError(f"unexpected exchange identity or transport at {relative}:{number}")
            request = row["request"]
            measured = measure_request(row)
            messages = request["messages"]
            if previous:
                transitions.append({"request": number, **prefix_change(previous, request)})
            if not first:
                first = request
            reviewer = messages[0]["content"].startswith("You are Arboris research reviewer")
            start = prefix_change(primary, request)["shared_messages"] if primary and not reviewer else 0
            flags = triggers(messages[start:]) if not reviewer else []
            if after_refusal:
                flags.append("after_refusal")
            calls = response_calls(row["response_raw"])
            refused = []
            nested = []
            for call, name in calls:
                if call in seen or call not in results or results[call]["tool"] != name:
                    raise ValueError(f"wire call not uniquely matched to its receipt at {relative}:{number}")
                seen.add(call)
                result = results[call]["result"]
                if result["ok"] is False:
                    refused.append(call)
                elif _nested_error(result):
                    nested.append(call)
            action = action_kind(calls, reviewer)
            category = {"inspect": "read", "completion_check": "finish", "review": "finish",
                        "answer": "finish"}.get(action, action)
            if "after_refusal" in flags:
                category = "retry"
            elif flags:
                category = "resume"
            requests.append({**measured, "n": number, "sha256": row["request_sha256"], "elapsed_s": row["elapsed_s"],
                             "tool_count": len(request.get("tools", [])), "calls": calls, "refused": refused,
                             "nested_errors": nested, "action": action, "category": category, "triggers": flags})
            previous = request
            if not reviewer:
                primary = request
            after_refusal = bool(refused)
    if seen != results.keys():
        raise ValueError(f"unpaired receipt at {relative}")
    pin = {"id": directory.name, "directory": str(relative), "requests": len(requests),
           "record_sha256": digest(record_bytes), "tape_sha256": tape_hash.hexdigest()}
    position = {"id": directory.name, "requests": requests, "prefix": transitions,
                "stop": conversation["stop_reason"], "marker": conversation["completed_marker"],
                "nudges": conversation["nudges"], "confirmations": len(conversation["confirmations"]),
                "plan_approvals": conversation["plan_approvals"]}
    return pin, position, first


def collect(source: Path) -> dict:
    qr, qr_hash = qr_audit(source)
    pins, positions, first = [], [], []
    for directory in FIXED:
        pin, position, request = _position(source, directory)
        pins.append(pin)
        positions.append(position)
        first.append((pin["id"], request))
    across = [{"positions": [a, b], **prefix_change(x, y)} for (a, x), (b, y) in combinations(first, 2)]
    return {"pins": {"qr_record_set_sha256": qr_hash, "positions": pins}, "qr": qr,
            "positions": positions, "first_request_pairs": across}


def verify_pins(observed: dict, expected: dict) -> None:
    if observed != expected:
        raise ValueError("sentinel identity, counts, or source SHA-256 changed")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE, help="v1.9.1 local/agent-eval root")
    parser.add_argument("--json", action="store_true", help="print per-request classifications and QR receipt references")
    args = parser.parse_args()
    data = collect(args.source)
    verify_pins(data["pins"], json.loads(MANIFEST.read_bytes()))
    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        qr = data["qr"]
        print(f"{qr['positions']} QR records, {len(qr['refusals'])}/{qr['calls']} refused")
        for position in data["positions"]:
            print(f"{position['id']} {len(position['requests'])} recorded requests")
        print(f"Verified {len(data['positions'])} replay positions. Derived evidence SHA-256 {digest(encoded(data))}")


if __name__ == "__main__":
    main()

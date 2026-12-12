"""Count tool receipts and subsequent operations separately, without scoring answers or inferring intent."""
from __future__ import annotations

from collections import Counter
import json
from pathlib import Path


def _proposal_scope(args):
    """A structural retry proxy, never proof of a correct answer or an unchanged estimand."""
    if not isinstance(args, dict) or not isinstance(target := args.get("target"), dict):
        return None
    changes = args.get("changes")
    steps = changes.get("steps") if isinstance(changes, dict) else None
    if not isinstance(steps, list) or not steps or not all(isinstance(step, dict) for step in steps):
        return None
    identity = (target.get("run_id"), target.get("node_ref"), args.get("operation_id"),
                *(step.get("operation_id") for step in steps))
    if all(isinstance(item, str) and item for item in identity):
        return identity


def observe(record):
    """Count only message receipts. The persisted tool_receipt is a second copy of the same outcome."""
    conversation = record.get("conversation") or {}
    counts = Counter(records=1)
    for field in ("user_actions", "nudges", "confirmations", "plan_approvals"):
        value = conversation.get(field)
        if type(value) is int:
            counts[field] = value
        elif isinstance(value, list):
            counts[field] = len(value)
    if record.get("status") != "ran":
        counts["incomplete_records"] += 1
    calls, pending, executions = {}, set(), {}

    def execution(ref, status):
        if not ref:
            counts["unlinked_executions"] += 1
        elif ref in executions:
            if executions[ref] != status:
                raise ValueError("Resolve conflicting terminal operation receipts before computing failure rates")
            return
        else:
            executions[ref] = status
        counts["execution_" + (status if status in ("completed", "failed") else "other")] += 1

    for entry in conversation.get("entries") or ():
        payload = entry["payload"]
        if entry["entry_type"] == "custom_message" and payload.get("name") == "workbench_operation_result":
            operation = payload.get("metadata") or {}
            execution(operation.get("operation_record_id"), operation.get("status"))
        if entry["entry_type"] != "message":
            continue
        if payload.get("role") == "user":
            pending.clear()
        elif payload.get("role") == "assistant":
            for call in payload.get("tool_calls") or ():
                calls[call.get("tool_call_id")] = call
                counts["emitted"] += 1
        if payload.get("role") != "tool":
            continue
        counts["tool_results"] += 1
        call = calls.pop(payload.get("tool_call_id"), {})
        name = payload.get("name")
        if not call or call.get("tool_id") != name:
            counts["unlinked"] += 1
            call = {}
        try:
            result = json.loads(payload["content"])
        except (ValueError, TypeError, KeyError):
            result = None
        if not isinstance(result, dict) or type(result.get("ok")) is not bool:
            counts["unparsed"] += 1
            continue
        output = result.get("output")
        output = output if isinstance(output, dict) else {}
        denied = output.get("denied") is True or result.get("error") in ("PermissionError", "permission_denied")
        if denied:
            counts["permission_denials"] += 1
        if not result["ok"]:
            counts["refused"] += 1
        if name not in ("update_plan", "run_operation"):
            continue
        operation = output.get("operation") or {}
        failed = bool(output.get("error")) or operation.get("status") == "failed"
        if name == "update_plan" and output.get("saved") is False:
            counts["plans_not_saved"] += 1
        if name == "run_operation":
            counts["operation_denials"] += int(denied)
            counts["operation_errors"] += int(failed)
            if output.get("executed") is True:
                execution(operation.get("record_id"), operation.get("status"))
        accepted = result["ok"] and not denied and not failed and (
            name != "update_plan" or output.get("saved") is True)
        if not counts[name]:
            counts["first_" + name] += 1
            counts["first_" + name + "_ok"] += int(accepted)
        counts[name] += 1
        key = _proposal_scope(call.get("arguments")) if name == "run_operation" else None
        if key and not denied:
            if not result["ok"] and key not in pending:
                counts["proposal_incidents"] += 1
                pending.add(key)
            elif accepted and key in pending and (
                    output.get("requires_confirmation") is True or output.get("executed") is True):
                pending.remove(key)
                counts["proposal_repairs"] += 1
    counts["unanswered"] = len(calls)
    return counts


def summarize(folder: Path):
    """Final task records only. Interrupted attempts and their charges stay in the provider ledgers."""
    from .replay_round import recording_paths

    totals = Counter()
    for path in recording_paths(folder).values():
        totals.update(observe(json.loads(path.read_bytes())))
    if not totals:
        raise ValueError("Select a recorded panel or focused task directory")
    return totals


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    print(json.dumps(summarize(parser.parse_args().folder), sort_keys=True))

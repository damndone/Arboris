"""Count tool receipts and subsequent operations separately, without scoring answers or inferring intent."""
from __future__ import annotations

from collections import Counter
import json
from pathlib import Path

from workbench.agent.operation_outcome import TERMINAL


def _review_key(proposal):
    fields = ("proposal_id", "operation_id", "session_id", "fingerprint")
    key = tuple(proposal.get(field) for field in fields)
    revision = proposal.get("revision")
    if type(revision) is int and all(isinstance(value, str) and value for value in key):
        return (*key, revision)


def _intent_scope(args):
    if not isinstance(args, dict) or not isinstance(args.get("intent"), dict):
        return None
    source = args.get("source")
    if isinstance(source, dict) and all(isinstance(value, str) and value for value in
            (source.get("run_id"), source.get("node_ref"), args["intent"].get("design"))):
        return json.dumps([source, args["intent"]], sort_keys=True, separators=(",", ":"))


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


def _bound_scope(proposal, intent):
    if not intent:
        return _proposal_scope(proposal)
    target = proposal.get("target") or {}
    research = (proposal.get("preconditions") or {}).get("research") or {}
    return _intent_scope({"source": {key: target.get(key) for key in ("run_id", "node_ref")},
                          "intent": research.get("intent")})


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
    awaiting, reviewed, repairs = {}, {}, {}

    def execution(ref, status, origin=None):
        if not ref:
            counts["unlinked_executions"] += 1
            return
        if executions.get(ref) in TERMINAL:
            if status in TERMINAL and executions[ref] != status:
                raise ValueError("Resolve conflicting terminal operation receipts before computing failure rates")
            return
        executions[ref] = status
        if status in TERMINAL and ref in reviewed:
            key, actor = reviewed[ref]
            if origin == key[:2] and key in awaiting:
                repairs[ref] = awaiting.pop(key), actor

    for entry in conversation.get("entries") or ():
        payload = entry["payload"]
        if entry["entry_type"] == "custom_message":
            if payload.get("message_type") == "operation_confirmation":
                confirmation = payload.get("confirmation") or {}
                key = _review_key(confirmation)
                ref = payload.get("operation_record_id")
                if key in awaiting and ref and confirmation.get("status") == "confirmed":
                    reviewed[ref] = key, confirmation.get("actor_type")
            elif payload.get("name") == "workbench_operation_result":
                operation = payload.get("metadata") or {}
                execution(operation.get("operation_record_id"), operation.get("status"),
                          (operation.get("proposal_id"), operation.get("operation_id")))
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
        permission_required = result.get("error") == "permission_required"
        if denied:
            counts["permission_denials"] += 1
        if permission_required:
            counts["permission_required"] += 1
        if not result["ok"]:
            counts["refused"] += 1
        if name not in ("update_plan", "run_operation"):
            continue
        operation = output.get("operation") or {}
        failed = bool(output.get("error")) or operation.get("status") == "failed"
        if name == "update_plan" and output.get("saved") is False:
            counts["plans_not_saved"] += 1
        if name == "update_plan" and any(b.get("code") == "PROJECT_OPERATION_DENIED"
                for b in (output.get("preflight") or {}).get("blockers", ())):
            counts["plans_policy_blocked"] += 1
        if name == "run_operation":
            counts["operation_denials"] += int(denied)
            counts["operation_errors"] += int(failed)
            if output.get("executed") is True:
                execution(operation.get("record_id"), operation.get("status"))
        accepted = result["ok"] and not denied and not permission_required and not failed and (
            name != "update_plan" or output.get("saved") is True)
        if not counts[name]:
            counts["first_" + name] += 1
            counts["first_" + name + "_ok"] += int(accepted)
        counts[name] += 1
        if name != "run_operation":
            continue
        args = call.get("arguments")
        prepare = args.get("prepare_only") if isinstance(args, dict) else None
        preflight = output.get("preflight")
        status = preflight.get("status") if isinstance(preflight, dict) else None
        if output.get("prepared") is True or prepare is True or prepare in ("True", "true"):
            counts["preparations"] += 1
            verdict = ("refused" if not accepted else status if status in ("ready", "blocked", "deferred")
                       else "unreported")
            counts["preparations_" + verdict] += 1
            continue
        submitted = accepted and status != "blocked" and (
            output.get("requires_confirmation") is True or output.get("executed") is True)
        if not counts["submissions"]:
            counts["first_submission"] += 1
            counts["first_submission_accepted"] += int(submitted)
        counts["submissions"] += 1
        counts["submissions_accepted"] += int(submitted)
        intent = _intent_scope(args)
        kind = "intent" if intent else "proposal"
        key = intent or _proposal_scope(args)
        if intent:
            counts["intent_submissions"] += 1
            counts["intent_accepted"] += int(submitted)
        if key and not denied and not permission_required:
            if not result["ok"] and key not in pending:
                counts[kind + "_incidents"] += 1
                pending.add(key)
            elif submitted and key in pending:
                pending.remove(key)
                counts[kind + "_repairs"] += 1
                if output.get("executed") is True and operation.get("record_id"):
                    repairs[operation["record_id"]] = kind, operation.get("actor_type")
                else:
                    proposal = output.get("proposal") or {}
                    if _bound_scope(proposal, intent) != key:
                        counts["repair_scope_unverified"] += 1
                    elif review := _review_key(proposal):
                        awaiting[review] = kind
    for ref, status in executions.items():
        counts["execution_" + (status if status in ("completed", "failed") else "other")] += 1
        if status == "completed" and ref in repairs:
            kind, actor = repairs[ref]
            counts[kind + "_repair_completed"] += 1
            if actor in ("user", "human_ui", "human_cli"):
                counts["repair_human_confirmed"] += 1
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

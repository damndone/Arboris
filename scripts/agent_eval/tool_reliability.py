"""Count tool receipts and subsequent operations separately, without scoring answers or inferring intent."""
from __future__ import annotations

from collections import Counter, deque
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
        return (*identity, json.dumps([target, changes], sort_keys=True, separators=(",", ":")))


def _bound_scope(proposal, intent):
    if not intent:
        return _proposal_scope(proposal)
    target = proposal.get("target") or {}
    research = (proposal.get("preconditions") or {}).get("research") or {}
    return _intent_scope({"source": {key: target.get(key) for key in ("run_id", "node_ref")},
                          "intent": research.get("intent")})


def _target_only_retry(messages, output):
    """Verify two isolated plan exchanges, not the correctness or eventual execution of the plan."""
    from jsonschema import Draft202012Validator
    from workbench.agent.completion import CONTRACT_SCHEMA
    from workbench.agent.completion_targets import contract_targets
    from workbench.agent.task_requirements import enforce

    original, refusal, retry, saved = messages
    command = saved.get("command_id")
    if (not command or any(p.get("command_id") != command for p in messages)
            or refusal.get("tool_call_id") == saved.get("tool_call_id")):
        return False
    submissions = []
    for request, response in ((original, refusal), (retry, saved)):
        calls = request.get("tool_calls") or ()
        if (request.get("role") != "assistant" or len(calls) != 1 or calls[0].get("tool_id") != "update_plan"
                or not response.get("tool_call_id") or calls[0].get("tool_call_id") != response["tool_call_id"]
                or not isinstance(calls[0].get("arguments"), dict)):
            return False
        submissions.append(calls[0]["arguments"])
    before, after = submissions
    plan = output.get("plan") or {}
    if (not isinstance(plan, dict) or plan.get("status") != "draft" or plan.get("version") != 1
            or plan.get("approved_version") is not None or (output.get("preflight") or {}).get("status") == "blocked"
            or not before.get("steps") or not before.get("question")
            or any(plan.get(k) != v for k, v in before.items() if k != "completion")):
        return False
    contract = plan.get("completion")
    requirements = plan.get("task_requirements") or {}
    if (not isinstance(requirements, dict) or requirements.get("status") != "verified"
            or not Draft202012Validator(CONTRACT_SCHEMA).is_valid(contract)):
        return False
    targets = contract_targets(contract)
    if (not targets or any(t["outcome"] == t["treatment"] for t in targets) or not requirements.get("estimands")
            or enforce(dict(contract, missing=[], status="requirements_met"), requirements,
                       source=contract["source"])["missing"]):
        return False
    added = {k: contract[k] for k in ("target", "targets") if k in contract}
    completion = {**before["completion"], **added}
    source = completion.get("source")
    return (isinstance(source, dict) and after == {**before, "completion": completion}
            and contract == {**completion, "source": {"sha256": contract["source"]["sha256"], **source}})


def observe(record, *, events=None):
    """Count paired message receipts. Legacy plan notices without a call ID are diagnostics only."""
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
    elif conversation.get("completed_marker") is True and conversation.get("stop_reason") == "completion_marker":
        messages = (e["payload"] for e in reversed(conversation.get("entries") or ()) if e["entry_type"] == "message")
        last = next(messages, {})
        turns = conversation.get("turns") or []
        receipt = last.get("analysis_completion") or {}
        if (turns and last.get("role") == "assistant" and not last.get("tool_calls")
                and last.get("content") and last["content"] == turns[-1].get("reply") and isinstance(receipt, dict)
                and isinstance(receipt.get("server_marker"), bool)):
            if receipt["server_marker"] and receipt.get("status") == "completed":
                counts["marker_with_server_completion"] += 1
            elif not receipt["server_marker"] and receipt.get("status") == "partial":
                counts["marker_with_partial_analysis"] += 1
            else:
                counts["marker_other_status"] += 1
        else:
            counts["marker_without_receipt"] += 1
    calls, pending, executions = {}, set(), {}
    awaiting, reviewed, repairs = {}, {}, {}
    adjacent = deque(maxlen=4)
    last_omission = None
    first_user = True

    def emit(kind, **fields):
        if events is not None:
            events.append({"kind": kind, "index": index, **fields})
            return events[-1]
        return {}

    def execution(ref, status, origin=None):
        if not ref:
            counts["unlinked_executions"] += 1
            return
        if executions.get(ref) in TERMINAL:
            if status in TERMINAL and executions[ref] != status:
                raise ValueError("Resolve conflicting terminal operation receipts before computing failure rates")
        else:
            executions[ref] = status
            if status in TERMINAL:
                emit("executed", tool="run_operation", status=status, record=ref)
        if status in TERMINAL and ref in reviewed:
            key, actor = reviewed[ref]
            if origin == key[:2] and key in awaiting:
                repairs[ref] = awaiting.pop(key), actor

    for index, entry in enumerate(conversation.get("entries") or ()):
        payload = entry["payload"]
        if entry["entry_type"] == "message":
            adjacent.append(payload)
        elif entry["entry_type"] not in {"turn_state", "design_advice_delivered", "tool_intent", "tool_receipt"}:
            adjacent.clear()
        if entry["entry_type"] == "custom_message":
            if payload.get("message_type") in ("operation_confirmation", "agent_plan_approved"):
                emit("approval", status=(payload.get("confirmation") or {}).get("status"),
                     record=payload.get("operation_record_id"))
            if payload.get("message_type") == "operation_confirmation":
                confirmation = payload.get("confirmation") or {}
                key = _review_key(confirmation)
                ref = payload.get("operation_record_id")
                if key in awaiting and ref and confirmation.get("status") == "confirmed":
                    reviewed[ref] = key, confirmation.get("actor_type")
            elif payload.get("message_type") == "operation_result":
                receipt = payload.get("operation_result")
                if isinstance(receipt, dict):
                    execution(receipt.get("record_id"), receipt.get("status"))
                elif events is not None:
                    try:
                        legacy = json.loads(payload.get("content") or "")
                    except (TypeError, ValueError):
                        legacy = None
                    if isinstance(legacy, dict) and legacy.get("status") in TERMINAL:
                        emit("executed", tool="run_operation", status=legacy["status"], record=None)
                        counts["unlinked_executions"] += 1
            elif payload.get("name") == "workbench_operation_result":
                operation = payload.get("metadata") or {}
                execution(operation.get("operation_record_id"), operation.get("status"),
                          (operation.get("proposal_id"), operation.get("operation_id")))
        if entry["entry_type"] != "message":
            continue
        if payload.get("role") == "user":
            if not first_user and not payload.get("name"):
                emit("human")
            first_user = False
            calls.clear()
            pending.clear()
            awaiting.clear()
            reviewed.clear()
        elif payload.get("role") == "assistant":
            for call in payload.get("tool_calls") or ():
                counts["emitted"] += 1
                ref = call.get("tool_call_id") if isinstance(call, dict) else None
                if isinstance(ref, str) and ref:
                    calls[ref] = None if ref in calls else call
        if payload.get("role") != "tool":
            continue
        ref = payload.get("tool_call_id")
        call = calls.get(ref) if isinstance(ref, str) else None
        try:
            result = json.loads(payload["content"])
        except (ValueError, TypeError, KeyError):
            result = None
        if isinstance(result, dict) and "ok" not in result and result.get("error"):
            result["ok"] = False
        output = result.get("output") if isinstance(result, dict) else None
        output = output if isinstance(output, dict) else {}
        name = (call or {}).get("tool_id")
        if not isinstance(name, str) or not name or payload.get("name", name) != name:
            if ref is None and payload.get("name") == "update_plan" and output.get("saved") is False:
                counts["plans_not_saved"] += 1
            counts["unlinked"] += 1
            emit("unknown", tool=payload.get("name"))
            continue
        del calls[ref]
        counts["tool_results"] += 1
        if not isinstance(result, dict) or type(result.get("ok")) is not bool:
            counts["unparsed"] += 1
            emit("unknown", tool=name, index=index)
            continue
        denied = output.get("denied") is True or result.get("error") in ("PermissionError", "permission_denied")
        permission_required = result.get("error") == "permission_required"
        if denied:
            counts["permission_denials"] += 1
        if permission_required:
            counts["permission_required"] += 1
        if not result["ok"]:
            counts["refused"] += 1
        error = result.get("error") or output.get("error")
        refused = not result["ok"] or denied or permission_required or error or output.get("saved") is False
        event = emit("refusal" if refused else "call_ok", tool=name, denied=denied,
                     error=str(error or ""), error_details=result.get("error_details"))
        if name not in ("update_plan", "run_operation"):
            continue
        operation = output.get("operation") or {}
        failed = bool(output.get("error")) or operation.get("status") == "failed"
        if name == "update_plan" and output.get("saved") is False:
            counts["plans_not_saved"] += 1
            args = call.get("arguments")
            completion = args.get("completion") if isinstance(args, dict) else None
            if (result["ok"] and not denied and not permission_required and isinstance(completion, dict)
                    and not {"target", "targets"}.intersection(completion)
                    and str(output.get("error")).startswith(("target:requested_estimand_unbound.",
                         "Completion contract conflicts with the user request: target:requested_estimand_unbound."))):
                counts["plan_target_omissions"] += 1
                last_omission = payload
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
        if (name == "update_plan" and accepted and call and len(adjacent) == 4 and adjacent[1] is last_omission
                and _target_only_retry(adjacent, output)):
            counts["plan_target_repairs"] += 1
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
            event["preparation"] = verdict
            continue
        submitted = accepted and status != "blocked" and (
            output.get("requires_confirmation") is True or output.get("executed") is True)
        if not counts["submissions"]:
            counts["first_submission"] += 1
            counts["first_submission_accepted"] += int(submitted)
        counts["submissions"] += 1
        counts["submissions_accepted"] += int(submitted)
        event.update(submission=counts["submissions"], accepted=submitted)
        intent = _intent_scope(args)
        kind = "intent" if intent else "proposal"
        key = intent or _proposal_scope(args)
        if intent:
            counts["intent_submissions"] += 1
            counts["intent_accepted"] += int(submitted)
        if key and not denied and not permission_required:
            if not submitted and not output.get("executed") and key not in pending:
                counts[kind + "_incidents"] += 1
                pending.add(key)
                event["incident"] = kind
            elif submitted and key in pending:
                pending.remove(key)
                counts[kind + "_repairs"] += 1
                event["retry"] = kind
                if output.get("executed") is True and operation.get("record_id"):
                    repairs[operation["record_id"]] = kind, operation.get("actor_type")
                else:
                    proposal = output.get("proposal") or {}
                    if _bound_scope(proposal, intent) != key:
                        counts["repair_scope_unverified"] += 1
                    elif review := _review_key(proposal):
                        awaiting[review] = kind
        elif not key and not submitted and not denied and not permission_required:
            counts["unbound_refusals"] += 1
    for ref, status in executions.items():
        counts["execution_" + (status if status in ("completed", "failed") else "other")] += 1
        if status == "completed" and ref in repairs:
            kind, actor = repairs[ref]
            counts[kind + "_repair_completed"] += 1
            if actor in ("user", "human_ui", "human_cli"):
                counts["repair_human_confirmed"] += 1
    counts["unanswered"] = counts["emitted"] - counts["tool_results"]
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

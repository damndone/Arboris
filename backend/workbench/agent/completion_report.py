"""Advance a report-only delivery gap through the same scoped tools and durable receipts as the Agent."""

from __future__ import annotations

from .completion import enforce_request_scope, partial_notice
from .completion_status import decide, report_only, same_delivery_request
from .research_review import needed as review_needed
from .tool_batches import run_single
from .turn_journal import invocation_id
from .turn_messages import detect_language


async def _call(core, tool_id, arguments, *, tool_context, candidate_id):
    command = core._active_command_id
    call_id = f"delivery_{tool_id}_{candidate_id}"
    call = {"tool_call_id": call_id, "tool_id": tool_id, "arguments": arguments}
    core.repository.append_once(core.session_id, "message", {
        "role": "assistant", "content": "", "stop_reason": "tool_calls", "tool_calls": [call],
        "command_id": command, "source": "workbench_completion",
    }, key=command, stage=call_id)
    if core.turn_journal is None and tool_id == "inspect_analysis_completion":
        # The short report request always binds to the real inspection's durable source,
        # including for in-process callers without a resumable command.
        identity = invocation_id(core.session_id, command, core._steps_used, call_id)
        core.repository.append_once(core.session_id, "tool_intent", {
            "session_id": core.session_id, "command_id": command, "provider_step": core._steps_used,
            "invocation_id": identity, "tool_call_id": call_id, "tool_call": call,
        }, key=identity, stage="tool_intent")
    result, _ = await run_single(core, call, tool_context={**(tool_context or {}), "completion_report": True})
    core._tools_used.append(tool_id)
    return result


def _reason(result):
    output = result.output or {}
    details = result.error_details or []
    first = details[0] if details and isinstance(details[0], dict) else {}
    return str(output.get("reason") or output.get("guidance") or output.get("error")
               or first.get("message") or result.error or "")[:500]


def _pending_card(core, result):
    from .plan_preflight import PlanBindingError, resolve_proposal
    from .plans import PlanError, PlanProposalRef

    if not core._is_confirmation_ready(result):
        return None
    card = result.output["proposal"]
    try:
        ref = PlanProposalRef.from_dict({key: card.get(key) for key in ("proposal_id", "revision", "fingerprint")})
        resolve_proposal(core.repository, core.session_id, ref)
    except (PlanError, PlanBindingError):
        # The WAL can replay a successful proposal receipt after the person has
        # decided or revised it. Recheck delivery below without repeating the operation.
        return None
    return card


async def advance_report(core, payload, entry, *, request_id, context_fingerprint, tool_context):
    command = core._active_command_id
    question = getattr(core, "_user_text", None)
    language = detect_language(question)
    args = {"tool_context": tool_context, "candidate_id": entry.entry_id}
    if core._abort_requested:
        return core._persist_terminal_error("agent_timeout" if core._timeout_requested else "agent_aborted")
    inspected = await _call(core, "inspect_analysis_completion", {}, **args)
    if core._abort_requested:
        return core._persist_terminal_error("agent_timeout" if core._timeout_requested else "agent_aborted")
    output = inspected.output or {}
    offers = [item for item in output.get("operation_requests", []) if item.get("kind") == "report"]
    reason = _reason(inspected)
    if (inspected.ok and len(offers) == 1 and report_only(output)
            and same_delivery_request(payload["completion_check"], output, question)):
        result = await _call(core, "run_operation", {"request_ref": offers[0]["request_ref"]}, **args)
        if core._abort_requested:
            return core._persist_terminal_error("agent_timeout" if core._timeout_requested else "agent_aborted")
        if (card := _pending_card(core, result)) is not None:
            core._ready_proposal = card
            core.events.emit(core.session_id, "turn_end", {"stop_reason": "proposal_ready"}, command_id=command)
            core.events.emit(core.session_id, "save_point", {"entry_id": entry.entry_id,
                             "context_fingerprint": context_fingerprint}, command_id=command)
            return core._finish_proposal_ready("", command, analysis_completion={
                **payload["analysis_completion"], "status": "awaiting_approval"})
        reason = _reason(result)
    fresh = enforce_request_scope(core.completion_check(), question)
    current_request = same_delivery_request(payload["completion_check"], fresh, question)
    if not current_request:
        content = payload["content"]
    elif fresh["status"] == "requirements_met":
        content = ("已核验的分析结果已汇编为报告。" if language == "zh"
                   else "The assembled report contains the verified analysis results.")
    else:
        content = partial_notice(fresh, language)
        if reason:
            content += "\n\n" + reason
    final = {**payload, "content": content, "completion_check": fresh, "completion_report_attempted": True}
    del final["completion_report_pending"]
    decide(final, language, current_request=current_request,
           await_review=core.research_review_context is not None and core.research_review_mode() == "auto")
    if review_needed(core, final):
        final["review_pending"] = True
    # A replayed effect may have been followed by a change in live evidence. The
    # publication is bound to that evidence, while the original operation keeps its identity.
    from ..canonical import sha256_canonical
    final_entry = core.repository.append_once(core.session_id,
        "analysis_candidate" if final.get("review_pending") else "message", final,
        key=command, stage="completion_report_publication:" + sha256_canonical(final))
    return await core._finish_assistant(final, final_entry, request_id=request_id,
        context_fingerprint=context_fingerprint, tool_context=tool_context, completion_checked=True)

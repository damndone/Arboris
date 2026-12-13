"""Publish a verified fit report on an explicit continuation of its original question."""
from uuid import uuid4

from ..canonical import sha256_canonical
from .plans import PlanStore
from .research_review import needed as review_needed


def checked_report(core, context):
    question = core._user_text
    if not question or not context.messages or context.messages[-1].get("name") != "workbench_continuation":
        return None
    plan = PlanStore(core.repository.root).current(core.session_id)
    if not plan or plan.status != "completed" or not plan.task_requirements:
        return None
    digest = sha256_canonical(question)
    original = plan.task_requirements.get("latest_request") or {}
    if ("report" not in (plan.task_requirements.get("fit_outputs") or [])
            or original.get("kind") != "user_message" or original.get("session_id") != core.session_id
            or original.get("sha256") != digest or plan.delivery_request_sha256 != digest
            or plan.task_requirements.get("request_chain_sha256") != sha256_canonical([None, original])):
        return None
    if len(context.messages) != len(context.source_entry_ids):
        return None
    person = next((entry_id for message, entry_id in zip(reversed(context.messages), reversed(context.source_entry_ids))
                   if message.get("role") == "user" and not message.get("name")), None)
    if not person or person != original.get("entry_id"):
        return None
    check = core.completion_check()
    criteria = check.get("criteria_verification") or {}
    binding = check.get("saved_question_report") or {}
    if (check.get("scope") == "question" and check.get("status") == "requirements_met" and check.get("missing") == []
            and check.get("fit_report_request_sha256") == digest and binding.get("question_sha256") == digest
            and binding.get("report") and check.get("approved_result_answer") and criteria.get("status") == "requirements_met"
            and (criteria.get("plan_id"), criteria.get("plan_version")) == (plan.plan_id, plan.version)):
        return check
    return None


async def publish(core, check, context, command_id, tool_context):
    if core._abort_requested:
        return core._persist_terminal_error("agent_aborted")
    if core._budget.timeout_s is not None and core._turn_budget_elapsed() >= core._budget.timeout_s:
        core._mark_timeout()
        return core._persist_terminal_error("agent_timeout")
    payload = {"role": "assistant", "content": check["approved_result_answer"], "stop_reason": "stop",
               "command_id": command_id, "completion_check": check}
    core._prepare_completion_candidate(payload, model_text="")
    payload["analysis_completion"].pop("model_response_sha256", None)
    if review_needed(core, payload):
        payload["review_pending"] = True
    request_id = uuid4().hex
    core._active_context_fingerprint = context.fingerprint
    core._active_message_started = True
    core.events.emit(core.session_id, "message_start", {"role": "assistant", "request_id": request_id},
                     command_id=command_id)
    entry = core.turn_journal.assistant(core, payload, request_id=request_id, context_fingerprint=context.fingerprint)
    return await core._finish_assistant(payload, entry, request_id=request_id, context_fingerprint=context.fingerprint,
                                        tool_context=tool_context, completion_checked=True)

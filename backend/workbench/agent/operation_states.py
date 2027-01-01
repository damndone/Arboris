"""Where each state-changing request of a turn stands, read from its tool receipt.

The reply is the model's own text, and it can call an operation done before, or without, any result. What was
saved, prepared, approved, run or refused is known only from receipts, so the events, the closing notices and the
saved reply all read it here. Nothing in this module reads or rewrites the reply.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from enum import StrEnum
import json
import re
from typing import Any

from ..repository.operation_records import RECOVERABLE, TERMINAL
from ..services.calculation_outcome import Calculation, WITHOUT_ESTIMATE, overall, step_calculation
from ..services.operation_presentation import operation_title
from .bounds import listed
from .operation_outcome import OUTCOME_NAME
from .plans import declared_operation
from .recovery import failure_reason
from .session import EntryRef


class OperationState(StrEnum):
    PREPARED = "prepared"
    NOT_SAVED = "not_saved"
    SAVED = "saved"
    AWAITING_APPROVAL = "awaiting_approval"
    APPROVED = "approved"
    RUNNING = "running"
    PARTIAL = "partial"
    REFUSED = "refused"
    NOT_COMPUTED = "not_computed"
    FAILED = "failed"
    COMPLETED = "completed"


_INTERRUPTED = frozenset({"tool_runtime_error", "agent_timeout", "agent_aborted"})
NOT_DONE = frozenset({OperationState.NOT_SAVED, OperationState.PARTIAL, OperationState.REFUSED,
                      OperationState.NOT_COMPUTED, OperationState.FAILED})
_WORDS = {
    OperationState.PREPARED: ("prepared, not run", "已准备，未执行"), OperationState.NOT_SAVED: ("not saved", "未保存"),
    OperationState.PARTIAL: ("partly done", "只完成了一部分"),
    OperationState.NOT_COMPUTED: ("ran, no result computed", "已执行，方法没有给出结果"),
    OperationState.REFUSED: ("refused, not run", "被拒绝，未执行"), OperationState.FAILED: ("failed", "失败"),
}
_WORKFLOW = "operation.multi_step"
_NAMED_STEP = re.compile(r"""["']operation_id\\*["']\s*:\s*\\*["']([\w.:]+)""")
_SUBJECTS = {"update_plan": "Plan", "save_report_version": "Report version"}

_NOTEBOOK_PLANNING = "plan_analysis"
_NOTEBOOK = re.compile(r"\bnotebooks?\b|笔记本", re.I)


def _record_state(status: Any) -> OperationState:
    if status == "completed":
        return OperationState.COMPLETED
    if status in RECOVERABLE:
        return OperationState.RUNNING
    if status in TERMINAL:
        return OperationState.FAILED
    return OperationState.APPROVED


def _output(payload: Mapping[str, Any]) -> Mapping[str, Any]:
    output = payload.get("output")
    return output if isinstance(output, Mapping) else {}


def receipt_state(payload: Mapping[str, Any]) -> OperationState | None:
    """The state one tool result proves; None for a result that changes nothing, such as a read."""
    output = _output(payload)
    if payload.get("ok") is False:
        if payload.get("error") == "awaiting_confirmation":
            return None
        return OperationState.FAILED if payload.get("error") in _INTERRUPTED else OperationState.REFUSED
    if output.get("saved") is False:
        return OperationState.NOT_SAVED
    if output.get("denied") is True or output.get("status") == "needs_target_decision":
        return OperationState.REFUSED
    if output.get("requires_confirmation") is True:
        return OperationState.AWAITING_APPROVAL
    if output.get("saved") is True:
        return OperationState.SAVED
    operation = output.get("operation")
    if isinstance(operation, Mapping) and operation.get("status"):
        state = _record_state(operation["status"])
        steps = output.get("results")
        if state is OperationState.FAILED and isinstance(steps, list) and any(
                isinstance(step, Mapping) and step.get("status") == "completed" for step in steps):
            return OperationState.PARTIAL
        if state is OperationState.COMPLETED and isinstance(steps, list):
            whole = overall(step_calculation(step) for step in steps if isinstance(step, Mapping))
            if whole == Calculation.PARTIAL:
                return OperationState.PARTIAL
            return OperationState.NOT_COMPUTED if whole in WITHOUT_ESTIMATE else state
        return state
    if output.get("prepared") is True:
        preflight = output.get("preflight")
        blocked = isinstance(preflight, Mapping) and preflight.get("status") == "blocked"
        return OperationState.REFUSED if blocked else OperationState.PREPARED
    if output.get("executed") is True:
        return OperationState.COMPLETED
    if output.get("executed") is False:
        if output.get("status") == "confirmed":
            return OperationState.APPROVED
        return OperationState.FAILED if output.get("error") else OperationState.REFUSED
    return None


def _kind(step: Mapping[str, Any]) -> str | None:
    """What a step does; a model step that names its family is that family."""
    operation, spec = step.get("operation_id"), step.get("spec")
    if not isinstance(operation, str) or not operation:
        return None
    family = f"model.{spec['model_family']}" if isinstance(spec, Mapping) and "model_family" in spec else None
    return family if family and declared_operation(family) == operation != family else operation


def _kinds(changes: Any) -> frozenset[str]:
    """The kinds of steps in the changes of a workflow; text that is broken JSON still names its steps."""
    if isinstance(changes, str):
        try:
            changes = json.loads(changes)
        except ValueError:
            return frozenset(_NAMED_STEP.findall(changes)) - {_WORKFLOW}
    steps = changes.get("steps") if isinstance(changes, Mapping) else changes
    if isinstance(steps, str):
        return _kinds(steps)
    named = (_kind(step) for step in steps if isinstance(step, Mapping)) if isinstance(steps, list) else ()
    return frozenset(kind for kind in named if kind)


def _asked(call: Mapping[str, Any]) -> tuple[str | None, frozenset[str]]:
    """The operation a call names and the kinds of steps in it; a call by reference names neither."""
    arguments = call.get("arguments")
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except ValueError:
            return None, _kinds(arguments)
    if not isinstance(arguments, Mapping):
        return None, frozenset()
    operation, changes = arguments.get("operation_id"), arguments.get("changes")
    operation = operation if isinstance(operation, str) and operation else None
    kinds = _kinds(changes)
    if not kinds and operation and operation != _WORKFLOW:
        kinds = frozenset({_kind({"operation_id": operation, "spec": changes})})
    return operation, kinds


def _same_step(one: str, other: str) -> bool:
    return one == other or declared_operation(one) == other or one == declared_operation(other)


def _same_request(one: frozenset[str], other: frozenset[str]) -> bool:
    """Whether two calls ask for the same kinds of steps; a call that names none may be any of them."""
    return not one or not other or (all(any(_same_step(a, b) for b in other) for a in one)
                                    and all(any(_same_step(a, b) for a in one) for b in other))


def _this_reply(repository, session_id, command_id):
    """What was recorded since the previous reply, oldest first; older entries are not decoded."""
    recent = []
    for entry in reversed(repository.get_branch(session_id, payload_entry_types=frozenset())):
        if entry.entry_type not in {"message", "custom_message"}:
            continue
        payload = repository.get_entry(EntryRef(entry.session_id, entry.entry_id)).payload
        if (payload.get("role") == "assistant" and payload.get("command_id") != command_id
                and payload.get("stop_reason") not in {"tool_calls", "revised"}):
            break
        recent.append(payload)
    return reversed(recent)


PLAN_NEVER_SENT = "No plan was saved in this reply."


def undone_operations(repository, session_id: str, command_id: str | None, has_effect,
                      asks_for_plan=lambda text: False) -> list[dict[str, Any]]:
    """What was asked for since the previous reply and, by its latest receipt, did not happen.

    A later receipt of the same tool for the same kinds of steps replaces an earlier one, so a corrected request
    is not listed, broken text included; the earlier receipt stays in the conversation. A step closed after two failures stays listed:
    another step of the same kind does not make up for it. A saved plan shows its own prepared steps, and it is the
    plan a refused Notebook planning call was for, unless the person asked for a Notebook. A plan the person asked
    for is listed too when nothing tried to save it, since then no receipt would say so.
    """
    calls: dict[str, Mapping[str, Any]] = {}
    found: list[tuple[str, frozenset[str], dict[str, Any]]] = []
    plan_wanted = plan_sent = notebook_wanted = False
    for payload in _this_reply(repository, session_id, command_id):
        if payload.get("role") == "user":
            plan_wanted = plan_wanted or asks_for_plan(str(payload.get("content") or ""))
            notebook_wanted = notebook_wanted or bool(_NOTEBOOK.search(str(payload.get("content") or "")))
        for call in payload.get("tool_calls") or ():
            if isinstance(call, Mapping):
                calls[str(call.get("tool_call_id"))] = call
        if payload.get("name") == OUTCOME_NAME and isinstance(payload.get("metadata"), Mapping):
            facts = payload["metadata"]
            result = {"ok": True, "output": {"operation": facts, "results": facts.get("results")}}
            state, tool_id, call_id = receipt_state(result), "run_operation", None
            operation, kinds = facts.get("operation_id"), frozenset({str(facts.get("operation_record_id"))})
        elif payload.get("role") == "tool" and has_effect(str(payload.get("name"))):
            try:
                result = json.loads(payload.get("content") or "")
            except ValueError:
                continue
            if not isinstance(result, Mapping):
                continue
            if result.get("error") == "analysis_recovery_limit":
                continue
            state = receipt_state(result)
            tool_id, call_id = str(payload.get("name")), str(payload.get("tool_call_id"))
            operation, kinds = _asked(calls.get(call_id, {}))
            named = _output(result).get("operation_ids")
            kinds = kinds or (frozenset(map(str, named)) if isinstance(named, list) else kinds)
        else:
            continue
        if state is None:
            continue
        plan_sent = plan_sent or tool_id == "update_plan"
        found = [item for item in found if item[2]["closed"] or not (
            item[0] == tool_id and _same_request(item[1], kinds)
            or tool_id == "update_plan" and state is not OperationState.NOT_SAVED
            and item[2]["state"] == OperationState.PREPARED
            or tool_id == "update_plan" and state is OperationState.SAVED and not notebook_wanted
            and item[0] == _NOTEBOOK_PLANNING)]
        if state in _WORDS:
            found.append((tool_id, kinds, {
                "tool_call_id": call_id, "tool_id": tool_id, "operation_id": operation, "state": state.value,
                "title": _title(tool_id, operation, kinds),
                "closed": bool((result.get("bounded_recovery") or {}).get("exhausted")),
                "reason": _reason(state, result)}))
    undone = [{key: value for key, value in item.items() if key != "closed"} for _, _, item in found]
    if plan_wanted and not plan_sent:
        undone.append({"tool_call_id": None, "tool_id": "update_plan", "operation_id": None,
                       "state": OperationState.NOT_SAVED.value, "title": _SUBJECTS["update_plan"], "reason": PLAN_NEVER_SENT})
    return undone


def _reason(state: OperationState, result: Mapping[str, Any]) -> str:
    if state is OperationState.PREPARED:
        return ""
    steps = _output(result).get("results")
    gave = [step["calculation"]["reason"] for step in steps if isinstance(step, Mapping)
            and isinstance(step.get("calculation"), Mapping) and step["calculation"].get("reason")] if isinstance(steps, list) else []
    return " ".join((" ".join(gave) or failure_reason(result)).split())


def _title(tool_id: str, operation: str | None, kinds: frozenset[str]) -> str:
    """What was asked for, named as the interface names it."""
    if named := _SUBJECTS.get(tool_id):
        return named
    names = [title for kind in sorted({declared_operation(kind) for kind in kinds}) if (title := operation_title(kind))]
    if names:
        return listed(names, 3)
    return (operation and operation_title(operation)) or tool_id.replace("_", " ").capitalize()


def undone_notice(undone: Iterable[Mapping[str, Any]], language: str, *, stated: str | None = None) -> str:
    """The closing notice's lines for what did not happen; a reason the notice already states is not repeated."""
    zh = language == "zh"
    lines = []
    for item in undone:
        reason = item["reason"] if item["reason"] != " ".join((stated or "").split()) else ""
        lines.append(f"- {item['title']}{'：' if zh else ': '}{_WORDS[OperationState(item['state'])][zh]}"
                     + ((f"。原因：{reason}" if zh else f". Reason: {reason}") if reason else ""))
    if not lines:
        return ""
    return ("以下操作没有完成：\n" if zh else "These operations did not happen:\n") + "\n".join(lines)

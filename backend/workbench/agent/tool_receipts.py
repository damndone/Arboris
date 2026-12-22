"""Private original tool-return WAL; never derives results or executes tools.

Core supplies the final payload after its repeat/budget annotations. Receipt
durability starts here, separately from any handler's already-committed effect.
"""
from __future__ import annotations

from collections.abc import Mapping
import hashlib
import json
from typing import Any

from ..canonical import load_request_json as _strict_row
from ..repository.session_log import SessionAppendConflict, SessionTreeEntry, validate_session_json
from ..repository.sessions import JsonlSessionRepository

SCHEMA = "agent.tool_receipt.v1"
RECEIPT_STAGE = "original_tool_receipt"
MESSAGE_STAGE = "tool_result"


def review_ready(ok, output):
    """A confirmed wait ends this batch, including after recovery from its original receipt."""
    return ok is True and isinstance(output, Mapping) and output.get("requires_confirmation") is True


class ToolReceiptError(ValueError):
    """A missing, conflicting or unverified original receipt cannot be used."""


def _canonical(value: Any) -> str:
    try:
        validate_session_json(value, "tool receipt")
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (ValueError, TypeError) as exc:
        raise ToolReceiptError("invalid tool receipt JSON") from exc


def tool_call_sha256(tool_call: dict[str, Any]) -> str:
    """Hash every field of the original call, including nested provider data."""
    if (type(tool_call) is not dict or not {"tool_call_id", "tool_id", "arguments"} <= set(tool_call)
            or type(tool_call["tool_call_id"]) is not str or type(tool_call["tool_id"]) is not str):
        raise ToolReceiptError("invalid original tool call")
    return hashlib.sha256(_canonical(tool_call).encode("utf-8")).hexdigest()


def _identity(*, session_id: str, command_id: str, provider_step: int,
              tool_call_id: str, invocation_id: str, tool_call: dict[str, Any]) -> dict[str, Any]:
    if (any(type(value) is not str or not value.strip() for value in (session_id, command_id, invocation_id))
            or len(invocation_id) > 512 or type(provider_step) is not int or provider_step < 1
            or type(tool_call_id) is not str):
        raise ToolReceiptError("invalid tool receipt identity")
    digest = tool_call_sha256(tool_call)
    if tool_call["tool_call_id"] != tool_call_id:
        raise ToolReceiptError("tool receipt call identity mismatch")
    return {"schema_version": SCHEMA, "session_id": session_id, "command_id": command_id,
            "provider_step": provider_step, "tool_call_id": tool_call_id, "invocation_id": invocation_id,
            "tool_call_sha256": digest, "tool_id": tool_call["tool_id"]}


def _validate_result_shape(payload: Any) -> None:
    if (type(payload) is not dict or not {"ok", "output", "error"} <= set(payload)
            or type(payload["ok"]) is not bool
            or (payload["error"] is not None and type(payload["error"]) is not str)):
        raise ToolReceiptError("invalid original ToolResult payload")


def read(
    repository: JsonlSessionRepository, *, session_id: str, command_id: str, provider_step: int,
    tool_call_id: str, invocation_id: str, tool_call: dict[str, Any],
) -> SessionTreeEntry | None:
    """Read a unique exact receipt on the current branch, without mutation.

    Historical off-branch identities are conflicts, not missing receipts. A
    logged WAL whose append intent has not committed its branch pointer must
    first be completed with the repository's explicit append-once recovery.
    """
    identity = _identity(session_id=session_id, command_id=command_id, provider_step=provider_step,
                         tool_call_id=tool_call_id, invocation_id=invocation_id, tool_call=tool_call)
    try:
        line = repository.verified_line(session_id, receipt=(invocation_id, RECEIPT_STAGE))
        if line is None:
            return None
        row = _strict_row(line)
        entry = SessionTreeEntry.from_dict(row)
    except SessionAppendConflict as exc:
        raise ToolReceiptError(str(exc)) from exc
    except (ValueError, TypeError, KeyError) as exc:
        raise ToolReceiptError("invalid tool receipt session log") from exc
    envelope = entry.payload
    if (entry.entry_type != "tool_receipt" or entry.session_id != session_id
            or set(envelope) != {*identity, "tool_result"}
            or _canonical({key: envelope[key] for key in identity}) != _canonical(identity)
            or _canonical(row) != _canonical(entry.to_dict())):
        raise ToolReceiptError("original tool receipt identity or call digest conflict")
    _validate_result_shape(envelope["tool_result"])
    if entry.idempotency != {"key": invocation_id, "stage": RECEIPT_STAGE,
                             "payload_sha256": entry.payload_digest()}:
        raise ToolReceiptError("original tool receipt payload digest conflict")
    return entry


def persist(
    repository: JsonlSessionRepository, *, session_id: str, command_id: str, provider_step: int,
    tool_call_id: str, invocation_id: str, tool_call: dict[str, Any], payload: dict[str, Any],
) -> SessionTreeEntry:
    """Persist the caller's complete final payload once, without annotating it."""
    identity = _identity(session_id=session_id, command_id=command_id, provider_step=provider_step,
                         tool_call_id=tool_call_id, invocation_id=invocation_id, tool_call=tool_call)
    _validate_result_shape(payload)
    envelope = json.loads(_canonical({**identity, "tool_result": payload}))
    repository.append_once(session_id, "tool_receipt", envelope, key=invocation_id, stage=RECEIPT_STAGE)
    entry = read(repository, session_id=session_id, command_id=command_id, provider_step=provider_step,
                 tool_call_id=tool_call_id, invocation_id=invocation_id, tool_call=tool_call)
    if entry is None:
        raise ToolReceiptError("persisted original tool receipt is missing")
    return entry


def repair_message(
    repository: JsonlSessionRepository, *, session_id: str, command_id: str, provider_step: int,
    tool_call_id: str, invocation_id: str, tool_call: dict[str, Any],
) -> SessionTreeEntry:
    """Append the exact original tool message from WAL, never from domain state.

    Core retains session/turn ownership across this read and append. This is
    append-once message repair, not cross-store fencing or handler recovery.
    """
    entry = read(repository, session_id=session_id, command_id=command_id, provider_step=provider_step,
                 tool_call_id=tool_call_id, invocation_id=invocation_id, tool_call=tool_call)
    if entry is None:
        raise ToolReceiptError("original tool receipt is missing; handler replay is not allowed")
    return repository.append_once(session_id, "message", {
        "role": "tool", "tool_call_id": tool_call_id, "name": entry.payload["tool_id"],
        "command_id": command_id,
        "content": json.dumps(entry.payload["tool_result"], ensure_ascii=False, sort_keys=True),
    }, key=invocation_id, stage=MESSAGE_STAGE)

"""The Agent on the start screen, before any project is open.

Its scope is explicit: it reads no project, data or file, and its only tool,
``create_project``, proposes the declared ``project.create`` operation. The
proposal is validated by the same function as the New project dialog and is
carried out only after the person approves it, through ``POST /projects``.
"""
from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..llm.config import LLMConfig
from ..project_creation import (
    PROJECT_CREATE_OPERATION_ID,
    PROJECT_CREATE_SCHEMA,
    ProjectRequestError,
    validate_project_request,
)
from .model import valid_token_usage

LAUNCHER_SCOPE = "launcher"
CREATE_PROJECT_TOOL = "create_project"
MAX_MODEL_CALLS = 3
DEFAULT_PARENT_NAME = "Arboris"

LAUNCHER_SYSTEM_PROMPT = (
    "You are the Arboris Agent. No project is open, so this conversation has the launcher scope: "
    "you cannot read data, open files or run analyses here. The one action available is "
    "create_project, which proposes a new project folder. The person approves the proposal before "
    "anything is created, and the new project then opens. When the person asks for a project, call "
    "create_project with the name they gave, keeping their wording and language. Pass parent only "
    "when they named a folder; otherwise the default folder is used. When they ask for analysis, "
    "say that it needs a project and offer to create one. Reply briefly, in the person's language."
)

ChatCall = Callable[..., Awaitable[dict[str, Any]]]


class LauncherTurnError(Exception):
    """The model could not produce an acceptable proposal within the turn's limit."""

    def __init__(self, message: str, details: dict[str, Any]) -> None:
        super().__init__(message)
        self.message = message
        self.details = details


@dataclass(frozen=True)
class LauncherProposal:
    parent: str
    name: str
    project_root: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "operation_id": PROJECT_CREATE_OPERATION_ID,
            "parent": self.parent,
            "name": self.name,
            "project_root": self.project_root,
        }


@dataclass(frozen=True)
class LauncherReply:
    reply: str
    proposal: LauncherProposal | None
    usage_by_call: tuple[dict[str, int] | None, ...] = ()
    usage_status: str = "unavailable"

    def to_dict(self) -> dict[str, Any]:
        return {
            "scope": LAUNCHER_SCOPE,
            "reply": self.reply,
            **self.usage_fields(),
            "proposal": self.proposal.to_dict() if self.proposal is not None else None,
        }

    def usage_fields(self):
        usage = None
        if self.usage_status == "reported" and self.usage_by_call and all(self.usage_by_call):
            usage = {key: sum(item[key] for item in self.usage_by_call)
                     for key in ("prompt_tokens", "completion_tokens")}
            usage["total_tokens"] = sum(usage.values())
        return {"usage_by_call": list(self.usage_by_call), "usage_status": self.usage_status, "usage": usage}


def default_parent() -> Path:
    for name in (DEFAULT_PARENT_NAME, "Arboris Projects", "Arboris Data"):
        candidate = Path.home() / name
        try:
            resolved = candidate.resolve()
            if not candidate.is_symlink() and not any(
                    (folder / ".git").exists() or (folder / ".git").is_symlink()
                    for folder in (resolved, *resolved.parents)):
                return candidate
        except (OSError, RuntimeError):
            continue
    raise ProjectRequestError("Select a project folder outside a source checkout.", {"field": "parent"})


def launcher_tools() -> list[dict[str, Any]]:
    properties = PROJECT_CREATE_SCHEMA["properties"]
    return [
        {
            "type": "function",
            "function": {
                "name": CREATE_PROJECT_TOOL,
                "description": (
                    "Propose a new Arboris project. The person approves it before it is created; "
                    "it then opens. Omit parent unless the person named a folder."
                ),
                "parameters": {
                    "type": "object",
                    "required": ["name"],
                    "properties": {"name": properties["name"], "parent": properties["parent"]},
                    "additionalProperties": False,
                },
            },
        }
    ]


def proposal_from_arguments(arguments: dict[str, Any]) -> LauncherProposal:
    if not isinstance(arguments, dict):
        raise ProjectRequestError("Project arguments must be an object.", {})
    name = arguments.get("name")
    parent = arguments.get("parent")
    if not isinstance(name, str):
        raise ProjectRequestError("Project name is required.", {"field": "name"})
    if parent is not None and not isinstance(parent, str):
        raise ProjectRequestError("Project parent path must be a string.", {"field": "parent"})
    request = validate_project_request(parent if parent and parent.strip() else str(default_parent()), name)
    return LauncherProposal(parent=str(request.parent), name=request.name, project_root=str(request.root))


async def run_launcher_turn(
    history: Sequence[dict[str, str]],
    config: LLMConfig,
    *,
    chat: ChatCall,
) -> LauncherReply:
    messages: list[dict[str, Any]] = [{"role": "system", "content": LAUNCHER_SYSTEM_PROMPT}]
    messages.extend({"role": item["role"], "content": item["content"]} for item in history)
    tools = launcher_tools()
    last_refusal: dict[str, Any] = {}
    counts = []
    status = "reported"
    for _ in range(MAX_MODEL_CALLS):
        result = await chat(messages, config, tools=tools)
        usage = result.get("usage")
        if valid_token_usage(usage) and ("total_tokens" not in usage or (
                type(usage["total_tokens"]) is int
                and usage["total_tokens"] == usage["prompt_tokens"] + usage["completion_tokens"])):
            counts.append({key: usage[key] for key in ("prompt_tokens", "completion_tokens", "total_tokens")
                           if key in usage})
        else:
            counts.append(None)
            status = "invalid" if usage is not None or status == "invalid" else "unavailable"
        text = result.get("text") or ""
        calls = result.get("tool_calls") or []
        if not calls:
            return LauncherReply(text, None, tuple(counts), status)
        messages.append({"role": "assistant", "content": text, "tool_calls": [_wire_call(call) for call in calls]})
        proposal: LauncherProposal | None = None
        for call in calls:
            outcome, proposal_for_call = _answer_call(call, already_proposed=proposal is not None)
            proposal = proposal or proposal_for_call
            if proposal_for_call is None and outcome.get("refused"):
                last_refusal = outcome
            messages.append({"role": "tool", "tool_call_id": call["tool_call_id"], "content": json.dumps(outcome)})
        if proposal is not None:
            return LauncherReply(text, proposal, tuple(counts), status)
    raise LauncherTurnError(
        last_refusal.get("message") or "The Agent did not propose a project.",
        {"scope": LAUNCHER_SCOPE, "model_calls": MAX_MODEL_CALLS, **last_refusal.get("details", {}),
         **LauncherReply("", None, tuple(counts), status).usage_fields()},
    )


def _answer_call(call: dict[str, Any], *, already_proposed: bool) -> tuple[dict[str, Any], LauncherProposal | None]:
    if call.get("tool_id") != CREATE_PROJECT_TOOL:
        return {
            "refused": True,
            "message": "Only create_project is available before a project is open.",
            "details": {"tool": call.get("tool_id")},
        }, None
    if already_proposed:
        return {"refused": True, "message": "One project is proposed per turn.", "details": {}}, None
    try:
        proposal = proposal_from_arguments(call.get("arguments", {}))
    except ProjectRequestError as exc:
        return {"refused": True, "message": exc.message, "details": exc.details}, None
    return {"proposed": True, "awaiting_approval": True, **proposal.to_dict()}, proposal


def _wire_call(call: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": call["tool_call_id"],
        "type": "function",
        "function": {"name": call["tool_id"], "arguments": json.dumps(call.get("arguments", {}))},
    }

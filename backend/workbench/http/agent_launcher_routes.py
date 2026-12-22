"""The start-screen Agent turn: no project, one declared operation to propose."""
from __future__ import annotations

import asyncio
from typing import Literal

from fastapi import APIRouter, Request
from pydantic import BaseModel, Field, field_validator

from ..agent.launcher import LAUNCHER_SCOPE, LauncherTurnError, run_launcher_turn
from ..api_errors import WorkbenchAPIError
from ..llm import client as llm_client
from ..llm.client import LLMNotConfiguredError, LLMUpstreamError
from ..llm.config import load_llm_config
from .responses.agent import LauncherAgentReply
from .typed_routes import TypedAPIRoute

router = APIRouter(route_class=TypedAPIRoute)

MAX_LAUNCHER_MESSAGES = 40
MAX_LAUNCHER_MESSAGE_CHARS = 8000
DISCONNECT_POLL_S = 0.25


class LauncherMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=MAX_LAUNCHER_MESSAGE_CHARS)


class LauncherTurnRequest(BaseModel):
    messages: list[LauncherMessage] = Field(min_length=1, max_length=MAX_LAUNCHER_MESSAGES)

    @field_validator("messages")
    @classmethod
    def ends_with_person(cls, value: list[LauncherMessage]) -> list[LauncherMessage]:
        if value[-1].role != "user" or not value[-1].content.strip():
            raise ValueError("the last message must be the person's")
        return value


@router.post("/agent/launcher/turns")
async def launcher_turn(body: LauncherTurnRequest, request: Request) -> LauncherAgentReply:
    config = load_llm_config()
    if not config.is_configured():
        raise WorkbenchAPIError(
            status_code=503, code="LLM_NOT_CONFIGURED", message=config.configuration_error_message(),
            details={"scope": LAUNCHER_SCOPE},
        )
    history = [message.model_dump() for message in body.messages]
    turn = asyncio.create_task(run_launcher_turn(history, config, chat=llm_client.async_chat_completion))
    watcher = asyncio.create_task(_cancel_when_disconnected(request, turn))
    try:
        reply = await turn
    except asyncio.CancelledError as exc:
        raise WorkbenchAPIError(
            status_code=499, code="AGENT_TURN_STOPPED", message="The turn was stopped.",
            details={"scope": LAUNCHER_SCOPE},
        ) from exc
    except LLMNotConfiguredError as exc:
        raise WorkbenchAPIError(
            status_code=503, code="LLM_NOT_CONFIGURED", message=str(exc), details={"scope": LAUNCHER_SCOPE},
        ) from exc
    except LLMUpstreamError as exc:
        raise WorkbenchAPIError(
            status_code=502, code="LLM_UPSTREAM_ERROR", message=str(exc),
            details={"scope": LAUNCHER_SCOPE, "upstream_status": exc.upstream_status},
        ) from exc
    except LauncherTurnError as exc:
        raise WorkbenchAPIError(
            status_code=422, code="AGENT_LAUNCHER_NO_PROPOSAL", message=exc.message, details=exc.details,
        ) from exc
    finally:
        watcher.cancel()
        turn.cancel()
    return reply.to_dict()


async def _cancel_when_disconnected(request: Request, turn: asyncio.Task) -> None:
    while not turn.done():
        if await request.is_disconnected():
            turn.cancel()
            return
        await asyncio.sleep(DISCONNECT_POLL_S)

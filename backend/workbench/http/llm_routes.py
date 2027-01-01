"""HTTP provider settings and chat transport, including per-request egress and retry limits."""
from __future__ import annotations

import asyncio
import dataclasses
from io import StringIO

from dataclasses import dataclass, field, replace

import math
import os
import re
import time
from contextlib import aclosing, contextmanager
from threading import RLock
from urllib.parse import urlparse
from collections.abc import Mapping
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Path, Request
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator
from fastapi.responses import JSONResponse

from ..api_errors import WorkbenchAPIError
from ..llm import (
    LLMNotConfiguredError,
    LLMUpstreamError,
    chat_completion,
    load_llm_config,
)
from ..llm.client import async_stream_chat_completion, deepseek_v4_request_config, fetch_models
from ..llm.config import validate_provider_url as _validate_provider_url
from ..llm.provider_store import (
    ApiFormat, DEFAULT_API_FORMAT,
    DEFAULT_TIMEOUT_S,
    MAX_TIMEOUT_S,
    ModelRecord,
    ReasoningEffort,
    model_from_dict,
    ProviderRecord,
    ProviderStore,
    load_provider_store,
    load_provider_store_strict,
    provider_public_dict,
    provider_store_lock,
    save_provider_store,
    environment_provider_from_env,
    ProviderStoreInvalidError,
    ProviderStoreUnavailableError,
)
from .llm_chat import (
    FIGURE_MODE, MAX_IMAGE_DATA_URL_CHARS, MAX_QUESTION_CHARS, REPORT_MODE, SUPPORTED_MODE,
    AskAIChatRequest, chat_messages, chat_reply, validate_request,
)
from ._deps import while_connected
from .responses.llm import ChatReply, DiscoveredModels, LlmConfig, ProviderList, PublicProvider, ReportDeadlineResponse
from .typed_routes import TypedAPIRoute



class _SanitizedValidationRoute(TypedAPIRoute):
    def get_route_handler(self):
        original_route_handler = super().get_route_handler()

        async def sanitized_route_handler(request: Request):
            try:
                return await original_route_handler(request)
            except RequestValidationError as exc:
                errors = [
                    {
                        key: value
                        for key, value in error.items()
                        if key not in {"input", "ctx"}
                    }
                    for error in exc.errors()
                ]
                return JSONResponse(status_code=422, content={"detail": errors})

        return sanitized_route_handler


router = APIRouter(route_class=_SanitizedValidationRoute)

PROVIDER_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._-]*$"
_PROVIDER_MUTATION_LOCK = RLock()


@contextmanager
def _provider_store_mutation_lock():
    try:
        with _PROVIDER_MUTATION_LOCK, provider_store_lock():
            yield
    except OSError as exc:
        raise WorkbenchAPIError(
            status_code=503,
            code="LLM_PROVIDER_STORE_UNAVAILABLE",
            message="LLM provider store is unavailable.",
        ) from exc


def _safe_public_base_url(value: str | None) -> str | None:
    """Return only safe URL components for public provider metadata."""
    if not value:
        return None
    try:
        parsed = urlparse(value)
        port = parsed.port  # Force validation of malformed/out-of-range ports.
    except (TypeError, ValueError):
        return None
    if (
        any(character.isspace() for character in value)
        or parsed.scheme not in {"http", "https"}
        or not parsed.hostname
    ):
        return None

    hostname = parsed.hostname
    if ":" in hostname and not hostname.startswith("["):
        hostname = f"[{hostname}]"
    authority = hostname if port is None else f"{hostname}:{port}"
    return f"{parsed.scheme}://{authority}{parsed.path}"


def _public_provider_dict(provider: ProviderRecord) -> dict[str, Any]:
    public = provider_public_dict(provider)
    public["website_url"] = _safe_public_base_url(provider.website_url)
    public["base_url"] = _safe_public_base_url(provider.base_url)
    return public


def _public_config_base_url(config) -> str | None:
    base_url = config.base_url
    if not base_url and config.source == "local":
        store = load_provider_store()
        provider = next(
            (item for item in store.providers if item.id == config.provider_id),
            None,
        )
        base_url = provider.base_url if provider is not None else ""
    elif not base_url and config.source == "environment":
        base_url = os.environ.get("WORKBENCH_LLM_BASE_URL", "")
    return _safe_public_base_url(base_url)

@router.get("/llm/config")
def llm_config() -> LlmConfig:
    config = load_llm_config()
    return {
        "configured": config.is_configured(),
        "base_url": _public_config_base_url(config),
        "model": config.model or None,
        "key_present": bool(config.api_key and config.api_key.strip()),
        "timeout_s": config.timeout_s,
        "provider_id": config.provider_id or None,
        "provider_name": config.provider_name or None,
        "source": config.source,
        "context_window_tokens": config.context_window_tokens,
        "supports_1m": config.supports_1m,
        "supports_vision": config.supports_vision,
        "data_location": config.data_location,
        "api_format": config.api_format,
    }


class ProviderModelRequest(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    display_name: str = Field(min_length=1)
    request_model: str = Field(min_length=1)
    context_window_tokens: int | None = Field(default=None, ge=1)
    supports_1m: bool = False
    supports_vision: bool = False
    supports_named_tool_choice: bool | None = Field(default=None, strict=True)
    reasoning_efforts: list[ReasoningEffort] | None = None
    reasoning_effort: ReasoningEffort | None = None
    context_limit_tokens: int | None = Field(default=None, ge=1)

    @field_validator("display_name", "request_model")
    @classmethod
    def validate_model_text(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("model text must not be blank")
        return value


class ProviderUpsertRequest(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)
    api_format: ApiFormat = DEFAULT_API_FORMAT

    id: str | None = Field(default=None, min_length=1)
    name: str | None = Field(default=None, min_length=1)
    icon: str | None = None
    notes: str | None = None
    website_url: str | None = None
    base_url: str | None = None
    model: str | None = Field(default=None, min_length=1)
    api_key: str | None = None
    timeout_s: float | None = Field(default=None, gt=0, le=MAX_TIMEOUT_S)
    models: list[ProviderModelRequest] | None = None
    clear_api_key: bool = False
    data_location: Literal["local", "remote"] = "remote"

    @field_validator("id", "name", "model")
    @classmethod
    def validate_provider_text(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("provider text must not be blank")
        return value

    @field_validator("id")
    @classmethod
    def validate_provider_id(cls, value: str | None) -> str | None:
        if value is not None and re.fullmatch(PROVIDER_ID_PATTERN, value) is None:
            raise ValueError(
                "provider id must be a route-safe non-empty slug"
            )
        return value

    @field_validator("base_url")
    @classmethod
    def validate_base_url(cls, value: str | None) -> str | None:
        return _validate_provider_url(value, "base_url")

    @field_validator("website_url")
    @classmethod
    def validate_website_url(cls, value: str | None) -> str | None:
        return _validate_provider_url(value, "website_url")

    @field_validator("timeout_s")
    @classmethod
    def validate_timeout(cls, value: float | None) -> float | None:
        if value is not None and not math.isfinite(value):
            raise ValueError("timeout_s must be finite")
        return value

    @model_validator(mode="after")
    def validate_unique_request_models(self) -> "ProviderUpsertRequest":
        request_models = [model.request_model for model in self.models or []]
        if len(request_models) != len(set(request_models)):
            raise ValueError("models request_model values must be unique")
        return self


ProviderID = Annotated[str, Path(pattern=PROVIDER_ID_PATTERN)]


class ModelsDiscoveryRequest(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True, extra="forbid")
    api_format: ApiFormat = DEFAULT_API_FORMAT

    base_url: str
    api_key: SecretStr = Field(min_length=1)
    timeout_s: float = Field(default=DEFAULT_TIMEOUT_S, gt=0, le=MAX_TIMEOUT_S)

    @field_validator("base_url")
    @classmethod
    def validate_base_url(cls, value: str) -> str:
        return _validate_provider_url(value, "base_url")

    @field_validator("api_key")
    @classmethod
    def validate_api_key(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().strip():
            raise ValueError("API key must not be blank")
        return value

    @field_validator("timeout_s")
    @classmethod
    def validate_timeout(cls, value: float) -> float:
        if not math.isfinite(value):
            raise ValueError("timeout_s must be finite")
        return value


@router.post("/llm/providers/models/discover")
def discover_llm_provider_models(request: ModelsDiscoveryRequest) -> DiscoveredModels:
    """Discover draft models without persisting credentials or provider state."""
    from ..llm.config import LLMConfig

    config = LLMConfig(
        base_url=request.base_url, api_key=request.api_key.get_secret_value(),
        model="", timeout_s=request.timeout_s, api_format=request.api_format,
    )
    try:
        summaries = fetch_models(config)
    except LLMNotConfiguredError as exc:
        raise WorkbenchAPIError(status_code=503, code="LLM_NOT_CONFIGURED", message=str(exc)) from exc
    except LLMUpstreamError as exc:
        raise _upstream_error(exc) from exc
    return {
        "models": [_discovered_model(item).to_dict() for item in summaries],
        "message": "Models discovered" if summaries else "No models returned; enter a model manually.",
    }


def _load_provider(provider_id: str, *, environment=True) -> tuple[ProviderStore, ProviderRecord]:
    store = _load_provider_store_for_mutation()
    provider = next((item for item in store.providers if item.id == provider_id), None)
    if provider is None and environment and not store.providers and provider_id == "environment":
        provider = environment_provider_from_env()
    if provider is None:
        raise WorkbenchAPIError(
            status_code=404,
            code="LLM_PROVIDER_NOT_FOUND",
            message=f"LLM provider {provider_id!r} was not found.",
        )
    return store, provider


def _provider_configuration_gaps(provider: ProviderRecord) -> list[str]:
    gaps: list[str] = []
    try:
        validated_base_url = _validate_provider_url(provider.base_url, "base_url")
    except (TypeError, ValueError):
        validated_base_url = None
    if not validated_base_url or not validated_base_url.strip():
        gaps.append("base_url")

    for field in ("api_key", "model"):
        value = getattr(provider, field, None)
        if not value or not value.strip():
            gaps.append(field)
    return gaps


def _is_provider_configured(provider: ProviderRecord) -> bool:
    return not _provider_configuration_gaps(provider)


def _stored_api_key(value: str | None) -> str:
    return value if value is not None and value.strip() else ""


def _require_create_fields(request: ProviderUpsertRequest) -> None:
    if request.clear_api_key:
        raise WorkbenchAPIError(
            status_code=422,
            code="LLM_PROVIDER_INVALID",
            message="clear_api_key is only valid when updating an existing provider.",
            details={"field": "clear_api_key"},
        )
    missing = [
        field
        for field in ("id", "name", "base_url", "model")
        if getattr(request, field) in (None, "")
    ]
    if missing:
        raise WorkbenchAPIError(
            status_code=422,
            code="LLM_PROVIDER_INVALID",
            message="Provider id, name, base_url and model are required.",
            details={"fields": missing},
        )


def _to_provider_record(
    request: ProviderUpsertRequest,
    *,
    provider_id: str | None = None,
    existing: ProviderRecord | None = None,
) -> ProviderRecord:
    if existing is None:
        _require_create_fields(request)
        assert request.id is not None
        assert request.name is not None
        assert request.base_url is not None
        assert request.model is not None
        return ProviderRecord(
            id=request.id,
            name=request.name,
            icon=request.icon or "",
            notes=request.notes or "",
            website_url=request.website_url or "",
            base_url=request.base_url,
            model=request.model,
            api_key=_stored_api_key(request.api_key),
            timeout_s=request.timeout_s or DEFAULT_TIMEOUT_S,
            data_location=request.data_location,
            api_format=request.api_format,
            models=[model_from_dict(model.model_dump()) for model in request.models or []],
        )

    if request.id is not None and request.id != provider_id:
        raise WorkbenchAPIError(
            status_code=422,
            code="LLM_PROVIDER_INVALID",
            message="Provider id cannot be changed.",
            details={"field": "id"},
        )
    api_key = (
        ""
        if request.clear_api_key
        else (
            request.api_key
            if request.api_key is not None and request.api_key.strip()
            else existing.api_key
        )
    )
    return ProviderRecord(
        id=existing.id,
        name=request.name if request.name is not None else existing.name,
        icon=request.icon if request.icon is not None else existing.icon,
        notes=request.notes if request.notes is not None else existing.notes,
        website_url=(
            request.website_url if request.website_url is not None else existing.website_url
        ),
        base_url=request.base_url if request.base_url is not None else existing.base_url,
        model=request.model if request.model is not None else existing.model,
        api_key=api_key,
        timeout_s=request.timeout_s if request.timeout_s is not None else existing.timeout_s,
        data_location=(request.data_location if "data_location" in request.model_fields_set else existing.data_location),
        api_format=request.api_format if "api_format" in request.model_fields_set else existing.api_format,
        models=(
            [model_from_dict(model.model_dump()) for model in request.models]
            if request.models is not None
            else existing.models
        ),
    )


def _replace_provider(store: ProviderStore, replacement: ProviderRecord) -> ProviderStore:
    return ProviderStore(
        active_provider_id=store.active_provider_id,
        providers=[
            replacement if provider.id == replacement.id else provider
            for provider in store.providers
        ],
    )


def _upstream_error(exc: LLMUpstreamError) -> WorkbenchAPIError:
    return WorkbenchAPIError(
        status_code=502,
        code="LLM_UPSTREAM_ERROR",
        message=str(exc),
        details=exc.model_error_details,
    )


def _load_provider_store_for_mutation() -> ProviderStore:
    try:
        return load_provider_store_strict()
    except ProviderStoreInvalidError as exc:
        raise WorkbenchAPIError(
            status_code=500,
            code="LLM_PROVIDER_STORE_INVALID",
            message="LLM provider store is invalid.",
        ) from exc
    except ProviderStoreUnavailableError as exc:
        raise WorkbenchAPIError(
            status_code=503,
            code="LLM_PROVIDER_STORE_UNAVAILABLE",
            message="LLM provider store is unavailable.",
        ) from exc


@router.get("/llm/providers")
def list_llm_providers() -> ProviderList:
    store = _load_provider_store_for_mutation()
    if not store.providers:
        environment_provider = environment_provider_from_env()
        if environment_provider is not None:
            return {
                "active_provider_id": environment_provider.id,
                "providers": [_public_provider_dict(environment_provider)],
            }
    return {
        "active_provider_id": store.active_provider_id,
        "providers": [_public_provider_dict(provider) for provider in store.providers],
    }


@router.post("/llm/providers")
def create_llm_provider(request: ProviderUpsertRequest) -> PublicProvider:
    with _provider_store_mutation_lock():
        _require_create_fields(request)
        store = _load_provider_store_for_mutation()
        assert request.id is not None
        if any(provider.id == request.id for provider in store.providers):
            raise WorkbenchAPIError(
                status_code=409,
                code="LLM_PROVIDER_ALREADY_EXISTS",
                message=f"LLM provider {request.id!r} already exists.",
            )
        provider = _to_provider_record(request)
        save_provider_store(
            ProviderStore(
                active_provider_id=store.active_provider_id,
                providers=[*store.providers, provider],
            )
        )
        return _public_provider_dict(provider)


@router.put("/llm/providers/{provider_id}")
def update_llm_provider(
    provider_id: ProviderID, request: ProviderUpsertRequest
) -> PublicProvider:
    with _provider_store_mutation_lock():
        store, existing = _load_provider(provider_id)
        is_environment_bootstrap = existing.id == "environment" and not store.providers
        provider = _to_provider_record(request, provider_id=provider_id, existing=existing)
        updated_store = (
            ProviderStore(active_provider_id=provider.id, providers=[provider])
            if is_environment_bootstrap
            else _replace_provider(store, provider)
        )
        if (
            store.active_provider_id == provider_id
            and not _is_provider_configured(provider)
        ):
            updated_store = ProviderStore(
                active_provider_id=None,
                providers=updated_store.providers,
            )
        save_provider_store(updated_store)
        return _public_provider_dict(provider)


@router.post("/llm/providers/{provider_id}/activate")
def activate_llm_provider(provider_id: ProviderID) -> PublicProvider:
    with _provider_store_mutation_lock():
        store, provider = _load_provider(provider_id)
        missing = _provider_configuration_gaps(provider)
        if missing:
            raise WorkbenchAPIError(
                status_code=422,
                code="LLM_PROVIDER_NOT_CONFIGURED",
                message="LLM provider is not fully configured.",
                details={"fields": missing},
            )
        save_provider_store(
            ProviderStore(active_provider_id=provider.id, providers=store.providers)
        )
        return _public_provider_dict(provider)


@router.delete("/llm/providers/{provider_id}")
def delete_llm_provider(provider_id: ProviderID) -> PublicProvider:
    with _provider_store_mutation_lock():
        store, provider = _load_provider(provider_id)
        remaining_providers = [
            item for item in store.providers if item.id != provider_id
        ]
        active_provider_id = store.active_provider_id
        if active_provider_id == provider_id:
            active_provider_id = next(
                (
                    item.id
                    for item in remaining_providers
                    if _is_provider_configured(item)
                ),
                None,
            )
        save_provider_store(
            ProviderStore(
                active_provider_id=active_provider_id,
                providers=remaining_providers,
            )
        )
        return _public_provider_dict(provider)


def _provider_config(provider: ProviderRecord):
    from ..llm.config import LLMConfig

    try:
        _validate_provider_url(provider.base_url, "base_url")
    except ValueError as exc:
        raise WorkbenchAPIError(
            status_code=422,
            code="LLM_PROVIDER_INVALID",
            message="Provider base_url must be an absolute http or https URL.",
            details={"field": "base_url"},
        ) from exc

    return LLMConfig(
        base_url=provider.base_url,
        api_key=provider.api_key,
        model=provider.model,
        timeout_s=provider.timeout_s,
        data_location=provider.data_location,
        api_format=provider.api_format,
        provider_id=provider.id,
        provider_name=provider.name,
    )


def _fetch_provider_models(provider_id):
    with _provider_store_mutation_lock():
        _, provider = _load_provider(provider_id)
    try:
        return provider, fetch_models(_provider_config(provider))
    except LLMNotConfiguredError as exc:
        raise WorkbenchAPIError(status_code=503, code="LLM_NOT_CONFIGURED", message=str(exc)) from exc
    except LLMUpstreamError as exc:
        raise _upstream_error(exc) from exc


def _provider_configuration_identity(provider):
    return provider.base_url, provider.api_key, provider.model, provider.timeout_s, provider.data_location


def _merge_provider_models(provider_id, merge, *, bootstrap=False):
    provider, reported = _fetch_provider_models(provider_id)
    with _provider_store_mutation_lock():
        store, current = _load_provider(provider_id, environment=bootstrap)
        if _provider_configuration_identity(current) != _provider_configuration_identity(provider):
            raise WorkbenchAPIError(
                status_code=409,
                code="LLM_PROVIDER_CHANGED_DURING_REFRESH",
                message=f"LLM provider {provider_id!r} changed while its models were being refreshed.",
                details={"provider_id": provider_id},
            )
        models = merge(current.models, reported)
        if not bootstrap and current.models == models:
            return _public_provider_dict(current)
        updated = dataclasses.replace(current, models=models)
        replacement = (_replace_provider(store, updated) if store.providers
                       else ProviderStore(active_provider_id=updated.id, providers=[updated]))
        save_provider_store(replacement)
        return _public_provider_dict(updated)


def _discovered_model(item):
    return detected_model(ModelRecord(item.get("display_name") or item["id"], item["id"]), item)


def _refreshed_models(current, reported):
    existing = {model.request_model: model for model in current}
    return [existing.get(model["id"]) or model_from_dict({"display_name": model["id"], "request_model": model["id"]})
            for model in reported]


@router.post("/llm/providers/{provider_id}/models/refresh")
def refresh_llm_provider_models(provider_id: ProviderID) -> PublicProvider:
    return _merge_provider_models(provider_id, _refreshed_models, bootstrap=True)


def detected_model(model: ModelRecord, reported: dict[str, Any]) -> ModelRecord:
    """A configured model with the capabilities its provider reports; the person's
    choices are kept unless the model no longer offers them."""

    changes: dict[str, Any] = {}
    window = reported.get("context_window_tokens")
    if window:
        changes.update(context_window_tokens=window, supports_1m=window >= 1_000_000)
    for key in ("supports_vision", "supports_named_tool_choice"):
        if key in reported:
            changes[key] = reported[key]
    if "reasoning_efforts" in reported:
        efforts = list(reported["reasoning_efforts"])
        # Turning thinking off is a request field, not a listed level: keep it where the model had it.
        if efforts and "none" in model.reasoning_efforts and "none" not in efforts:
            efforts.insert(0, "none")
        changes["reasoning_efforts"] = efforts
    if not changes:
        return model
    return model_from_dict({**model.to_dict(), **changes})


def _detected_models(current, reported):
    by_id = {model["id"]: model for model in reported}
    return [detected_model(model, by_id[model.request_model]) if model.request_model in by_id else model
            for model in current]


@router.post("/llm/providers/{provider_id}/models/detect")
def detect_llm_provider_models(provider_id: ProviderID) -> PublicProvider:
    """Read the provider's model list and update what it reports about the models already
    configured (context window, thinking efforts, image input). No model is added or removed;
    a provider whose list reports nothing leaves its models as they are."""
    return _merge_provider_models(provider_id, _detected_models)


@router.post("/llm/providers/{provider_id}/probe")
def probe_llm_provider(provider_id: ProviderID) -> PublicProvider:
    provider, _ = _fetch_provider_models(provider_id)
    with _provider_store_mutation_lock():
        _, current = _load_provider(provider_id)
        if current != provider:
            raise WorkbenchAPIError(
                status_code=409,
                code="LLM_PROVIDER_CONFLICT",
                message=f"LLM provider {provider_id!r} changed while it was being probed.",
                details={"provider_id": provider_id},
            )
        return _public_provider_dict(current)


@router.post("/llm/chat", responses={504: {"model": ReportDeadlineResponse}})
async def llm_chat(request: AskAIChatRequest, http_request: Request) -> ChatReply:
    if request.project_root is None:
        return await _llm_chat(request, http_request)
    from ..egress import egress_project
    from ..repository.run_repository import require_project_root

    with egress_project(require_project_root(request.project_root)):
        return await _llm_chat(request, http_request)


async def _llm_chat(request: AskAIChatRequest, http_request: Request) -> ChatReply:
    contract = validate_request(request)
    config = _timeout_for_mode(request.mode, load_llm_config())
    messages = chat_messages(request, config)
    fingerprint = request.packet.get("context_fingerprint")
    budget = _ReportRetryBudget(fingerprint if isinstance(fingerprint, str) else None) if contract is not None else None
    model_config = deepseek_v4_request_config(config) if contract is not None else None

    def send(batch, phase):
        return _chat_or_api_error(batch, config, report_retry_budget=budget, report_phase=phase, model_config=model_config)

    if budget is None:
        return await chat_reply(request, contract, messages, send, budget)
    try:
        async with asyncio.timeout(budget.remaining_seconds()):
            reply = await while_connected(http_request, chat_reply(request, contract, messages, send, budget))
        _ensure_report_deadline(budget, phase=budget.phase)
        return reply
    except TimeoutError as exc:
        raise _report_deadline_error(budget, phase=budget.phase) from exc
    except asyncio.CancelledError as exc:
        raise WorkbenchAPIError(status_code=499, code="LLM_REPORT_STOPPED", message="Report generation stopped.") from exc


REPORT_MODE_TIMEOUT_S = 300.0
REPORT_TRANSPORT_RETRY_BACKOFF_S = 0.05


@dataclass
class _ReportRetryBudget:
    """One wall-clock deadline and idempotent retry budget per Report request."""

    fingerprint: str | None = None
    phase: str = "initial_generation"
    draft: StringIO = field(default_factory=StringIO, repr=False)
    previous: str = field(default="", repr=False)
    remaining: int = 1
    attempts: int = 0
    deadline_seconds: float = field(
        default_factory=lambda: float(REPORT_MODE_TIMEOUT_S)
    )
    started_at: float = field(default_factory=time.monotonic)
    provider_call_count: int = 0

    def elapsed_seconds(self) -> float:
        return max(0.0, time.monotonic() - self.started_at)

    def remaining_seconds(self) -> float:
        return self.deadline_seconds - self.elapsed_seconds()


def _timeout_for_mode(mode: str, config):
    if mode != REPORT_MODE or config.timeout_s >= REPORT_MODE_TIMEOUT_S:
        return config
    return replace(config, timeout_s=min(REPORT_MODE_TIMEOUT_S, MAX_TIMEOUT_S))


async def _stream_report(messages, config, model_config, budget):
    if budget.draft.tell() > len(budget.previous):
        budget.previous = budget.draft.getvalue()
    budget.draft = StringIO()
    stream = async_stream_chat_completion(messages, config, model_config=model_config, accept_text_json=True)
    async with aclosing(stream):
        async for event in stream:
            if event["type"] == "text_delta":
                if budget.draft.tell() + len(event["delta"]) > 2_000_000:
                    raise LLMUpstreamError("Report exceeded the document size limit")
                budget.draft.write(event["delta"])
            elif event["type"] == "tool_call":
                raise LLMUpstreamError("Unexpected tool call in report")
            elif event["type"] == "done" and event.get("finish_reason") == "stop" and budget.draft.tell():
                return {"text": budget.draft.getvalue(), "model": event["model"]}
    raise LLMUpstreamError("Provider did not complete the report")


async def _chat_or_api_error(
    messages: list[dict[str, Any]],
    config,
    *,
    report_retry_budget: _ReportRetryBudget | None = None,
    report_phase: str = "provider_call",
    model_config: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    budget = report_retry_budget
    while True:
        call_config = _report_call_config(config, budget, phase=report_phase)
        if budget is not None:
            budget.phase = report_phase
            budget.provider_call_count += 1
        try:
            if budget is None:
                return await asyncio.to_thread(chat_completion, messages, call_config, model_config=model_config)
            result = await _stream_report(messages, call_config, model_config, budget)
            _ensure_report_deadline(budget, phase=report_phase)
            return result
        except LLMNotConfiguredError as exc:
            raise WorkbenchAPIError(status_code=503, code="LLM_NOT_CONFIGURED", message=str(exc)) from exc
        except LLMUpstreamError as exc:
            if budget is not None and (exc.read_timeout or budget.remaining_seconds() <= 0):
                raise _report_deadline_error(budget, phase=report_phase) from exc
            retryable = exc.retryable and (budget is None or exc.transport_failure)
            if budget is not None and retryable and budget.remaining > 0:
                budget.remaining -= 1
                budget.attempts += 1
                await asyncio.sleep(REPORT_TRANSPORT_RETRY_BACKOFF_S)
                continue
            attempts = budget.attempts if budget is not None else 0
            raise WorkbenchAPIError(
                status_code=502,
                code="LLM_UPSTREAM_ERROR",
                message=str(exc),
                details={**exc.model_error_details, "retryable": retryable,
                         "transport_retry_attempted": bool(attempts), "transport_retry_count": attempts},
            ) from exc


def _report_deadline_error(
    budget: _ReportRetryBudget,
    *,
    phase: str,
) -> WorkbenchAPIError:
    text = max(budget.draft.getvalue(), budget.previous, key=len)
    partial = {"text": text, "status": "incomplete", "exportable": False, "context_fingerprint": budget.fingerprint}
    return WorkbenchAPIError(
        status_code=504,
        code="LLM_REPORT_DEADLINE_EXCEEDED",
        message="Report generation exceeded its shared wall-clock deadline.",
        details={
            "phase": phase,
            **({"partial_report": partial} if text.strip() else {}),
            "deadline_seconds": budget.deadline_seconds,
            "elapsed_seconds": round(budget.elapsed_seconds(), 6),
            "provider_call_count": budget.provider_call_count,
            "transport_retry_count": budget.attempts,
        },
    )


def _ensure_report_deadline(
    budget: _ReportRetryBudget | None,
    *,
    phase: str,
) -> None:
    if budget is not None and budget.remaining_seconds() <= 0:
        raise _report_deadline_error(budget, phase=phase)


def _report_call_config(config, budget: _ReportRetryBudget | None, *, phase: str):
    if budget is None:
        return config
    remaining = budget.remaining_seconds()
    if remaining <= 0:
        raise _report_deadline_error(budget, phase=phase)
    return replace(config, timeout_s=min(float(config.timeout_s), remaining))

"""Node-level Ask AI route (v1.6.11 slice A).

``POST /llm/chat`` — advisory-only Q&A over the frontend's sanitized
``ask-ai-context/v1`` packet. The model sees exactly what the packet carries
(previews already truncated client-side); guardrails are restated server-side
in the system prompt. The response is text plus provenance
(``model`` + echoed ``context_fingerprint``) — the seed of the typed,
inspectable AI-operation record targeted for the report slice and v1.7.
"""
from __future__ import annotations

import dataclasses

from dataclasses import dataclass, field, replace

import json
import math
import os
import re
import time
from contextlib import contextmanager
from threading import RLock
from urllib.parse import urlparse
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Path, Request
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute

from ..api_errors import WorkbenchAPIError
from ..egress import CONTEXT_PACKET_KEY
from ..llm import (
    LLMNotConfiguredError,
    LLMUpstreamError,
    chat_completion,
    load_llm_config,
)
from ..llm.client import deepseek_v4_request_config, fetch_models
from ..llm.config import validate_provider_url as _validate_provider_url
from ..llm.provider_store import (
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
from ..report_contract import (
    JOURNAL_FULL_REPORT_STANDARD,
    ReportContractError,
    ReportPacketContract,
    bind_report_figures,
    validate_report_packet,
    validate_report_response,
)
from ..report_quality import ReportQualityResult, principal_result_facts, validate_report_response_quality
from .responses.llm import ChatReply, DiscoveredModels, LlmConfig, ProviderList, PublicProvider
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

SUPPORTED_MODE = "workbench_node_context_v1"
REPORT_MODE = "workbench_report_v1"
FIGURE_MODE = "workbench_figure_context_v1"
MAX_QUESTION_CHARS = 4_000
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

# v1.6.11 slice C — cite-chip report generation. The packet carries a
# deterministic fact_table built client-side from the lineage contexts; the
# model may only reference numbers through [[c:ID]] markers, and the client
# renders every marker from ITS OWN table (never from model output), so a
# hallucinated number cannot become a chip. Figures use the same boundary:
# the model receives numeric source context; Workbench binds packet-owned
# figure markers after the narrative passes the report contract.
_REPORT_PROMPT_HEADER = (
    "You are the report writer of a local Workbench. The JSON "
    "packet below contains a fact_table: the ONLY numbers you may use. Each "
    "fact has an id. It may also contain a figures list. Each figure has an "
    "artifact_id and a numeric source summary.\n"
    "Hard rules (non-negotiable):\n"
    "- Write a structured empirical report in Markdown with these sections: "
    "Title (# heading), Data, Methods, Results, Limitations.\n"
    "- Every number, parameter value or decision you mention MUST come from "
    "the fact_table and MUST be immediately followed by its citation marker "
    "in the exact form [[c:ID]] (e.g. 'R² of 0.86 [[c:c12]]').\n"
    "- Never invent, round differently, or combine numbers not present in "
    "the fact_table. If something is missing, name the gap in Limitations "
    "instead of guessing.\n"
    "- Use only the supplied figures as server-owned evidence. Do not emit "
    "any figure marker, artifact_id, data URI, or image in the Markdown; "
    "Workbench appends each supplied figure marker exactly once after the "
    "narrative passes validation. Never invent a figure or make a pixel-level "
    "claim. If a figure's source is missing, say so instead of guessing.\n"
    "- Advisory text only: no executable actions, no code, no backend payloads.\n"
    "- Write in the language of the user's instruction."
)

_REPORT_CORRECTION_PROMPT = (
    "Your previous report response violated the Workbench report contract. "
    "Rewrite the complete report in Markdown. Fix every listed violation, "
    "preserve the supplied evidence boundary, and do not emit any figure "
    "marker. Workbench binds each supplied figure marker after validation; do "
    "not emit or repeat any figure marker. For journal_full_v1, "
    "keep every required heading, state the research question and limitation "
    "explicitly in the Abstract, and state the evidence or interpretation boundary "
    "explicitly in Limitations. Every numeric token must either be removed or be "
    "copied exactly from a supplied fact and immediately followed by [[c:ID]]; "
    "never round a supplied value. If you cannot locate the exact fact, delete the "
    "entire sentence rather than keeping an unsupported number. Do not explain the "
    "correction; return only the report. "
    "Violations: "
)

_REPORT_NUMERIC_FREE_CORRECTION_PROMPT = (
    "This is the final conservative correction for a journal_full_v1 report. "
    "Return the complete report, not an explanation of the correction. Keep all "
    "required headings, substantive qualitative interpretation, exact supplied "
    "fact citations, and no figure marker. Workbench binds supplied figure "
    "markers after validation. The response "
    "must contain no numeric tokens anywhere in prose: no digits, decimals, "
    "percentages, sample counts, p-values, confidence levels, or rounded estimates. "
    "Delete every unsupported numeric statement rather than paraphrasing or "
    "rounding it. Do not put numbers in headings. This preserves the evidence "
    "boundary when the model cannot reproduce an exact supplied value. "
    "In Limitations, state the evidence boundary and that the report does not "
    "establish causal effects unless the packet explicitly provides a causal design. "
    "Do not explain the correction; return only the report. Violations: "
)

_REPORT_JOURNAL_PROMPT_ADDENDUM = (
    "This packet opts into the journal_full_v1 quality profile. In addition to "
    "the evidence rules above, use exactly these Markdown headings in this order "
    "(copy the heading text verbatim): # Title; ## Abstract; ## Research question "
    "and scope; ## Data; ## Variables and transformations; ## Methods; ## Results; "
    "## Diagnostics and robustness; ## Limitations; ## Conclusion. Do not return "
    "a shortened outline, a list of missing sections, or only a title. Abstract "
    "must state the research question, data/sample, "
    "method, principal result, and limitation. Use the literal phrases "
    "'research question' and 'limitation' in the Abstract. Keep every section substantive; "
    "open the Abstract with the principal conclusion in the outcome's units and its scope. "
    "When registered results are available, include a Markdown table in Results. For a fitted model, "
    "use the variable or contrast as the row and show the estimate, standard error, confidence interval "
    "and p-value wherever the packet supplies them. For non-model results use the registered statistic "
    "and its units. Omit unavailable columns; never calculate or invent missing cells. Cite each "
    "numeric value immediately inside its own cell. Explain the main comparison in prose. "
    "The body floor is approximately 1,200 non-whitespace Chinese characters or "
    "700 English words. When Results cites multiple findings, split it into at "
    "least two titled subsections. Each principal finding must include a claim, "
    "the registered principal estimate in Results when available, its exact value immediately followed by its "
    "fact citation, conditional interpretation, and a limitation or "
    "implication. Diagnostics must say what was performed, not performed, or "
    "unavailable. Use conditional association language unless a causal design "
    "is explicitly present in the packet. Explain missing evidence in "
    "Limitations; do not invent a number or repeat empty prose to make a section "
    "look complete. For model.estimation, explicitly discuss the model "
    "specification and coefficient/estimate interpretation in Methods or Results. "
    "For diagnostics.robustness, explicitly discuss diagnostics, residuals, "
    "robust or standard errors, p-values, confidence intervals, or checks that "
    "were performed or unavailable in Diagnostics and robustness. Every required "
    "capability named in the packet must be discussed in its corresponding "
    "section. Never round a supplied value. Before returning, verify that every "
    "required heading is present, every numeric token is immediately followed by "
    "[[c:ID]], and no figure marker is emitted. In "
    "Limitations, use the literal phrase 'evidence boundary' and state that the "
    "report does not establish causal effects unless the packet explicitly provides "
    "a causal design."
)

_SYSTEM_PROMPT_HEADER = (
    "You are the node assistant of a local Workbench. The user "
    "selected one node of a lineage graph (data -> cleaning -> model -> "
    "diagnostics); the JSON context packet below describes that node, its "
    "upstream path, parameters, metrics and artifact previews.\n"
    "Hard rules (non-negotiable):\n"
    "- Advisory text only. Never output executable actions, code to mutate "
    "the graph, or backend payloads.\n"
    "- Ground every number you cite in the packet. If the packet does not "
    "contain the answer, say so instead of guessing.\n"
    "- The packet holds truncated previews, not full datasets or reports. "
    "Disclose this limit whenever it affects your answer.\n"
    "- Answer in the language the user asked in."
)

_FIGURE_PROMPT_HEADER = (
    "You are the figure assistant of a local Workbench. The user "
    "selected one generated chart. You CANNOT see the image. The JSON packet "
    "below gives the chart type and a safe preview of the numeric artifact the "
    "chart was drawn from.\n"
    "Hard rules (non-negotiable):\n"
    "- Interpret the chart ONLY from the numeric source in the packet; never "
    "claim to see colours, shapes, or pixels.\n"
    "- Ground every statement in the numbers. If the source does not support a "
    "reading, say so instead of guessing.\n"
    "- The preview may be truncated; disclose this limit whenever it affects "
    "your answer.\n"
    "- Advisory text only. Never output executable actions or backend payloads.\n"
    "- Answer in the language the user asked in."
)

# v1.7 G2 step 2 — the user explicitly opted into sending the rendered chart to
# a vision-capable provider. The text-only header above would now be a lie, so
# vision requests get their own header: the image is admissible for visual
# structure, but numbers must still come from the numeric source (a model
# reading values off pixels is exactly the failure mode we avoid).
_FIGURE_VISION_PROMPT_HEADER = (
    "You are the figure assistant of a local Workbench. The user "
    "selected one generated chart and explicitly chose to send you the rendered "
    "image. You are given BOTH the chart image and the JSON packet with its "
    "chart type and a safe preview of the numeric artifact it was drawn from.\n"
    "Hard rules (non-negotiable):\n"
    "- Every NUMBER you state must come from the numeric source in the packet, "
    "never read off the image. Use the image only for visual structure the "
    "numbers cannot show (shape, outliers, overplotting, layout problems).\n"
    "- If image and numbers disagree, trust the numbers and say so.\n"
    "- The preview may be truncated; disclose this limit whenever it affects "
    "your answer.\n"
    "- Advisory text only. Never output executable actions or backend payloads.\n"
    "- Answer in the language the user asked in."
)

# Bound the opt-in payload: these are matplotlib PNGs (tens to hundreds of KB).
MAX_IMAGE_DATA_URL_CHARS = 6_000_000
_IMAGE_DATA_URL_PREFIX = "data:image/png;base64,"


# v1.6.12 T5 (A4) — read-only provider visibility. Returns WHICH provider and
# model /llm/chat will use and whether a key is present — never the key itself
# (not even masked; no prefix, no length). Key management stays in the env
# file by design.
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
    }


class ProviderModelRequest(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)

    display_name: str = Field(min_length=1)
    request_model: str = Field(min_length=1)
    context_window_tokens: int | None = Field(default=None, ge=1)
    supports_1m: bool = False
    supports_vision: bool = False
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
        model="", timeout_s=request.timeout_s,
    )
    try:
        summaries = fetch_models(config)
    except LLMNotConfiguredError as exc:
        raise WorkbenchAPIError(status_code=503, code="LLM_NOT_CONFIGURED", message=str(exc)) from exc
    except LLMUpstreamError as exc:
        raise _upstream_error(exc) from exc
    return {
        "models": [ModelRecord(item["id"], item["id"]).to_dict() for item in summaries],
        "message": "Models discovered" if summaries else "No models returned; enter a model manually.",
    }


def _provider_or_error(provider_id: str) -> ProviderRecord:
    store = _load_provider_store_for_mutation()
    provider = next((item for item in store.providers if item.id == provider_id), None)
    if provider is None and not store.providers and provider_id == "environment":
        provider = environment_provider_from_env()
    if provider is None:
        raise WorkbenchAPIError(
            status_code=404,
            code="LLM_PROVIDER_NOT_FOUND",
            message=f"LLM provider {provider_id!r} was not found.",
        )
    return provider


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
        details={"upstream_status": exc.upstream_status},
    )


def _save_provider_store_or_error(store: ProviderStore) -> None:
    save_provider_store(store)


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
        _save_provider_store_or_error(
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
        store = _load_provider_store_for_mutation()
        existing = next((item for item in store.providers if item.id == provider_id), None)
        if existing is None and not store.providers and provider_id == "environment":
            existing = environment_provider_from_env()
        if existing is None:
            raise WorkbenchAPIError(
                status_code=404,
                code="LLM_PROVIDER_NOT_FOUND",
                message=f"LLM provider {provider_id!r} was not found.",
            )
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
        _save_provider_store_or_error(updated_store)
        return _public_provider_dict(provider)


@router.post("/llm/providers/{provider_id}/activate")
def activate_llm_provider(provider_id: ProviderID) -> PublicProvider:
    with _provider_store_mutation_lock():
        provider = _provider_or_error(provider_id)
        missing = _provider_configuration_gaps(provider)
        if missing:
            raise WorkbenchAPIError(
                status_code=422,
                code="LLM_PROVIDER_NOT_CONFIGURED",
                message="LLM provider is not fully configured.",
                details={"fields": missing},
        )
        store = _load_provider_store_for_mutation()
        _save_provider_store_or_error(
            ProviderStore(active_provider_id=provider.id, providers=store.providers)
        )
        return _public_provider_dict(provider)


@router.delete("/llm/providers/{provider_id}")
def delete_llm_provider(provider_id: ProviderID) -> PublicProvider:
    with _provider_store_mutation_lock():
        provider = _provider_or_error(provider_id)
        store = _load_provider_store_for_mutation()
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
        _save_provider_store_or_error(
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
        provider_id=provider.id,
        provider_name=provider.name,
    )


@router.post("/llm/providers/{provider_id}/models/refresh")
def refresh_llm_provider_models(provider_id: ProviderID) -> PublicProvider:
    with _provider_store_mutation_lock():
        provider = _provider_or_error(provider_id)
    try:
        models = fetch_models(_provider_config(provider))
    except LLMNotConfiguredError as exc:
        raise WorkbenchAPIError(
            status_code=503, code="LLM_NOT_CONFIGURED", message=str(exc)
        ) from exc
    except LLMUpstreamError as exc:
        raise _upstream_error(exc) from exc

    with _provider_store_mutation_lock():
        current_store = _load_provider_store_for_mutation()
        current_provider = next(
            (item for item in current_store.providers if item.id == provider_id), None
        )
        if current_provider is None and not current_store.providers and provider_id == "environment":
            current_provider = environment_provider_from_env()
        if current_provider is None:
            raise WorkbenchAPIError(
                status_code=404,
                code="LLM_PROVIDER_NOT_FOUND",
                message=f"LLM provider {provider_id!r} was not found.",
            )
        if _provider_configuration_identity(current_provider) != (
            _provider_configuration_identity(provider)
        ):
            raise WorkbenchAPIError(
                status_code=409,
                code="LLM_PROVIDER_CHANGED_DURING_REFRESH",
                message=(
                    f"LLM provider {provider_id!r} changed while its models were "
                    "being refreshed."
                ),
                details={"provider_id": provider_id},
            )

        existing_models = {model.request_model: model for model in current_provider.models}
        # Operator metadata and the person's choices survive a refresh unchanged.
        refreshed_models = [
            existing_models.get(model["id"]) or model_from_dict({"display_name": model["id"], "request_model": model["id"]})
            for model in models
        ]
        refreshed = ProviderRecord(
            id=current_provider.id,
            name=current_provider.name,
            icon=current_provider.icon,
            notes=current_provider.notes,
            website_url=current_provider.website_url,
            base_url=current_provider.base_url,
            model=current_provider.model,
            api_key=current_provider.api_key,
            timeout_s=current_provider.timeout_s,
            data_location=current_provider.data_location,
            models=refreshed_models,
        )
        updated_store = (
            ProviderStore(active_provider_id=refreshed.id, providers=[refreshed])
            if not current_store.providers and refreshed.id == "environment"
            else _replace_provider(current_store, refreshed)
        )
        _save_provider_store_or_error(updated_store)
        return _public_provider_dict(refreshed)


def detected_model(model: ModelRecord, reported: dict[str, Any]) -> ModelRecord:
    """A configured model with the capabilities its provider reports; the person's
    choices are kept unless the model no longer offers them."""

    changes: dict[str, Any] = {}
    window = reported.get("context_window_tokens")
    if window:
        changes.update(context_window_tokens=window, supports_1m=window >= 1_000_000)
    if "supports_vision" in reported:
        changes["supports_vision"] = reported["supports_vision"]
    if "reasoning_efforts" in reported:
        efforts = list(reported["reasoning_efforts"])
        # Turning thinking off is a request field, not a listed level: keep it where the model had it.
        if efforts and "none" in model.reasoning_efforts and "none" not in efforts:
            efforts.insert(0, "none")
        changes["reasoning_efforts"] = efforts
    if not changes:
        return model
    return model_from_dict({**model.to_dict(), **changes})


@router.post("/llm/providers/{provider_id}/models/detect")
def detect_llm_provider_models(provider_id: ProviderID) -> PublicProvider:
    """Read the provider's model list and update what it reports about the models already
    configured (context window, thinking efforts, image input). No model is added or removed;
    a provider whose list reports nothing leaves its models as they are."""

    with _provider_store_mutation_lock():
        provider = _provider_or_error(provider_id)
    try:
        reported = {model["id"]: model for model in fetch_models(_provider_config(provider))}
    except LLMNotConfiguredError as exc:
        raise WorkbenchAPIError(status_code=503, code="LLM_NOT_CONFIGURED", message=str(exc)) from exc
    except LLMUpstreamError as exc:
        raise _upstream_error(exc) from exc
    with _provider_store_mutation_lock():
        current_store = _load_provider_store_for_mutation()
        current = next((item for item in current_store.providers if item.id == provider_id), None)
        if current is None:
            raise WorkbenchAPIError(status_code=404, code="LLM_PROVIDER_NOT_FOUND",
                                    message=f"LLM provider {provider_id!r} was not found.")
        models = [detected_model(model, reported[model.request_model]) if model.request_model in reported else model
                  for model in current.models]
        if models == current.models:
            return _public_provider_dict(current)
        updated = dataclasses.replace(current, models=models)
        _save_provider_store_or_error(_replace_provider(current_store, updated))
        return _public_provider_dict(updated)


@router.post("/llm/providers/{provider_id}/probe")
def probe_llm_provider(provider_id: ProviderID) -> PublicProvider:
    with _provider_store_mutation_lock():
        provider = _provider_or_error(provider_id)
    try:
        fetch_models(_provider_config(provider))
    except LLMNotConfiguredError as exc:
        raise WorkbenchAPIError(
            status_code=503, code="LLM_NOT_CONFIGURED", message=str(exc)
        ) from exc
    except LLMUpstreamError as exc:
        raise _upstream_error(exc) from exc

    with _provider_store_mutation_lock():
        current_provider = next(
            (
                item
                for item in _load_provider_store_for_mutation().providers
                if item.id == provider_id
            ),
            None,
        )
        if current_provider is None and provider_id == "environment":
            current_provider = environment_provider_from_env()
        if current_provider is None:
            raise WorkbenchAPIError(
                status_code=404,
                code="LLM_PROVIDER_NOT_FOUND",
                message=f"LLM provider {provider_id!r} was not found.",
            )
        if current_provider != provider:
            raise WorkbenchAPIError(
                status_code=409,
                code="LLM_PROVIDER_CONFLICT",
                message=f"LLM provider {provider_id!r} changed while it was being probed.",
                details={"provider_id": provider_id},
            )
        return _public_provider_dict(current_provider)


def _provider_configuration_identity(
    provider: ProviderRecord,
) -> tuple[str, str, str, float]:
    return (provider.base_url, provider.api_key, provider.model, provider.timeout_s)


class AskAIChatRequest(BaseModel):
    mode: str
    question: str = Field(min_length=1, max_length=MAX_QUESTION_CHARS)
    packet: dict[str, Any]
    response_guardrails: dict[str, Any] | None = None
    # v1.7 G2 step 2 — opt-in only. The client attaches the rendered chart as a
    # PNG data URL after the user explicitly agreed to send it to the provider.
    # Absent by default: the standing policy is binaries-excluded.
    image_data_url: str | None = Field(default=None, max_length=MAX_IMAGE_DATA_URL_CHARS)
    # The project whose data-sharing policy governs this send and records its audit.
    project_root: str | None = Field(default=None, max_length=4096)


@router.post("/llm/chat")
def llm_chat(request: AskAIChatRequest) -> ChatReply:
    if request.project_root is None:
        return _llm_chat(request)
    from pathlib import Path as FilePath

    from ..egress import egress_project

    root = FilePath(request.project_root).expanduser().resolve()
    if not root.is_dir():
        raise WorkbenchAPIError(
            status_code=404,
            code="PROJECT_NOT_FOUND",
            message="Workbench project was not found.",
            details={"project_root": str(root)},
        )
    with egress_project(root):
        return _llm_chat(request)


def _llm_chat(request: AskAIChatRequest) -> ChatReply:
    if request.mode not in (SUPPORTED_MODE, REPORT_MODE, FIGURE_MODE):
        raise WorkbenchAPIError(
            status_code=422,
            code="LLM_CHAT_UNSUPPORTED_MODE",
            message=f"Unsupported mode: {request.mode!r}",
            details={"supported_modes": [SUPPORTED_MODE, REPORT_MODE, FIGURE_MODE]},
        )
    if request.question.strip() == "":
        raise WorkbenchAPIError(
            status_code=422,
            code="LLM_CHAT_EMPTY_QUESTION",
            message="Question must not be blank",
        )

    report_contract: ReportPacketContract | None = None
    if request.mode == REPORT_MODE:
        try:
            report_contract = validate_report_packet(request.packet)
        except ReportContractError as exc:
            raise WorkbenchAPIError(
                status_code=422,
                code="LLM_REPORT_PACKET_INVALID",
                message=str(exc),
                details={"violations": list(exc.violations)},
            ) from exc

    config = load_llm_config()
    config = _timeout_for_mode(request.mode, config)
    _validate_image_optin(request, config)
    messages = [
        {"role": "system", "content": _build_system_prompt(request), CONTEXT_PACKET_KEY: request.packet},
        {"role": "user", "content": _build_user_content(request)},
    ]
    report_retry_budget = _ReportRetryBudget() if report_contract is not None else None
    report_model_config = (
        deepseek_v4_request_config(config) if report_contract is not None else None
    )
    result = _chat_or_api_error(
        messages,
        config,
        report_retry_budget=report_retry_budget,
        report_phase="initial_generation",
        model_config=report_model_config,
    )
    text = result["text"]
    report_quality: ReportQualityResult | None = None
    if report_contract is not None:
        try:
            text, report_quality = _validate_report_text(text, report_contract)
        except ReportContractError as first_error:
            report_quality = getattr(first_error, "quality", None)
            citation_hint = _report_citation_hint(report_contract)
            principal_packet = _report_correction_evidence(request.packet, report_contract)
            principal_hint = (
                "In Results, explain a principal finding and copy its value with its attached citation "
                "from the correction evidence below. Omit any withheld values. "
                if principal_packet else ""
            )
            correction_prompt = _REPORT_CORRECTION_PROMPT + citation_hint + principal_hint
            forbidden_numeric_tokens = _forbidden_numeric_tokens(
                first_error.violations
            )
            if forbidden_numeric_tokens:
                correction_prompt += (
                    "Forbidden numeric tokens in the corrected response: "
                    + ", ".join(forbidden_numeric_tokens)
                    + ". Delete every occurrence unless it is copied exactly "
                    "from a fact and immediately cited. "
                )
            retry_messages = [
                *messages,
                {
                    "role": "user",
                    **principal_packet,
                    "content": correction_prompt
                    + "; ".join(first_error.violations)[:1_000],
                },
            ]
            retry_result = _chat_or_api_error(
                retry_messages,
                config,
                report_retry_budget=report_retry_budget,
                report_phase="contract_correction",
                model_config=report_model_config,
            )
            final_retry_succeeded = False
            try:
                text, report_quality = _validate_report_text(
                    retry_result["text"], report_contract
                )
            except ReportContractError as second_error:
                final_error = second_error
                second_quality = getattr(second_error, "quality", None)
                failed_quality = second_quality or report_quality
                second_forbidden_numeric_tokens = _forbidden_numeric_tokens(
                    second_error.violations
                )
                retry_count = 1
                if (
                    report_contract.report_standard == JOURNAL_FULL_REPORT_STANDARD
                    and (second_forbidden_numeric_tokens or principal_packet and any(
                        issue.code in {"numeric_value_mismatch", "principal_result_missing"}
                        for issue in getattr(second_quality, "violations", ())
                    ))
                ):
                    retry_count = 2
                    final_retry_messages = [
                        *messages,
                        {
                            "role": "user",
                            **principal_packet,
                            "content": (
                                ((_REPORT_CORRECTION_PROMPT + principal_hint) if principal_packet
                                 else _REPORT_NUMERIC_FREE_CORRECTION_PROMPT)
                                + citation_hint
                                + "; ".join(second_error.violations)[:1_000]
                            ),
                        },
                    ]
                    final_retry_result = _chat_or_api_error(
                        final_retry_messages,
                        config,
                        report_retry_budget=report_retry_budget,
                        report_phase="final_correction",
                        model_config=report_model_config,
                    )
                    try:
                        text, report_quality = _validate_report_text(
                            final_retry_result["text"], report_contract
                        )
                    except ReportContractError as final_contract_error:
                        final_error = final_contract_error
                        failed_quality = (
                            getattr(final_contract_error, "quality", None)
                            or failed_quality
                        )
                    else:
                        result = final_retry_result
                        final_retry_succeeded = True
                if not final_retry_succeeded:
                    raise WorkbenchAPIError(
                        status_code=502,
                        code="LLM_RESPONSE_CONTRACT_INVALID",
                        message=(
                            "The LLM returned a report that did not satisfy the "
                            "Workbench evidence and figure contract after retries."
                        ),
                        details={
                            "retry_attempted": True,
                            "retry_count": retry_count,
                            "transport_retry_attempted": bool(
                                report_retry_budget and report_retry_budget.attempts
                            ),
                            "transport_retry_count": (
                                report_retry_budget.attempts
                                if report_retry_budget is not None
                                else 0
                            ),
                            "violations": list(final_error.violations),
                            "report_quality": (
                                _quality_response_payload(failed_quality)
                                if failed_quality is not None
                                else None
                            ),
                        },
                    ) from final_error
            if not final_retry_succeeded:
                result = retry_result

    response = {
        "text": text,
        "model": result["model"],
        "context_fingerprint": request.packet.get("context_fingerprint"),
    }
    if report_quality is not None:
        response["report_quality"] = _quality_response_payload(report_quality)
    return response


# A whole-report request is structurally the largest call this endpoint makes.
# The ceiling is shared by initial generation, corrective rounds, and the one
# transport retry; no individual round may reset the user's wall-clock budget.
REPORT_MODE_TIMEOUT_S = 300.0
REPORT_TRANSPORT_RETRY_BACKOFF_S = 0.05


@dataclass
class _ReportRetryBudget:
    """One wall-clock deadline and idempotent retry budget per Report request."""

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


def _chat_or_api_error(
    messages: list[dict[str, Any]],
    config,
    *,
    report_retry_budget: _ReportRetryBudget | None = None,
    report_phase: str = "provider_call",
    model_config: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    call_config = _report_call_config(
        config,
        report_retry_budget,
        phase=report_phase,
    )
    if report_retry_budget is not None:
        report_retry_budget.provider_call_count += 1
    try:
        result = chat_completion(messages, call_config, model_config=model_config)
        _ensure_report_deadline(report_retry_budget, phase=report_phase)
        return result
    except LLMNotConfiguredError as exc:
        raise WorkbenchAPIError(
            status_code=503, code="LLM_NOT_CONFIGURED", message=str(exc)
        ) from exc
    except LLMUpstreamError as exc:
        if (
            report_retry_budget is not None
            and exc.retryable
            and report_retry_budget.remaining > 0
        ):
            report_retry_budget.remaining -= 1
            report_retry_budget.attempts += 1
            time.sleep(REPORT_TRANSPORT_RETRY_BACKOFF_S)
            retry_config = _report_call_config(
                config,
                report_retry_budget,
                phase=report_phase,
            )
            report_retry_budget.provider_call_count += 1
            try:
                result = chat_completion(
                    messages,
                    retry_config,
                    model_config=model_config,
                )
                _ensure_report_deadline(
                    report_retry_budget,
                    phase=report_phase,
                )
                return result
            except LLMNotConfiguredError as retry_error:
                raise WorkbenchAPIError(
                    status_code=503,
                    code="LLM_NOT_CONFIGURED",
                    message=str(retry_error),
                ) from retry_error
            except LLMUpstreamError as retry_error:
                raise WorkbenchAPIError(
                    status_code=502,
                    code="LLM_UPSTREAM_ERROR",
                    message=str(retry_error),
                    details={
                        "upstream_status": retry_error.upstream_status,
                        "retryable": retry_error.retryable,
                        "transport_retry_attempted": True,
                        "transport_retry_count": report_retry_budget.attempts,
                    },
                ) from retry_error
        raise WorkbenchAPIError(
            status_code=502,
            code="LLM_UPSTREAM_ERROR",
            message=str(exc),
            details={
                "upstream_status": exc.upstream_status,
                "retryable": exc.retryable,
                "transport_retry_attempted": bool(
                    report_retry_budget and report_retry_budget.attempts
                ),
                "transport_retry_count": (
                    report_retry_budget.attempts
                    if report_retry_budget is not None
                    else 0
                ),
            },
        ) from exc


def _report_deadline_error(
    budget: _ReportRetryBudget,
    *,
    phase: str,
) -> WorkbenchAPIError:
    return WorkbenchAPIError(
        status_code=504,
        code="LLM_REPORT_DEADLINE_EXCEEDED",
        message="Report generation exceeded its shared wall-clock deadline.",
        details={
            "phase": phase,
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


def _validate_image_optin(request: AskAIChatRequest, config) -> None:
    """Fail closed on the image opt-in: figure mode + vision model + PNG only."""

    if request.image_data_url is None:
        return
    if request.mode != FIGURE_MODE:
        raise WorkbenchAPIError(
            status_code=422,
            code="LLM_CHAT_IMAGE_NOT_ALLOWED",
            message="An image may only be sent in figure mode.",
            details={"mode": request.mode},
        )
    if not request.image_data_url.startswith(_IMAGE_DATA_URL_PREFIX):
        raise WorkbenchAPIError(
            status_code=422,
            code="LLM_CHAT_IMAGE_INVALID",
            message="The chart image must be a base64 PNG data URL.",
        )
    if not config.supports_vision:
        raise WorkbenchAPIError(
            status_code=422,
            code="LLM_CHAT_VISION_UNSUPPORTED",
            message=(
                "The active model is not marked as vision-capable; "
                "the chart image was not sent."
            ),
            details={"model": config.model or None},
        )


def _build_user_content(request: AskAIChatRequest) -> Any:
    """Text-only by default; OpenAI-compatible multimodal parts when opted in."""

    if request.image_data_url is None:
        return request.question
    return [
        {"type": "text", "text": request.question},
        {"type": "image_url", "image_url": {"url": request.image_data_url}},
    ]


def _build_system_prompt(request: AskAIChatRequest) -> str:
    if request.mode == REPORT_MODE:
        header = _REPORT_PROMPT_HEADER
        if request.packet.get("report_standard") == "journal_full_v1":
            header = f"{header}\n{_REPORT_JOURNAL_PROMPT_ADDENDUM}"
            capabilities = request.packet.get("required_capabilities", [])
            if isinstance(capabilities, list) and capabilities:
                header = (
                    f"{header}\nRequired capabilities for this packet: "
                    + ", ".join(str(item) for item in capabilities)
                    + "."
                )
    elif request.mode == FIGURE_MODE:
        header = (
            _FIGURE_VISION_PROMPT_HEADER
            if request.image_data_url is not None
            else _FIGURE_PROMPT_HEADER
        )
    else:
        header = _SYSTEM_PROMPT_HEADER
    sections = [header]
    guardrails = request.response_guardrails or request.packet.get("response_guardrails")
    if guardrails:
        sections.append(
            "Client-declared guardrails (all must hold):\n"
            + json.dumps(guardrails, ensure_ascii=False, sort_keys=True)
        )
    # The packet itself travels beside this prose, so the egress checkpoint
    # filters it as structure (CONTEXT_PACKET_KEY).
    sections.append("Context packet:\n")
    return "\n\n".join(sections)


def _validate_report_text(
    text: str,
    contract: ReportPacketContract,
) -> tuple[str, ReportQualityResult | None]:
    if contract.report_standard is None:
        narrative = validate_report_response(
            text,
            contract,
            require_figure_markers=False,
        )
        return bind_report_figures(narrative, contract), None
    quality = validate_report_response_quality(
        text,
        contract,
        require_figure_markers=False,
    )
    if not quality.is_exportable:
        messages = [violation.message for violation in quality.violations]
        error = ReportContractError(
            "report quality contract failed: " + "; ".join(messages)[:2_000],
            violations=messages or [f"report quality status: {quality.status}"],
        )
        # Keep the structured result attached to the retry error so a failed
        # second attempt can tell the user which sections/evidence are missing.
        setattr(error, "quality", quality)
        raise error
    bound = bind_report_figures(quality.normalized_text, contract)
    # Re-run the quality adapter against the final server-owned response so
    # figure_counts and normalized_text describe exactly what the consumer
    # receives, while the provider phase above remains marker-free.
    final_quality = validate_report_response_quality(bound, contract)
    return bound, final_quality


def _quality_response_payload(result: ReportQualityResult) -> dict[str, Any]:
    payload = result.to_dict()
    payload.pop("normalized_text", None)
    return payload


def _forbidden_numeric_tokens(violations: tuple[str, ...]) -> tuple[str, ...]:
    prefix = "numeric citation missing for "
    return tuple(
        dict.fromkeys(
            violation.removeprefix(prefix).strip()
            for violation in violations
            if violation.startswith(prefix)
            and violation.removeprefix(prefix).strip()
        )
    )


def _report_correction_evidence(packet: dict, contract: ReportPacketContract) -> dict:
    if contract.report_standard != JOURNAL_FULL_REPORT_STANDARD:
        return {}
    # Keep copyable values in their original attributed fact records, under
    # the same structured egress filter as the first request.
    facts = principal_result_facts(
        fact for fact in packet["fact_table"] if fact["id"] not in contract.excluded_fact_ids
    )
    if not facts:
        return {}
    return {CONTEXT_PACKET_KEY: {"fact_table": [
        {**fact, "value": f"{fact['value']} [[c:{fact['id']}]]"} for fact in facts[:8]
    ]}}


def _report_citation_hint(contract: ReportPacketContract) -> str:
    """Give corrective calls copy-safe markers without weakening validation."""

    usable_ids = sorted(contract.fact_ids - contract.excluded_fact_ids)
    if not usable_ids:
        return ""
    markers = ", ".join(f"[[c:{fact_id}]]" for fact_id in usable_ids)
    return (
        "Results must include at least one valid supplied fact citation. "
        "Valid citation markers for this packet are: "
        + markers
        + ". Digits inside these citation marker IDs are exempt from the "
        "numeric checks on prose; keep the marker exact and attach it to the "
        "claim supported by that fact. "
    )

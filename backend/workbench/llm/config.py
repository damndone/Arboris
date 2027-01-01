"""LLM provider configuration, resolved per request.

Per-request resolution (no module-level cache) keeps tests monkeypatchable and
lets a running server pick up key changes without restart.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urlparse

from .provider_store import (
    ApiFormat,
    DEFAULT_API_FORMAT,
    DataLocation,
    ProviderRecord,
    ProviderStoreError,
    environment_provider_from_env,
    explicit_config_path,
    load_provider_store_strict,
)

DEFAULT_TIMEOUT_S = 60.0

# `source` values for a config that is unusable BECAUSE the operator-pinned
# store is broken. These must never fall through to the environment or default
# config: the one real-provider call this system ever made by accident happened
# exactly that way (explicit path missing → silent environment fallback).
SOURCE_EXPLICIT_CONFIG_MISSING = "explicit_config_missing"
SOURCE_EXPLICIT_CONFIG_INVALID = "explicit_config_invalid"
SOURCE_EXPLICIT_CONFIG_UNCONFIGURED = "explicit_config_unconfigured"

ConfigSource = Literal[
    "local",
    "environment",
    "none",
    "explicit_config_missing",
    "explicit_config_invalid",
    "explicit_config_unconfigured",
    "config_invalid",
]


def validate_provider_url(value: str | None, field_name: str) -> str | None:
    if value is None:
        return None
    try:
        parsed = urlparse(value)
        parsed.port  # Force validation of malformed/out-of-range ports.
    except ValueError as exc:
        raise ValueError(
            f"{field_name} must be an absolute http or https URL"
        ) from exc
    if (
        any(character.isspace() for character in value)
        or parsed.scheme not in {"http", "https"}
        or not parsed.netloc
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or "?" in value
        or "#" in value
    ):
        raise ValueError(f"{field_name} must be an absolute http or https URL")
    return value.rstrip("/")


@dataclass(frozen=True)
class LLMConfig:
    base_url: str
    api_key: str
    model: str
    timeout_s: float = DEFAULT_TIMEOUT_S
    provider_id: str = ""
    provider_name: str = ""
    source: ConfigSource = "none"
    context_window_tokens: int | None = None
    supports_1m: bool = False
    context_limit_tokens: int | None = None
    supports_vision: bool = False
    data_location: DataLocation = "remote"
    #: The efforts the model accepts; None: decided by the model id (DeepSeek V4).
    reasoning_efforts: tuple[str, ...] | None = None
    reasoning_effort: str | None = None
    stream_usage: bool = False
    supports_named_tool_choice: bool | None = None
    api_format: ApiFormat = DEFAULT_API_FORMAT

    @property
    def messages_api(self) -> bool:
        return self.api_format == "anthropic-messages"

    @property
    def requires_stream_usage(self) -> bool:
        return self.messages_api or self.stream_usage or self.base_url.rstrip("/") == "https://integrate.api.nvidia.com/v1"

    def is_configured(self) -> bool:
        return all(value.strip() for value in (self.base_url, self.api_key, self.model))

    def configuration_error_message(self) -> str:
        """The reason this config cannot be used for a call-out, stated truthfully.

        A broken explicit store must not be reported as plain "not configured" —
        the operator DID configure something; the file they pinned is gone or
        unreadable, and no fallback was consulted on purpose.
        """

        if self.source == "config_invalid":
            return (
                "LLM provider store is invalid or unreadable. Refusing to fall "
                "back to the environment; repair the provider configuration."
            )
        if self.source == SOURCE_EXPLICIT_CONFIG_MISSING:
            return (
                "WORKBENCH_LLM_CONFIG_PATH is set but the file does not exist. "
                "Refusing to fall back to the environment or default provider "
                "configuration; restore the file or unset the variable."
            )
        if self.source == SOURCE_EXPLICIT_CONFIG_INVALID:
            return (
                "WORKBENCH_LLM_CONFIG_PATH is set but the file is not a valid "
                "provider store. Refusing to fall back to the environment or "
                "default provider configuration; fix the file or unset the variable."
            )
        if self.source == SOURCE_EXPLICIT_CONFIG_UNCONFIGURED:
            return (
                "WORKBENCH_LLM_CONFIG_PATH is set but its active provider is not "
                "fully configured. Refusing to fall back to the environment or "
                "default provider configuration; complete the provider or unset "
                "the variable."
            )
        return (
            "LLM is not configured. Set a provider base URL, API key and model."
        )


def load_llm_config() -> LLMConfig:
    explicit = explicit_config_path()
    if explicit is not None:
        # The operator pinned the config source. A missing or unreadable file is
        # a configuration ERROR, not "use something else": falling through to
        # the environment here is how an offline smoke run once made a real
        # provider call. Fail closed — no call-out can use this config, and the
        # message says exactly why.
        if not explicit.is_file():
            return LLMConfig(
                base_url="", api_key="", model="",
                source=SOURCE_EXPLICIT_CONFIG_MISSING,
            )
        try:
            store = load_provider_store_strict(explicit)
        except ProviderStoreError:
            return LLMConfig(
                base_url="", api_key="", model="",
                source=SOURCE_EXPLICIT_CONFIG_INVALID,
            )
    else:
        try:
            store = load_provider_store_strict()
        except ProviderStoreError:
            return LLMConfig(base_url="", api_key="", model="", source="config_invalid")

    provider = next(
        (
            candidate
            for candidate in store.providers
            if candidate.id == store.active_provider_id
        ),
        None,
    )
    if provider is not None:
        local_config = _config_from_provider(provider, source="local")
        if local_config.is_configured():
            return local_config

    if explicit is not None:
        return LLMConfig(
            base_url="",
            api_key="",
            model="",
            source=SOURCE_EXPLICIT_CONFIG_UNCONFIGURED,
        )

    provider = environment_provider_from_env()
    if provider is not None:
        return _config_from_provider(provider, source="environment")

    return LLMConfig(base_url="", api_key="", model="", source="none")


def _config_from_provider(provider: ProviderRecord, *, source: ConfigSource) -> LLMConfig:
    try:
        validate_provider_url(provider.base_url, "base_url")
    except ValueError:
        base_url = ""
    else:
        base_url = provider.base_url

    model = provider.model
    # Evaluation runs compare models of one provider without changing the
    # person's selection: WORKBENCH_AGENT_MODEL names another of its models.
    # A name the provider does not list leaves the config unconfigured.
    override = os.environ.get("WORKBENCH_AGENT_MODEL", "").strip()
    if override:
        if not any(item.request_model == override for item in provider.models):
            return LLMConfig(base_url="", api_key="", model="", source=source)
        model = override
    model_record = next(
        (item for item in provider.models if item.request_model == model),
        None,
    )
    return LLMConfig(
        base_url=base_url,
        api_key=provider.api_key,
        model=model,
        timeout_s=provider.timeout_s,
        provider_id=provider.id,
        provider_name=provider.name,
        data_location=provider.data_location,
        api_format=provider.api_format,
        source=source,
        # The window the Agent works within: the model's, capped by the person's limit.
        context_window_tokens=(
            model_record.effective_window_tokens if model_record is not None else None
        ),
        context_limit_tokens=model_record.context_limit_tokens if model_record is not None else None,
        supports_1m=model_record.supports_1m if model_record is not None else False,
        supports_vision=(
            model_record.supports_vision if model_record is not None else False
        ),
        reasoning_efforts=model_record.reasoning_efforts if model_record is not None else None,
        reasoning_effort=model_record.reasoning_effort if model_record is not None else None,
        supports_named_tool_choice=model_record.supports_named_tool_choice if model_record else None,
    )

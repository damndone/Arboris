"""LLM provider settings and report-writing chat."""

from __future__ import annotations

from typing import Literal, NotRequired

from typing_extensions import TypedDict

from ...llm.config import ConfigSource
from ...llm.provider_store import ApiFormat, ModelRecord
from ...report_quality import ReportQualityStatus
from .common import view_of

ProviderModel = view_of(ModelRecord, "ProviderModel", supports_named_tool_choice=NotRequired[bool])


class LlmConfig(TypedDict):
    data_location: NotRequired[Literal["local", "remote"]]
    api_format: ApiFormat
    configured: bool
    base_url: str | None
    model: str | None
    key_present: bool
    timeout_s: float
    provider_id: str | None
    provider_name: str | None
    source: ConfigSource
    context_window_tokens: int | None
    supports_1m: bool
    supports_vision: bool


class PublicProvider(TypedDict):
    """A provider as the API shows it: never its key, only whether one is set."""

    id: str
    name: str
    icon: str
    notes: str
    website_url: str | None
    base_url: str | None
    model: str
    timeout_s: float
    models: list[ProviderModel]
    key_present: bool
    data_location: NotRequired[Literal["local", "remote"]]
    api_format: NotRequired[ApiFormat]


class ProviderList(TypedDict):
    active_provider_id: str | None
    providers: list[PublicProvider]


class DiscoveredModels(TypedDict):
    models: list[ProviderModel]
    message: str


class ReportQualityViolation(TypedDict):
    code: str
    message: str
    subject: NotRequired[str]


class ReportQuality(TypedDict):
    status: ReportQualityStatus
    violations: list[ReportQualityViolation]
    missing_sections: list[str]
    missing_capabilities: list[str]
    missing_evidence: list[str]
    missing_abstract_elements: list[str]
    unavailable_capabilities: list[str]
    results_subsection_count: int
    cited_fact_ids: list[str]
    figure_counts: dict[str, int]


class ChatReply(TypedDict):
    text: str
    model: str
    context_fingerprint: str | None
    report_quality: NotRequired[ReportQuality]


class PartialReport(TypedDict):
    status: Literal["incomplete"]
    exportable: Literal[False]
    text: str
    context_fingerprint: str | None


class ReportDeadlineDetails(TypedDict):
    phase: str
    deadline_seconds: float
    elapsed_seconds: float
    provider_call_count: int
    transport_retry_count: int
    partial_report: NotRequired[PartialReport]


class ReportDeadlineError(TypedDict):
    code: Literal["LLM_REPORT_DEADLINE_EXCEEDED"]
    message: str
    details: ReportDeadlineDetails


class ReportDeadlineResponse(TypedDict):
    error: ReportDeadlineError

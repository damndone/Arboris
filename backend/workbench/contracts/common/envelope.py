"""Strict, JSON-safe envelopes for versioned cross-seam packets."""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any


class TracePayloadError(ValueError):
    """A payload that does not match its registered schema."""


@dataclass(frozen=True, slots=True)
class TraceSchemaDescriptor:
    """The package-neutral part of one versioned Core Trace schema."""

    payload_schema: str
    required: tuple[str, ...]
    optional: tuple[str, ...] = ()
    forbidden: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        for field, value in (
            ("payload_schema", self.payload_schema),
            ("required", self.required),
            ("optional", self.optional),
            ("forbidden", self.forbidden),
        ):
            if field == "payload_schema":
                if not isinstance(value, str) or not value or len(value) > 256:
                    raise TracePayloadError("payload_schema must be bounded non-empty text")
                continue
            if not isinstance(value, tuple) or any(
                not isinstance(item, str) or not item or len(item) > 128
                for item in value
            ):
                raise TracePayloadError(f"{field} must contain bounded field names")
            if len(set(value)) != len(value):
                raise TracePayloadError(f"{field} must not contain duplicate field names")
        if set(self.required) & set(self.optional):
            raise TracePayloadError("required and optional trace fields must be disjoint")
        if set(self.forbidden) & (set(self.required) | set(self.optional)):
            raise TracePayloadError("forbidden trace fields must be outside the schema")

    def to_schema(self) -> "TraceSchemaDescriptor":
        return self

    def validate(self, payload: dict[str, Any], *, event_type: str) -> None:
        keys = set(payload)
        missing = [key for key in self.required if key not in keys]
        if missing:
            raise TracePayloadError(
                f"{event_type}: payload is missing required field(s): {', '.join(missing)}"
            )
        smuggled = sorted(keys & set(self.forbidden))
        if smuggled:
            raise TracePayloadError(
                f"{event_type}: field(s) {', '.join(smuggled)} do not belong in a trace. "
                "The Core Trace records what occurred; labels, rewards and scores are "
                "the v1.8.2 evaluation harness's job (DEC-TRACE-001)."
            )
        unexpected = sorted(keys - set(self.required) - set(self.optional))
        if unexpected:
            raise TracePayloadError(
                f"{event_type}: unexpected payload field(s): {', '.join(unexpected)}"
            )


def trace_descriptors(
    fields: dict[str, frozenset[str]],
) -> dict[str, TraceSchemaDescriptor]:
    return {
        event_type: TraceSchemaDescriptor(
            payload_schema=event_type.replace(".", "-").replace("_", "-") + "/v1",
            required=tuple(sorted(event_fields)),
        )
        for event_type, event_fields in fields.items()
    }


class ContractError(ValueError):
    """Raised when a public packet violates its locked contract."""


def require_exact_keys(
    value: Mapping[str, object], required: set[str], name: str
) -> None:
    """Reject absent, unexpected, and non-string keys without coercion."""

    if not isinstance(value, Mapping):
        raise ContractError(f"{name} must be a mapping")
    if any(type(key) is not str for key in value):
        raise ContractError(f"{name} mapping keys must be strings")

    unknown = set(value) - required
    missing = required - set(value)
    if unknown:
        raise ContractError(f"unknown {name} field: " + ", ".join(sorted(unknown)))
    if missing:
        raise ContractError(f"missing {name} field: " + ", ".join(sorted(missing)))


def freeze_json(value: Any, path: str = "value") -> Any:
    """Return immutable, recursively finite JSON-compatible storage.

    Contracts retain their supplied semantics exactly: values are never coerced,
    omitted fields are never defaulted, and mapping keys must already be strings.
    """

    if value is None or type(value) in {str, bool, int}:
        return value
    if type(value) is float:
        if not math.isfinite(value):
            raise ContractError(f"{path} must contain only finite numbers")
        return value
    if isinstance(value, Mapping):
        frozen: dict[str, Any] = {}
        for key, item in value.items():
            if type(key) is not str:
                raise ContractError(f"{path} mapping keys must be strings")
            frozen[key] = freeze_json(item, f"{path}.{key}")
        return MappingProxyType(frozen)
    if isinstance(value, (list, tuple)):
        return tuple(freeze_json(item, f"{path}[]") for item in value)
    raise ContractError(
        f"{path} contains unsupported JSON-compatible leaf {type(value).__name__}"
    )


def thaw_json(value: Any) -> Any:
    """Return a mutable JSON-shaped copy of a frozen contract value."""

    if isinstance(value, Mapping):
        return {key: thaw_json(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [thaw_json(item) for item in value]
    return value


def _require_non_empty_string(value: Any, field_name: str) -> None:
    if type(value) is not str or not value:
        raise ContractError(f"{field_name} must be a non-empty string")


@dataclass(frozen=True)
class PacketEnvelope:
    """Minimal immutable envelope for a named, versioned contract payload."""

    contract: str
    contract_version: str
    producer_version: str
    payload: Mapping[str, Any]

    def __post_init__(self) -> None:
        for field_name in ("contract", "contract_version", "producer_version"):
            _require_non_empty_string(getattr(self, field_name), field_name)
        if not isinstance(self.payload, Mapping):
            raise ContractError("payload must be a mapping")
        object.__setattr__(self, "payload", freeze_json(self.payload, "payload"))

    def to_dict(self) -> dict[str, Any]:
        return {
            "contract": self.contract,
            "contract_version": self.contract_version,
            "producer_version": self.producer_version,
            "payload": thaw_json(self.payload),
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "PacketEnvelope":
        require_exact_keys(
            value,
            {"contract", "contract_version", "producer_version", "payload"},
            "envelope",
        )
        return cls(
            contract=value["contract"],
            contract_version=value["contract_version"],
            producer_version=value["producer_version"],
            payload=value["payload"],
        )


FULL_REQUEST_FIELDS = ("operation_id", "target", "preconditions", "changes", "evidence_refs", "expected_effect", "risks")


@dataclass(frozen=True)
class OperationRequest:
    """An operation's existing fields, without caller-owned scope authority.

    Registry validation and ProposalStore's sequence normalization retain their
    original ordering; constructing the envelope performs no new validation.
    """

    operation_id: str
    target: dict[str, Any]
    preconditions: dict[str, Any]
    changes: dict[str, Any]
    evidence_refs: Iterable[str]
    expected_effect: Iterable[str]
    risks: Iterable[str]
    operation_version: str = "v1"

    @classmethod
    def from_arguments(cls, arguments: Mapping[str, Any]) -> OperationRequest:
        """Adapt the existing tool schema without changing its wire fields."""

        return cls(
            operation_id=arguments["operation_id"],
            operation_version=arguments.get("operation_version", "v1"),
            target=arguments["target"],
            preconditions=arguments["preconditions"],
            changes=arguments["changes"],
            evidence_refs=arguments["evidence_refs"],
            expected_effect=arguments["expected_effect"],
            risks=arguments["risks"],
        )

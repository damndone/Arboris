"""Check Notebook and capability receipts against one declared artifact contract."""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, fields
from types import MappingProxyType
from typing import Any, Callable, Iterable, Mapping, Sequence

from ..contracts.agent.notebook_option import (
    ARTIFACT_MATCH_DIMENSIONS, ARTIFACT_NOT_EVALUATED_DIMENSIONS, ArtifactContract,
)
from ..custom_capability.canonical import domain_digest
from .trace_contracts import CapabilityTraceEvent, build_trace_event

CONTRACT_PROFILE = "artifact-identity-type-count/v1"
NOT_EVALUATED_DIMENSIONS = ARTIFACT_NOT_EVALUATED_DIMENSIONS
PASSED = "passed"
PASSED_WITH_WARNINGS = "passed_with_warnings"
FAILED = "failed"
COMMITTABLE_VALIDATION_STATUSES = frozenset({PASSED, PASSED_WITH_WARNINGS})

ARTIFACT_CONTRACT_V11 = "ArtifactContractValidation@1.1"
ARTIFACT_CONTRACT_V11_PROFILE = "artifact-contract-lineage-consumer/v1"
ARTIFACT_V11_CHECKED_DIMENSIONS = ARTIFACT_MATCH_DIMENSIONS + (
    "lineage", "consumer_projection", "run_attempt", "option_revision",
)
ARTIFACT_V11_NOT_EVALUATED_DIMENSIONS = NOT_EVALUATED_DIMENSIONS
_DOMAIN = "workbench.capability_factory.artifact_contract_validation/v1"
_BINDINGS = ("lineage_ref", "consumer_projection_ref", "run_attempt_ref", "option_revision_ref")
_PRODUCT_FIELDS = {"artifact_id", "artifact_type", "step", "artifact_ref", "facet", *_BINDINGS}
_SEVERITY = {
    "ARTIFACT_REQUIRED_MISSING": "blocking", "ARTIFACT_OPTIONAL_MISSING": "warning",
    "ARTIFACT_TYPE_MISMATCH": "blocking", "ARTIFACT_STEP_MISMATCH": "blocking",
    "ARTIFACT_COUNT_MISMATCH": "blocking", "ARTIFACT_UNDECLARED": "informational",
    "ARTIFACT_BINDING_MISMATCH": "blocking", "ARTIFACT_FACET_UNDECLARED": "blocking",
}
_HEX = frozenset("0123456789abcdef")


class ExecutionReceiptError(ValueError):
    """Raised when a receipt or aggregate cannot be trusted."""


def receipt_text(value: Any, field: str, *, maximum: int = 512) -> str:
    if not isinstance(value, str) or not value or len(value) > maximum:
        raise ExecutionReceiptError(f"{field} must be bounded non-empty text")
    if any(ord(char) < 0x20 for char in value):
        raise ExecutionReceiptError(f"{field} contains a control character")
    return value


def receipt_digest(value: Any, field: str) -> str:
    text = receipt_text(value, field, maximum=64)
    if len(text) != 64 or any(char not in _HEX for char in text):
        raise ExecutionReceiptError(f"{field} must be a lowercase SHA-256 digest")
    return text


def _issue(code, artifact_id, detail, **extra):
    return {"code": code, "severity": _SEVERITY[code], "artifact_id": artifact_id, "detail": detail, **extra}


def _status(issues):
    severities = {item["severity"] for item in issues}
    if "blocking" in severities:
        return FAILED
    return PASSED_WITH_WARNINGS if "warning" in severities else PASSED


def _expectation_issues(item, records):
    key = item.artifact_id
    if not records:
        kind = "required" if item.required else "optional"
        yield _issue(f"ARTIFACT_{kind.upper()}_MISSING", key, f"{kind} artifact {key} was not registered")
        return
    for field, code in (("artifact_type", "ARTIFACT_TYPE_MISMATCH"), ("step", "ARTIFACT_STEP_MISMATCH")):
        expected = getattr(item, field)
        if expected is None:
            continue
        wrong = sorted({str(row.get(field)) for row in records if row.get(field) != expected})
        if wrong:
            detail = f"expected {field} {expected!r}, found {', '.join(map(repr, wrong))}"
            yield _issue(code, key, detail, **{f"expected_{field}": expected, f"observed_{field}s": wrong})
    count = len(records) if item.step is None else sum(row.get("step") == item.step for row in records)
    if count != item.count:
        yield _issue("ARTIFACT_COUNT_MISMATCH", key, f"expected {item.count} instance(s), found {count}",
                     expected_count=item.count, observed_count=count)


def _contract_issues(contract, records):
    by_id = defaultdict(list)
    for row in records:
        by_id[row.get("artifact_id")].append(row)
    for item in contract.expected:
        yield from _expectation_issues(item, by_id.pop(item.artifact_id, ()))
    undeclared = Counter()
    for key, rows in by_id.items():
        undeclared[str(key)] += len(rows)
    for key, count in sorted(undeclared.items()):
        yield _issue("ARTIFACT_UNDECLARED", key, f"{count} artifact(s) not named by the contract were registered",
                     observed_count=count)


def validate_produced_artifacts(contract: ArtifactContract, produced: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Validate registered identities, independently of execution success or payload schemas."""
    issues = list(_contract_issues(contract, map(dict, produced)))
    return {
        "contract_profile": CONTRACT_PROFILE,
        "validation_status": _status(issues),
        "checked_dimensions": list(ARTIFACT_MATCH_DIMENSIONS),
        "not_evaluated_dimensions": list(NOT_EVALUATED_DIMENSIONS),
        "issues": issues,
    }


def _product(record, index):
    if not isinstance(record, Mapping):
        raise ExecutionReceiptError(f"produced artifact {index} must be an object")
    item = dict(record)
    if item.keys() != _PRODUCT_FIELDS:
        raise ExecutionReceiptError(f"produced artifact {index} has unknown or missing fields")
    for name in ("artifact_id", "artifact_type", "step", "facet"):
        if name != "step" or item[name] is not None:
            receipt_text(item[name], name, maximum=256)
    for name in (*_BINDINGS, "artifact_ref"):
        receipt_digest(item[name], name)
    return item


def _bounded_issue(item):
    if not isinstance(item, Mapping) or item.keys() != {"code", "severity", "artifact_id", "detail"}:
        raise ExecutionReceiptError("artifact validation issue fields are invalid")
    issue = {key: receipt_text(item[key], f"issue.{key}", maximum=limit)
             for key, limit in (("code", 128), ("severity", 32), ("artifact_id", 256), ("detail", 512))}
    if _SEVERITY.get(issue["code"]) != issue["severity"]:
        raise ExecutionReceiptError("artifact validation issue severity is invalid")
    return MappingProxyType(issue)


@dataclass(frozen=True, slots=True)
class ArtifactContractValidationV11:
    """Bounded aggregate result used by completion and active-head gates."""

    aggregate_ref: str
    option_revision_ref: str
    run_attempt_ref: str
    consumer_projection_ref: str
    lineage_ref: str
    validation_status: str
    issues: tuple[Mapping[str, str], ...]
    artifact_refs: tuple[str, ...]
    checked_dimensions: tuple[str, ...] = ARTIFACT_V11_CHECKED_DIMENSIONS
    not_evaluated_dimensions: tuple[str, ...] = ARTIFACT_V11_NOT_EVALUATED_DIMENSIONS
    contract_version: str = ARTIFACT_CONTRACT_V11

    def __post_init__(self) -> None:
        if self.contract_version != ARTIFACT_CONTRACT_V11:
            raise ExecutionReceiptError("artifact validation contract is unsupported")
        object.__setattr__(self, "aggregate_ref", receipt_digest(self.aggregate_ref, "aggregate_ref"))
        for field in ("option_revision_ref", "run_attempt_ref", "consumer_projection_ref", "lineage_ref"):
            object.__setattr__(self, field, receipt_digest(getattr(self, field), field))
        for name, dimensions in (("checked_dimensions", ARTIFACT_V11_CHECKED_DIMENSIONS),
                                 ("not_evaluated_dimensions", NOT_EVALUATED_DIMENSIONS)):
            value = getattr(self, name)
            if not isinstance(value, (list, tuple)) or tuple(value) != dimensions:
                raise ExecutionReceiptError(f"artifact {name} differs from the v1.1 profile")
            object.__setattr__(self, name, dimensions)
        if not isinstance(self.issues, (tuple, list)) or len(self.issues) > 128:
            raise ExecutionReceiptError("artifact validation issues exceed the bounded limit")
        issues = tuple(_bounded_issue(issue) for issue in self.issues)
        if self.validation_status != _status(issues):
            raise ExecutionReceiptError("artifact validation status conflicts with its issues")
        object.__setattr__(self, "issues", issues)
        if not isinstance(self.artifact_refs, (tuple, list)) or len(self.artifact_refs) > 256:
            raise ExecutionReceiptError("artifact refs are not a bounded unique sequence")
        refs = tuple(receipt_digest(item, "artifact_refs item") for item in self.artifact_refs)
        if len(set(refs)) != len(refs):
            raise ExecutionReceiptError("artifact refs are not a bounded unique sequence")
        object.__setattr__(self, "artifact_refs", refs)
        if self.aggregate_ref != domain_digest(_DOMAIN, self._payload_without_ref()):
            raise ExecutionReceiptError("artifact aggregate ref does not match its contents")

    def _payload_without_ref(self) -> dict[str, Any]:
        return {
            "contract_version": self.contract_version,
            "option_revision_ref": self.option_revision_ref,
            "run_attempt_ref": self.run_attempt_ref,
            "consumer_projection_ref": self.consumer_projection_ref,
            "lineage_ref": self.lineage_ref,
            "validation_status": self.validation_status,
            "issues": [dict(item) for item in self.issues],
            "artifact_refs": list(self.artifact_refs),
            "checked_dimensions": list(self.checked_dimensions),
            "not_evaluated_dimensions": list(self.not_evaluated_dimensions),
        }

    def to_dict(self) -> dict[str, Any]:
        return {"contract_version": self.contract_version, "aggregate_ref": self.aggregate_ref, **self._payload_without_ref()}

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "ArtifactContractValidationV11":
        if not isinstance(value, Mapping) or value.keys() != {field.name for field in fields(cls)}:
            raise ExecutionReceiptError("artifact validation aggregate fields are invalid")
        return cls(**value)


def validate_artifact_contract_v11(
    contract: ArtifactContract,
    produced: Sequence[Mapping[str, Any]],
    *,
    option_revision_ref: str,
    run_attempt_ref: str,
    consumer_projection_ref: str,
    lineage_ref: str,
    allowed_facets: Iterable[str],
    trace_sink: Callable[[CapabilityTraceEvent], None] | None = None,
) -> ArtifactContractValidationV11:
    """Validate identity/count plus every v1.1 aggregate binding."""

    if not isinstance(contract, ArtifactContract):
        raise ExecutionReceiptError("artifact contract must be an ArtifactContract")
    pins = {
        "option_revision_ref": receipt_digest(option_revision_ref, "option_revision_ref"),
        "run_attempt_ref": receipt_digest(run_attempt_ref, "run_attempt_ref"),
        "consumer_projection_ref": receipt_digest(consumer_projection_ref, "consumer_projection_ref"),
        "lineage_ref": receipt_digest(lineage_ref, "lineage_ref"),
    }
    facets = {receipt_text(item, "allowed facet", maximum=256) for item in allowed_facets}
    normalized, issues, references = [], [], []
    for index, record in enumerate(produced):
        if index >= 256:
            raise ExecutionReceiptError("artifact refs are not a bounded unique sequence")
        item = _product(record, index)
        normalized.append(item)
        references.append(item["artifact_ref"])
        for field in _BINDINGS:
            if item[field] != pins[field]:
                issues.append(_issue("ARTIFACT_BINDING_MISMATCH", item["artifact_id"],
                                     f"{field} does not match the execution aggregate"))
        if item["facet"] not in facets:
            issues.append(_issue("ARTIFACT_FACET_UNDECLARED", item["artifact_id"],
                                 "artifact facet is not declared by the admitted consumer projection"))
    for issue in _contract_issues(contract, normalized):
        issues.append(_issue(issue["code"], str(issue["artifact_id"]), str(issue["detail"])))
        if len(issues) > 128:
            raise ExecutionReceiptError("artifact validation issues exceed the bounded limit")
    payload = {
        "contract_version": ARTIFACT_CONTRACT_V11,
        **pins,
        "validation_status": _status(issues),
        "issues": issues,
        "artifact_refs": references,
        "checked_dimensions": list(ARTIFACT_V11_CHECKED_DIMENSIONS),
        "not_evaluated_dimensions": list(NOT_EVALUATED_DIMENSIONS),
    }
    result = ArtifactContractValidationV11(aggregate_ref=domain_digest(_DOMAIN, payload), **payload)
    if trace_sink is not None:
        trace_sink(
            build_trace_event(
                event_type="artifact_contract.v11.validation.completed",
                payload={
                    "aggregate_ref": result.aggregate_ref,
                    "option_revision_ref": result.option_revision_ref,
                    "run_attempt_ref": result.run_attempt_ref,
                    "outcome": result.validation_status,
                },
            )
        )
    return result

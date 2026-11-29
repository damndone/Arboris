"""Version facts recorded at estimation and reused when an analysis is replayed."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

V1 = "v1"
V2 = "v2"
# The opt-in v1.9.1 IV implementation predates the versioned Rust engine.
LEGACY_FAST = "v1.9.1-fast"
LEGACY_POLICY = "v1"
POISSON_HC0_POLICY = "v2"


VERSIONS_KEY = "estimation_engine_versions"
VERSION_FIELDS = frozenset({
    "requested_engine_version", "numerical_engine_version", "inference_policy_version", "engine_fallback_reason",
})


class ResultVersionError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        self.code = code
        super().__init__(f"{code}: {message}")


@dataclass(frozen=True)
class ResultVersions:
    requested: str
    used: str
    policy: str = LEGACY_POLICY
    fallback_reason: str | None = None

    def as_dict(self) -> dict[str, str]:
        receipt = {
            "requested_engine_version": self.requested,
            "numerical_engine_version": self.used,
            "inference_policy_version": self.policy,
        }
        if self.fallback_reason:
            receipt["engine_fallback_reason"] = self.fallback_reason
        return receipt

    @classmethod
    def from_dict(cls, value: object, *, model_id: str | None = None) -> ResultVersions:
        if not isinstance(value, Mapping) or set(value) - VERSION_FIELDS:
            raise ResultVersionError("RESULT_VERSIONS_INVALID", "Unexpected version evidence.")
        requested = value.get("requested_engine_version")
        used = value.get("numerical_engine_version")
        if requested not in (V1, V2, LEGACY_FAST) or used not in (requested, V1):
            raise ResultVersionError("RESULT_VERSIONS_INVALID", "Unknown engine selection.")
        policy = value.get("inference_policy_version")
        if policy != LEGACY_POLICY and (policy, requested, used, model_id) != (
            POISSON_HC0_POLICY, V2, V2, "poisson_1"
        ):
            raise ResultVersionError("INFERENCE_POLICY_VERSION_UNAVAILABLE", "The saved inference policy is unavailable.")
        reason = value.get("engine_fallback_reason")
        if ((requested != used and (not isinstance(reason, str) or not reason.strip()))
                or (requested == used and "engine_fallback_reason" in value)):
            raise ResultVersionError("RESULT_VERSIONS_INVALID", "Invalid engine fallback reason.")
        return cls(requested, used, policy, reason)

    @classmethod
    def for_result(cls, value: object, result: Mapping[str, Any]) -> ResultVersions:
        selection = cls.from_dict(value, model_id=result.get("model_id"))
        if selection.policy == POISSON_HC0_POLICY and (
            result.get("model_type"), result.get("engine"), result.get("covariance_estimator")
        ) != ("poisson", "arboris-estimation", "HC0"):
            raise ResultVersionError("INFERENCE_POLICY_EVIDENCE_MISMATCH", "Expected native Poisson HC0 evidence.")
        return selection

    def stamp(self, result: dict[str, Any]) -> dict[str, Any]:
        # Explicit legacy engines reproduce the original serialized packet. A
        # new run's public envelope also carries its independently saved receipt.
        if self.requested in (V1, LEGACY_FAST):
            return result
        return {**result, VERSIONS_KEY: self.as_dict()}

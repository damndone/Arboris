"""Version facts recorded at estimation and reused when an analysis is replayed."""
from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from math import sqrt
from typing import Any

V1 = "v1"
V2 = "v2"
LEGACY_FAST = "v1.9.1-fast"
LEGACY_POLICY = "v1"
POISSON_HC0_POLICY = "v2"
PROJECTED_HC_POLICY = "v3"
FIT_POLICY_KEY = "fit_policy_version"
CURRENT_FIT_POLICY = 7
_fit_policy: ContextVar[int | None] = ContextVar(FIT_POLICY_KEY, default=None)


_requested_engine = ContextVar("requested_engine", default=None)


def bind_engine_request(versions):
    if _fit_policy.get() is not None:
        _requested_engine.set(versions.requested)


def full_probability():
    return fit_policy() >= 6 and _requested_engine.get() != V1


def legacy_probabilities(result):
    version = result.get(FIT_POLICY_KEY)
    receipt = result.get(VERSIONS_KEY)
    return (result.get("schema_version")==1 and (type(version) is not int or version < 6 or
            isinstance(receipt,Mapping) and receipt.get("requested_engine_version") == V1))


def fit_policy() -> int:
    """Revision of the fit, independent of the numerical engine and parameter coordinates."""
    return _fit_policy.get() or CURRENT_FIT_POLICY


def record_fit_policy(form: dict[str, Any], *, new_analysis: bool) -> None:
    if new_analysis and CURRENT_FIT_POLICY > 1 and form.get("mode") != "import":
        form[FIT_POLICY_KEY] = CURRENT_FIT_POLICY
    recorded_fit_policy(form)


def recorded_fit_policy(form: Mapping[str, Any]) -> int:
    version = form.get(FIT_POLICY_KEY, 1)
    if type(version) is not int or not 1 <= version <= CURRENT_FIT_POLICY:
        raise ResultVersionError("FIT_POLICY_UNAVAILABLE", "Unknown fit policy. Start a new analysis.")
    return version


@contextmanager
def applying_fit_policy(form: Mapping[str, Any]) -> Iterator[None]:
    token = _fit_policy.set(recorded_fit_policy(form))
    engine = _requested_engine.set(form.get("estimation_engine"))
    try:
        yield
    finally:
        _requested_engine.reset(engine)
        _fit_policy.reset(token)


VERSIONS_KEY = "estimation_engine_versions"
VERSION_FIELDS = frozenset({
    "requested_engine_version", "numerical_engine_version", "inference_policy_version", "engine_fallback_reason",
    "method_version",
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
    method_version: int | None = None

    def as_dict(self) -> dict[str, Any]:
        receipt: dict[str, Any] = {
            "requested_engine_version": self.requested,
            "numerical_engine_version": self.used,
            "inference_policy_version": self.policy,
        }
        if self.fallback_reason:
            receipt["engine_fallback_reason"] = self.fallback_reason
        if self.method_version is not None:
            receipt["method_version"] = self.method_version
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
        if policy != LEGACY_POLICY and not ((requested, used) == (V2, V2) and _policy_result(policy, model_id)):
            raise ResultVersionError("INFERENCE_POLICY_VERSION_UNAVAILABLE", "The saved inference policy is unavailable.")
        reason = value.get("engine_fallback_reason")
        if ((requested != used and (not isinstance(reason, str) or not reason.strip()))
                or (requested == used and "engine_fallback_reason" in value)):
            raise ResultVersionError("RESULT_VERSIONS_INVALID", "Invalid engine fallback reason.")
        version = value.get("method_version")
        if "method_version" in value:
            from .family import MODEL_FAMILY_CONTRACTS

            if type(version) is not int or not any(
                model_id in contract.expected_artifacts and version in contract.method_versions[1:]
                for contract in MODEL_FAMILY_CONTRACTS.values()
            ):
                raise ResultVersionError("METHOD_VERSION_UNAVAILABLE", "Unknown method version for this model.")
        return cls(requested, used, policy, reason, version)

    @classmethod
    def for_result(cls, value: object, result: Mapping[str, Any]) -> ResultVersions:
        selection = cls.from_dict(value, model_id=result.get("model_id"))
        if "method_version" in result and (type(result["method_version"]) is not int
                                          or result["method_version"] != (selection.method_version or 1)):
            raise ResultVersionError("RESULT_VERSIONS_INVALID", "Method version disagrees with the model receipt.")
        source = _policy_result(selection.policy, result.get("model_id"))
        if source and (source[0] != result.get("model", result.get("model_type"))
                       or (result.get("engine"), result.get("covariance_estimator")) != ("arboris-estimation", source[1])):
            raise ResultVersionError("INFERENCE_POLICY_EVIDENCE_MISMATCH",
                                     "The saved policy needs the native robust fit that produced it.")
        return selection

    def stamp(self, result: dict[str, Any]) -> dict[str, Any]:
        if self.requested in (V1, LEGACY_FAST) and self.method_version is None:
            return result
        return {**result, VERSIONS_KEY: self.as_dict()}


def _policy_result(policy: object, model_id: object) -> tuple[str, str] | None:
    """The model type and covariance estimator a robust inference policy may describe."""
    from .family import MODEL_FAMILY_CONTRACTS

    if (policy, model_id) == (POISSON_HC0_POLICY, "poisson_1"):
        return "poisson", "HC0"
    if policy != PROJECTED_HC_POLICY:
        return None
    return next(((contract.family, contract.projected_covariance) for contract in MODEL_FAMILY_CONTRACTS.values()
                 if contract.projected_covariance and model_id in contract.expected_artifacts), None)


def method_facts(result: Mapping[str, Any]) -> dict[str, Any]:
    from .family import MODEL_FAMILY_CONTRACTS
    from .presentation import legacy_linear_fit

    contract = MODEL_FAMILY_CONTRACTS.get(result.get("model_type"))
    if not contract or len(contract.method_versions) == 1:
        if legacy_linear_fit(result) and not result.get("method_notice"):
            return {"method_notice": "This saved fit stores the linear predictor. Start a new analysis for "
                                     "predictions on the outcome scale."}
        return {"method_notice": result["method_notice"]} if result.get("method_notice") else {}
    receipt = result.get(VERSIONS_KEY, {})
    version = receipt.get("method_version", result.get("method_version", 1))
    if type(version) is not int or version not in contract.method_versions:
        raise ResultVersionError("METHOD_VERSION_UNAVAILABLE", "Unknown method version for this model.")
    facts: dict[str, Any] = {"method_version": version}
    if version == 1:
        facts["method_notice"] = contract.legacy_method_notice
    elif result.get("method_notice"):
        facts["method_notice"] = result["method_notice"]
    if type(result.get("always_treated_excluded")) is int:
        facts["always_treated_excluded"] = result["always_treated_excluded"]
    return facts


def verify_kernel_coefficients(result: Mapping[str, Any], kernel: Mapping[str, Any]) -> None:
    terms = result.get("coefficients")
    names = kernel["param_names"]
    if (not isinstance(terms, Mapping) or set(terms) != set(names)
            or kernel["vcov_param_names"] != names or "coef_vcov" not in kernel["interfaces"]
            or any(not isinstance(terms[name], Mapping)
                   or terms[name].get("estimate") != kernel["params"][i]
                   or kernel["vcov"][i][i] < 0
                   or terms[name].get("std_error") != sqrt(kernel["vcov"][i][i])
                   for i, name in enumerate(names))):
        raise ResultVersionError("INFERENCE_POLICY_EVIDENCE_MISMATCH",
                                 "Coefficients or standard errors disagree with the inference kernel.")


def verify_native_ols(result: Mapping[str, Any], kernel: Mapping[str, Any] | None) -> None:
    if (not kernel or result.get("engine") != "arboris-estimation" or result.get("covariance_estimator") != "HC1"
            or (kernel.get("model_id"), kernel.get("model_type"), kernel.get("vcov_scope"),
                kernel.get("reference_distribution"), kernel.get("covariance_estimator"), kernel.get("nobs"))
            != (result["model_id"], "ols", "full", "t", "HC1", result["nobs"])
            or kernel.get("df_resid") != result["covariance_evidence"]["effective_df"]):
        raise ResultVersionError("INFERENCE_POLICY_EVIDENCE_MISMATCH", "Expected one full native OLS HC1 fit.")
    verify_kernel_coefficients(result, kernel)


def poisson_versions_after_fit(versions: ResultVersions, result: Mapping[str, Any], covariance: str | None,
                               kernel: Mapping[str, Any] | None) -> ResultVersions:
    robust = covariance == "robust"
    estimator = "HC0" if robust else "nonrobust"
    if (covariance not in ("robust", "unadjusted") or not kernel
            or (kernel.get("model_id"), kernel.get("model_type"), kernel.get("vcov_scope"),
                kernel.get("reference_distribution"), kernel.get("covariance_estimator"))
            != ("poisson_1", "poisson", "full", "z", estimator)
            or (not robust and result.get("covariance_estimator") not in (None, "nonrobust"))):
        raise ResultVersionError("INFERENCE_POLICY_EVIDENCE_MISMATCH",
                                 "Poisson inference kernel disagrees with the requested covariance.")
    if robust:
        verify_kernel_coefficients(result, kernel)
        policy = versions.policy if versions.policy == PROJECTED_HC_POLICY else POISSON_HC0_POLICY
        selection = replace(versions, policy=policy)
        return ResultVersions.for_result(selection.as_dict(), result)
    return versions

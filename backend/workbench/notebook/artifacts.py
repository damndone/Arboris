"""Resolve declared artifact types for notebook options and validate the resulting records."""
from __future__ import annotations

from collections.abc import Callable, Mapping
from types import MappingProxyType
from typing import Any, Iterable, NamedTuple

from ..contracts.common.errors import OperationValidationError
from ..contracts.model.family import MODEL_FAMILY_CONTRACTS
from ..contracts.workflow.recipes import RECIPE_CONTRACTS
from ..contracts.model.arma_garch import ARMA_GARCH_PACK_ID
from ..engine.packs import ARMA_GARCH_RESULT_ID
from ..capability_factory.artifact_validation import (
    COMMITTABLE_VALIDATION_STATUSES,
    CONTRACT_PROFILE,
    FAILED,
    NOT_EVALUATED_DIMENSIONS,
    PASSED,
    PASSED_WITH_WARNINGS,
    validate_produced_artifacts,
)
from ..contracts.agent.notebook_option import ARTIFACT_MATCH_DIMENSIONS, ArtifactContract, ExpectedArtifact
from .errors import ArtifactContractEmpty, ArtifactNotDeclarable, ArtifactSchemaContractUnsupported


def notebook_workflow_capability_ids() -> tuple[str, ...]:
    """Only families and recipes with a declared input and result contract are workflow-executable."""
    return tuple(sorted({*MODEL_FAMILY_CONTRACTS, *RECIPE_CONTRACTS}))


_TIME_SERIES_JSON_ARTIFACTS = (
    "ts.analysis_contract",
    "ts.analysis_view_manifest",
    "ts.arma_candidates",
    "ts.arma_diagnostics",
    "ts.arma_selection",
    "ts.arma_vs_garch_comparison",
    "ts.chart.abs_return_vs_volatility",
    "ts.chart.acf",
    "ts.chart.conditional_variance",
    "ts.chart.conditional_volatility",
    "ts.chart.in_sample_interval_comparison",
    "ts.chart.model_comparison",
    "ts.chart.pacf",
    "ts.chart.qq",
    "ts.chart.quantile_exceptions",
    "ts.chart.residual_acf",
    "ts.chart.residual_pacf",
    "ts.chart.residual_series",
    "ts.chart.rolling_interval",
    "ts.chart.series_transform",
    "ts.chart.squared_residual_acf",
    "ts.chart.squared_residual_series",
    "ts.chart.squared_standardized_residual_series",
    "ts.chart.standardized_residual_series",
    "ts.conditional_series",
    "ts.data_audit",
    "ts.final_diagnostics",
    "ts.final_model",
    "ts.forecast_metrics",
    "ts.next_forecast",
    "ts.parameters",
    "ts.report",
    "ts.rolling_forecasts",
    "ts.train_validation_split",
    "ts.transform_profile",
    "ts.volatility_candidates",
    "ts.volatility_selection",
)


ARTIFACT_VOCABULARY_VERSION = "arma-garch-artifacts/v1"


CAPABILITY_ARTIFACT_VOCABULARY_VERSION = "workbench-capability-artifacts/v1"


DECLARED_ARTIFACT_TYPES = MappingProxyType(
    {
        **{artifact_id: "time_series_json" for artifact_id in _TIME_SERIES_JSON_ARTIFACTS},
        "ts.artifact_manifest": "time_series_manifest",
    }
)


_CAPABILITY_PRIMARY_ARTIFACTS = {
    **{
        family: contract.published_artifact_types
        for family, contract in MODEL_FAMILY_CONTRACTS.items()
    },
    ARMA_GARCH_RESULT_ID: dict(RECIPE_CONTRACTS[ARMA_GARCH_PACK_ID].artifact_types),
    **{
        contract.recipe_id: dict(contract.artifact_types)
        for contract in RECIPE_CONTRACTS.values()
    },
}


CAPABILITY_ARTIFACT_TYPES = MappingProxyType(
    {
        capability_id: MappingProxyType(dict(artifact_types))
        for capability_id, artifact_types in _CAPABILITY_PRIMARY_ARTIFACTS.items()
    }
)


def capability_artifact_types(capability_id: str) -> MappingProxyType:
    """Return the server-published artifact ids for one executable capability."""

    return CAPABILITY_ARTIFACT_TYPES.get(capability_id, MappingProxyType({}))


def workflow_primary_artifacts(
    steps: Any,
    publish: Callable[[str], Mapping[str, str]] = capability_artifact_types,
) -> tuple[dict[str, str], dict[str, int], frozenset[str]]:
    """Derive model result types and counts from the workflow's actual model steps."""

    artifact_types: dict[str, str] = {}
    counts: dict[str, int] = {}
    families: set[str] = set()
    for step in steps if isinstance(steps, list) else []:
        if not isinstance(step, Mapping) or step.get("operation_id") != "model.genesis":
            continue
        spec = step.get("spec")
        if not isinstance(spec, Mapping):
            continue
        family = spec.get("model_family")
        if not isinstance(family, str) or not family:
            raise OperationValidationError("model.genesis workflow step requires a registered model_family")
        branches = spec.get("branches")
        branch_count = len(branches) if isinstance(branches, list) else 0
        published = publish(family)
        if branch_count and not published:
            raise OperationValidationError(
                "model.genesis model_family has no published primary artifact: " + family
            )
        if spec.get("by_group"):
            published = BY_GROUP_ARTIFACT_TYPES
        families.add(family)
        for artifact_id, artifact_type in published.items():
            if artifact_types.setdefault(artifact_id, artifact_type) != artifact_type:
                raise OperationValidationError(
                    "model family artifact vocabulary assigns conflicting types to: " + artifact_id
                )
            counts[artifact_id] = counts.get(artifact_id, 0) + branch_count
    return artifact_types, counts, frozenset(families)


BY_GROUP_ARTIFACT_TYPES = MappingProxyType({"by_group_collection": "metadata"})


class WorkflowProducts(NamedTuple):
    types: dict[str, str]
    counts: dict[str, int]
    capabilities: frozenset[str]
    manifest: str | None


def workflow_products(steps, notebook_id, option_id, proposal_hash, publish=capability_artifact_types):
    """The option author and server validator use the same identities and counts."""
    from .workflow_artifacts import WORKFLOW_RESULT_ARTIFACT_TYPE, p7_capability_ids_from_steps, workflow_result_artifact_id

    types, counts, families = workflow_primary_artifacts(steps, publish)
    packs = p7_capability_ids_from_steps(steps)
    manifest = None
    if packs:
        manifest = workflow_result_artifact_id(notebook_id=notebook_id, option_id=option_id, proposal_hash=proposal_hash)
        types[manifest], counts[manifest] = WORKFLOW_RESULT_ARTIFACT_TYPE, 1
    return WorkflowProducts(types, counts, families | packs, manifest)


def expected_results(types, counts):
    return tuple(ExpectedArtifact(key, kind, required=True, count=counts.get(key, 1), step=None)
                 for key, kind in sorted(types.items()))


def by_group_artifact_types(operation_id: str, changes: Any) -> MappingProxyType | None:
    """The published artifacts of a by-group model option, or None for any other option."""
    if operation_id != "model.genesis" or not isinstance(changes, dict):
        return None
    params = changes.get("model_params")
    return BY_GROUP_ARTIFACT_TYPES if isinstance(params, dict) and params.get("by_group") else None


def is_declared(artifact_id: str) -> bool:
    return artifact_id in DECLARED_ARTIFACT_TYPES


def declared_type(artifact_id: str) -> str | None:
    return DECLARED_ARTIFACT_TYPES.get(artifact_id)


__all__ = [
    "CONTRACT_PROFILE", "build_artifact_contract", "validate_produced_artifacts",
    "ARTIFACT_VOCABULARY_VERSION",
    "BY_GROUP_ARTIFACT_TYPES",
    "by_group_artifact_types",
    "CAPABILITY_ARTIFACT_TYPES",
    "CAPABILITY_ARTIFACT_VOCABULARY_VERSION",
    "DECLARED_ARTIFACT_TYPES",
    "capability_artifact_types",
    "declared_type",
    "is_declared",
    "workflow_primary_artifacts",
]


_UNSUPPORTED_EXPECTATION_KEYS = ("schema_ref", "schema", "payload_schema")


def build_artifact_contract(
    expectations: Iterable[ExpectedArtifact | Mapping[str, Any]],
    *,
    additional_artifact_types: Mapping[str, str] | None = None,
) -> ArtifactContract:
    """Turn agent-supplied expectations into the locked contract, or refuse."""

    expected: list[ExpectedArtifact] = []
    published_types = {
        **dict(additional_artifact_types or {}),
    }
    for item in expectations:
        if isinstance(item, ExpectedArtifact):
            candidate = item
        else:
            unsupported = [key for key in _UNSUPPORTED_EXPECTATION_KEYS if key in item]
            if unsupported:
                raise ArtifactSchemaContractUnsupported(
                    "artifact expectations may not declare "
                    f"{', '.join(sorted(unsupported))}: v1.8.1 checks "
                    f"{', '.join(ARTIFACT_MATCH_DIMENSIONS)} only, and accepting a "
                    "payload-schema field without checking it would misrepresent "
                    "what was validated (spec §5.3)",
                    unsupported_fields=sorted(unsupported),
                )
            candidate = ExpectedArtifact(
                artifact_id=str(item["artifact_id"]),
                artifact_type=str(item["artifact_type"]),
                required=bool(item.get("required", True)),
                count=int(item.get("count", 1)),
                step=item.get("step"),
            )
        if candidate.required:
            _assert_declarable(candidate, additional_artifact_types=published_types)
        expected.append(candidate)
    if not expected:
        raise ArtifactContractEmpty(
            "an option must declare at least one expected artifact; an empty "
            "artifact contract cannot prove that an executed result is auditable"
        )
    return ArtifactContract(expected=tuple(expected))


def _assert_declarable(
    candidate: ExpectedArtifact,
    *,
    additional_artifact_types: Mapping[str, str] | None = None,
) -> None:
    additional = dict(additional_artifact_types or {})
    if not is_declared(candidate.artifact_id) and candidate.artifact_id not in additional:
        raise ArtifactNotDeclarable(
            f"{candidate.artifact_id!r} is not in the published artifact vocabulary, "
            "so it may not be declared required; an agent that can require an "
            "artifact nothing produces can fail a healthy run (spec §5.4)",
            artifact_id=candidate.artifact_id,
        )
    expected_type = declared_type(candidate.artifact_id) or additional.get(candidate.artifact_id)
    if candidate.artifact_type != expected_type:
        raise ArtifactNotDeclarable(
            f"{candidate.artifact_id!r} is declared as {expected_type!r}, not "
            f"{candidate.artifact_type!r}; a required expectation the system can "
            "never satisfy is not a contract",
            artifact_id=candidate.artifact_id,
            declared_artifact_type=expected_type,
        )


__all__ = [
    "COMMITTABLE_VALIDATION_STATUSES",
    "CONTRACT_PROFILE",
    "FAILED",
    "NOT_EVALUATED_DIMENSIONS",
    "PASSED",
    "PASSED_WITH_WARNINGS",
    "build_artifact_contract",
    "validate_produced_artifacts",
]

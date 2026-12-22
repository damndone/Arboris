"""Source-bound planner construction shared by HTTP and an active Agent turn."""
from __future__ import annotations
from dataclasses import replace
from pathlib import Path
from ...llm.config import load_llm_config
from ..model import CancellableOpenAICompatibleModelAdapter
from .types import PlanningRefusal
from typing import Any, Mapping
from workbench.notebook.context import NotebookPlanningContextV1
from workbench.contracts.workflow.registry import workflow_step_vocabulary
from workbench.contracts.model.family import MODEL_FAMILY_CONTRACTS
from workbench.agent.p7_pack_registry import p7_pack_registry
from workbench.notebook.service import NotebookService
from workbench.notebook.evidence import DataEvidencePackV1, INSPECTIONS, InspectionRequest
from workbench.notebook.errors import OptionValidationFailed
from .agent import NotebookPlanningAgent
from .types import NotebookNoEligibleCapability, NotebookPlanningContractError, NotebookPlanningUnavailable
from workbench.notebook.trace import TraceWriter
from workbench.engine.capabilities import build_capabilities
from workbench.notebook.artifacts import capability_artifact_types, notebook_workflow_capability_ids
from workbench.contracts.workflow.options import build_option_vocabulary
from workbench.capability_factory.notebook_catalog import CapabilityBindingCatalogError

def _notebook_planner_manifest_entry(entry, option_vocabulary):
    """Publish only fields admitted by the model family for a new analysis."""
    projected = dict(entry)
    family = MODEL_FAMILY_CONTRACTS.get(str(entry.get("key")))
    params = entry.get("params")
    if family is not None and isinstance(params, list):
        projected_params = [
            dict(param)
            for param in params
            if not (
                isinstance(param, Mapping)
                and not family.allows_covariance
                and param.get("key") == "covariance"
            )
        ]
        if not any(param.get("key") == "y" for param in projected_params):
            projected_params.insert(
                1,
                {
                    "key": "y",
                    "kind": "columns",
                    "label": "Outcome (Y)",
                    "required": True,
                    "role": "y",
                },
            )
        projected["params"] = projected_params
        published_artifacts = capability_artifact_types(str(entry.get("key")))
        if published_artifacts and not isinstance(projected.get("artifact_types"), Mapping):
            projected["artifact_types"] = dict(published_artifacts)
        options = next((p for p in projected_params if p.get("key") == "model_options"), None)
        fields = (option_vocabulary or {}).get("fields")
        if isinstance(fields, Mapping):
            allowed = sorted(fields)
        elif options is not None:
            allowed = sorted(family.model_options_fields)
        else:
            allowed = []
        for param in projected_params:
            if param.get("role") == "x":
                param["required"] = family.requires_nonempty_predictors
        if allowed and options is not None:
            options["required"] = bool(options.get("required") or family.model_options_required_fields)
        forbidden = [] if family.allows_covariance else ["covariance"]
        projected["notebook_model_options_policy"] = {
            "supported": bool(allowed),
            "allowed_fields": allowed,
            "forbidden_fields": forbidden if allowed else [*forbidden, "model_options"],
            "submission_rule": "use_published_fields" if allowed else "omit_model_options",
        }
    return projected


def _notebook_p7_capability_catalog() -> dict[str, dict[str, Any]]:
    """Project every live P7 declaration as a composable Notebook choice."""

    step_operations = workflow_step_vocabulary()["step_operations"]
    return {
        operation_id: {
            "key": operation_id,
            "label": operation_id,
            "capability_kind": "pack",
            "ui_description": step_operations[operation_id]["ui_description"],
            "workflow_step_contract": dict(step_operations[operation_id]),
            "notebook_proposal_adapters": ["operation.multi_step"],
        }
        for operation_id in p7_pack_registry.operation_ids()
    }


NOTEBOOK_PROVIDER_TIMEOUT_S = 300.0


def planning_provider_timeout_s(config: Any) -> float:
    """How long one Notebook planning request waits, for the GUI and the Agent alike.

    The provider's configured wait, raised to the planning floor; an offline or replay runtime keeps its own.
    """
    from workbench.agent.runtime_adapter import active_runtime

    configured = getattr(config, "timeout_s", None)
    if configured is None:
        return NOTEBOOK_PROVIDER_TIMEOUT_S
    if active_runtime() or configured >= NOTEBOOK_PROVIDER_TIMEOUT_S:
        return float(configured)
    return NOTEBOOK_PROVIDER_TIMEOUT_S


def build_planner(
    root: Path,
    service: NotebookService,
    notebook_id: str,
    context: NotebookPlanningContextV1,
    trace: TraceWriter,
    *,
    adapter,
    phase_runner,
    provider_timeout_s: float,
    planning_timeout_s: float | None,
    operation_adapter: str | None = None,
) -> NotebookPlanningAgent:
    if context.projection_source is None:
        raise NotebookPlanningUnavailable(
            "a source-bound Notebook projection is required before planning"
        )
    admitted_native = set(notebook_workflow_capability_ids())
    manifest = {
        str(entry["key"]): entry
        for entry in build_capabilities().get("model_types", [])
        if (
            isinstance(entry, dict)
            and entry.get("key") in admitted_native
        )
    }
    proposal_adapter = operation_adapter or (
        "model.genesis"
        if context.projection_source
        and context.projection_source.get("kind") == "dataset"
        else "model.rerun"
    )
    source_model_type = _source_model_type(root, context)
    has_workflow_source = (
        "operation.multi_step" in NotebookPlanningAgent._typed_operation_contracts(context)
    )
    if (
        operation_adapter is None
        and proposal_adapter == "model.rerun"
        and has_workflow_source
        and (
            source_model_type not in context.available_capabilities
            or not _supports_rerun_model_options(manifest.get(source_model_type, {}))
        )
    ):
        # The raw-source workflow accepts model families and the live P7 steps added below.
        proposal_adapter = "operation.multi_step"
        manifest = {
            capability: declaration for capability, declaration in manifest.items()
            if capability in MODEL_FAMILY_CONTRACTS
        }
    server_projections: tuple[dict[str, Any], ...] = ()
    if service.capability_bindings is not None:
        notebook = service.get_notebook(notebook_id)
        try:
            server_projections = service.capability_bindings.planner_projections(
                scope_candidates=(
                    ("project", notebook.project_id),
                    ("run_family", notebook.run_family_id),
                )
            )
        except CapabilityBindingCatalogError as error:
            raise NotebookPlanningUnavailable(
                "a server-owned capability planner projection is unavailable"
            ) from error
    server_manifest = {
        str(item["key"]): dict(item)
        for item in server_projections
        if isinstance(item, Mapping) and isinstance(item.get("key"), str)
    }
    server_model_types = {
        capability: str(item["model_type"])
        for capability, item in server_manifest.items()
    }
    dynamic_artifact_types = {
        capability: dict(item["artifact_types"])
        for capability, item in server_manifest.items()
        if capability not in manifest
        and isinstance(item.get("artifact_types"), Mapping)
    }
    candidate_capabilities = tuple(
        dict.fromkeys(
            (
                *(capability for capability in context.available_capabilities if capability in manifest),
                *server_manifest,
            )
        )
    )

    def declaration(capability):
        vocabulary = build_option_vocabulary(capability)
        entry = (_notebook_planner_manifest_entry(manifest[capability], vocabulary)
                 if capability in manifest else dict(server_manifest[capability]))
        adapters = server_manifest.get(capability, {}).get("notebook_proposal_adapters", [])
        entry["model_type"] = server_model_types.get(capability, capability)
        entry["notebook_proposal_adapters"] = adapters if "model.custom" in adapters else [proposal_adapter]
        if vocabulary:
            entry["model_options_vocabulary"] = vocabulary
        return entry

    catalog = {
        capability: declaration(capability)
        for capability in candidate_capabilities
        if (capability in manifest or capability in server_manifest)
        and (
            capability_artifact_types(capability)
            or capability in dynamic_artifact_types
        )
        and (
            capability not in server_manifest
            or "model.custom" in server_manifest[capability].get("notebook_proposal_adapters", [])
            or proposal_adapter in server_manifest[capability].get(
                "notebook_proposal_adapters", [proposal_adapter]
            )
        )
        and (
            proposal_adapter in {"model.genesis", "operation.multi_step"}
            or source_model_type is None
            or server_model_types.get(capability, capability) == source_model_type
        )
        and (
            proposal_adapter in {"model.genesis", "operation.multi_step"}
            or capability not in manifest
            or _supports_rerun_model_options(manifest[capability])
        )
    }
    if has_workflow_source:
        catalog.update(_notebook_p7_capability_catalog())
    if not catalog:
        raise NotebookNoEligibleCapability(
            _no_eligible_capability_message(
                proposal_adapter=proposal_adapter,
                source_model_type=source_model_type,
            )
        )

    def execute_inspections(requests, current):
        return service.compile_evidence_pack(
            notebook_id,
            requests=requests,
            trace=trace,
        )

    def validate_proposal(_context, submission) -> None:
        if submission.proposal.operation_id not in {"model.rerun", "model.genesis"}:
            return
        try:
            service.validate_model_request(
                submission.proposal, projection_source=service.get_notebook(notebook_id).projection_source,
                strict_rerun=True)
        except OptionValidationFailed as exc:
            raise NotebookPlanningContractError(str(exc)) from exc

    return NotebookPlanningAgent(
        adapter=adapter,
        phase_runner=phase_runner,
        capability_catalog=catalog,
        capability_artifact_types=dynamic_artifact_types,
        inspection_executor=execute_inspections,
        proposal_validator=validate_proposal,
        available_inspections=tuple(INSPECTIONS),
        model_timeout_s=provider_timeout_s,
        planning_timeout_s=planning_timeout_s,
    )


def _baseline_planning_evidence(
    service: NotebookService,
    notebook_id: str,
    context: NotebookPlanningContextV1,
    trace: TraceWriter,
) -> DataEvidencePackV1:
    """Compile one bounded source profile before asking the provider to plan."""

    if context.projection_source is None:
        return DataEvidencePackV1(source_id="notebook", records=())
    target_ref = (
        "run:active"
        if context.projection_source
        and context.projection_source.get("kind") == "run"
        else "dataset:active"
    )
    requests = tuple(
        InspectionRequest(inspection_id, target_ref, {})
        for inspection_id in ("profile.v1", "quality.v1", "time_index.v1", "sample.v1")
    )
    return service.compile_evidence_pack(
        notebook_id,
        requests=requests,
        trace=trace,
    )


def _supports_rerun_model_options(declaration: Mapping[str, Any]) -> bool:
    """Whether a registered model pack owns the rerun ``model_options`` envelope.

    ``model.rerun`` is intentionally narrower than Genesis: it may only patch
    a model pack's server-owned options. A capability is eligible only when
    its declaration explicitly publishes that envelope; this keeps the Agent
    catalog aligned with the Draft materialization seam.
    """

    params = declaration.get("params") if isinstance(declaration, Mapping) else None
    return any(
        isinstance(item, Mapping) and item.get("key") == "model_options"
        for item in (params or ())
    )


def _no_eligible_capability_message(
    *,
    proposal_adapter: str,
    source_model_type: str | None,
) -> str:
    """Explain an empty planner catalog without weakening fail-closed admission."""

    if proposal_adapter == "model.rerun" and source_model_type:
        return (
            f"the active run model {source_model_type!r} has no editable "
            "model_options contract, so no rerun capability is eligible; "
            "choose Start new analysis from source data to plan a new typed analysis"
        )
    if proposal_adapter == "model.rerun":
        return (
            "the active run has no server-pinned model capability eligible for rerun; "
            "choose Start new analysis from source data to plan a new typed analysis"
        )
    return "the Notebook has no server-registered executable capability"


def _source_model_type(root: Path, context: NotebookPlanningContextV1) -> str | None:
    """Route by source identity only. Reread and validate the form locally for each patch."""
    source = context.projection_source or {}
    if source.get("kind") != "run" or not context.active_head_run_id:
        return None
    from workbench.lineage.run_inputs import read_run_inputs
    from workbench.repository.run_repository import require_run_root

    try:
        inputs = read_run_inputs(require_run_root(str(root), context.active_head_run_id))
    except (OSError, TypeError, ValueError):
        return None
    form = inputs.get("form")
    model_type = form.get("model_type") if isinstance(form, Mapping) else None
    return model_type if isinstance(model_type, str) and model_type else None


baseline_planning_evidence = _baseline_planning_evidence


def notebook_planner(root: Path, service: NotebookService, notebook_id: str,
                    context: NotebookPlanningContextV1, trace: TraceWriter) -> NotebookPlanningAgent:
    from ..runtime_adapter import make_adapter, resolve_config
    config = resolve_config(load_llm_config)
    if not config.is_configured():
        raise NotebookPlanningUnavailable(config.configuration_error_message())
    timeout_s = planning_provider_timeout_s(config)
    notebook_config = config if timeout_s == config.timeout_s else replace(config, timeout_s=timeout_s)
    adapter = make_adapter(notebook_config, default_factory=CancellableOpenAICompatibleModelAdapter)

    async def run_planning_phase(phase):
        from ..core import AgentCore
        from ..events import AgentEventStream
        from ..session import JsonlSessionRepository

        repository = JsonlSessionRepository(root / "workbench")
        session_id = f"notebook_planning_{phase.episode_id}"
        repository.create_session(session_id, chain_id=notebook_id, role="planning")
        core = AgentCore(repository, AgentEventStream(repository.root), adapter, session_id=session_id)
        return await core.run_phase(phase)

    return build_planner(root, service, notebook_id, context, trace, adapter=adapter,
                         phase_runner=run_planning_phase, provider_timeout_s=notebook_config.timeout_s,
                         planning_timeout_s=None)

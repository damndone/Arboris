"""Semantic planning admission with explicit server-owned dependencies."""

from __future__ import annotations

from dataclasses import replace
from typing import Any, Mapping
from ...research_contracts import workflow_compilation
from ...contracts.workflow.contracts import proposed_model_params
from ..operations import OperationRegistry
from ..context_compiler import NotebookPlanningContextV1
from ...notebook.evidence import DataEvidencePackV1
from ...notebook.memory_defaults import MemoryDefaultApplicationError, apply_memory_defaults
from ...notebook.artifacts import (
    build_artifact_contract, by_group_artifact_types, capability_artifact_types, expected_results, workflow_products,
)
from ...contracts.workflow.proposal import notebook_genesis
from ...contracts.workflow.graph import validate_workflow_steps
from ...contracts.common.errors import (
    OperationValidationError as WorkflowOperationValidationError,
)
from ...contracts.workflow.recipes import RecipeValidationError, recipe_contract_for_model_type

from .types import (
    NotebookPlanningUnavailable,
    NotebookPlanningContractError,
    AgentOptionSubmission,
    ProposalValidator,
)
from .normalize import (
    _execution_pins,
    _canonicalize_server_owned_pins,
    _canonicalize_provider_capability_id,
    _canonicalize_workflow_family_context,
    _strip_unsupported_model_options,
)


def _normalize(context, submission, catalog, pins):
    _assert_user_visible_domain_language(submission)
    submission = _canonicalize_server_owned_pins(context, submission, pins)
    submission = _canonicalize_provider_capability_id(submission, catalog)
    declaration = catalog.get(submission.capability_id)
    workflow = submission.proposal.operation_id == "operation.multi_step"
    if declaration is not None and declaration.get("notebook_proposal_adapters") == ["operation.multi_step"] and not workflow:
        raise NotebookPlanningContractError(
            f"capability_id {submission.capability_id!r} requires proposal.operation_id "
            "operation.multi_step. Use its published target_exact and preconditions_exact "
            "and place operations in changes.steps. For native model estimation, place "
            "model.genesis inside changes.steps, with model_family and family-specific "
            "fields in the step spec and outcome and predictors in spec.branches."
        )
    submission = _strip_unsupported_model_options(_canonicalize_workflow_family_context(submission), catalog)
    proposal = submission.proposal
    if proposal.operation_id == "model.genesis" and isinstance(proposal.changes.get("model_params"), Mapping):
        try:
            params = proposed_model_params(proposal.changes)
        except ValueError as error:
            raise NotebookPlanningContractError(str(error)) from error
        family = params.get("model_type")
        recipe = recipe_contract_for_model_type(family)
        if recipe is not None:
            if "model_options" in proposal.changes:
                changes = dict(proposal.changes, model_params=params)
                changes.pop("model_options")
                proposal = replace(proposal, changes=changes)
            if not isinstance(params.get("model_options"), Mapping):
                fields = ", ".join(f"model_options.{name}" for name in recipe.source_option_fields)
                raise NotebookPlanningContractError(
                    f"RECIPE_MODEL_OPTIONS_REQUIRED: {family} requires model_options containing {fields}; a memory "
                    "default can fill only its registered field after those source columns are declared"
                )
    try:
        proposal = apply_memory_defaults(proposal, context.domain_memory_projection)
    except MemoryDefaultApplicationError as exc:
        raise NotebookPlanningContractError(f"memory-derived proposal default is invalid: {exc}") from exc
    if submission.capability_id not in catalog:
        if workflow:
            raise NotebookPlanningContractError(
                "operation.multi_step capability_id must name a server-published model capability, not operation.multi_step")
        raise NotebookPlanningUnavailable(f"capability is not registered: {submission.capability_id}")
    return replace(submission, proposal=proposal)


def _validate_proposal(context, submission, registry, validator):
    proposal = submission.proposal
    try:
        definition = registry.require(proposal.operation_id, proposal.operation_version)
        definition.validate(target=proposal.target, preconditions=proposal.preconditions, changes=proposal.changes)
    except Exception as exc:
        raise NotebookPlanningContractError(f"typed proposal failed registry validation: {exc}") from exc
    if validator is not None:
        try:
            validator(context, submission)
        except NotebookPlanningContractError:
            raise
        except Exception as exc:
            code = getattr(exc, "code", "MODEL_OPTIONS_PATCH_INVALID")
            raise NotebookPlanningContractError(f"model_options target contract rejected [{code}]: {exc}") from exc


def _require_fields(changes, operation, allowed):
    if extra := changes.keys() - allowed:
        kind = "server-owned or unknown" if operation == "model.custom" else "unknown"
        raise NotebookPlanningContractError(
            f"{operation} changes contain {kind} field(s): " + ", ".join(sorted(extra)))


def _check_direct(proposal, declaration, columns):
    op, changes = proposal.operation_id, proposal.changes
    if op == "model.rerun":
        _require_fields(changes, op, {"model_options"})
    if op == "model.custom":
        _require_fields(changes, op, {"operation", "input_handle", "parameters", "consumer_slots"})
        for key in ("operation", "input_handle"):
            if key == "input_handle" and key not in changes:
                continue
            if not isinstance(changes.get(key), str) or not changes[key]:
                name = "changes.operation" if key == "operation" else key
                raise NotebookPlanningContractError(f"model.custom {name} must be a non-empty string")
        if "parameters" in changes and not isinstance(changes["parameters"], Mapping):
            raise NotebookPlanningContractError("model.custom parameters must be an object")
        if "consumer_slots" in changes:
            slots = changes["consumer_slots"]
            if (not isinstance(slots, list) or not slots or any(not isinstance(item, str) or not item for item in slots)
                    or len(set(slots)) != len(slots)):
                raise NotebookPlanningContractError("model.custom consumer_slots must be unique non-empty strings")
    if op != "model.genesis":
        return None
    _require_fields(changes, op, {"table_params", "model_params", "model_options"})
    if not isinstance(changes.get("model_params"), Mapping):
        raise NotebookPlanningContractError("model.genesis model_params must be an object containing model_type, y, and x")
    family = changes["model_params"].get("model_type")
    if not isinstance(family, str) or not family:
        raise NotebookPlanningContractError("model.genesis model_params must include model_type")
    if declaration.get("model_type") is not None and declaration["model_type"] != family:
        raise NotebookPlanningContractError("model.genesis model_type does not match the server-declared capability model identity")
    if not columns:
        raise NotebookPlanningContractError("model.genesis requires completed column evidence before proposing inputs")
    recipe = recipe_contract_for_model_type(family)
    try:
        params = proposed_model_params(changes)
        if recipe is not None:
            recipe.validate_planning_params(params, columns=columns)
        else:
            notebook_genesis(params, columns)
    except (WorkflowOperationValidationError, RecipeValidationError, ValueError) as exc:
        raise NotebookPlanningContractError(str(exc)) from exc
    return recipe


def _require_source(context, proposal, pins, recipe):
    op, target = proposal.operation_id, proposal.target
    source = context.projection_source or {}
    dataset = isinstance(source, Mapping) and source.get("kind") == "dataset"
    if context.active_head_run_id and not (dataset and recipe is not None):
        if op not in {"model.rerun", "model.custom"} or target.get("run_id") != context.active_head_run_id:
            raise NotebookPlanningContractError("run-source proposal is not a rerun-child of the active head")
        item = next((p for p in pins["rerun_preconditions_by_target"] if p["target"] == target), None)
        if item is None:
            raise NotebookPlanningContractError("run-source proposal target is not a server-pinned model node")
        if proposal.preconditions != item["preconditions"]:
            raise NotebookPlanningContractError("run-source proposal does not copy the server execution pins")
    elif dataset:
        if op not in {"model.genesis", "model.custom"}:
            raise NotebookPlanningContractError(
                "dataset-source proposal requires a genesis, custom, or source-pinned workflow path")
        if target.get("dataset_source_id") != source.get("upload_sha256"):
            raise NotebookPlanningContractError("dataset-source proposal is not pinned to the source upload")
        if proposal.preconditions != pins["genesis_preconditions"]:
            raise NotebookPlanningContractError("dataset-source proposal does not copy the server execution pins")


def _published_artifact_types(key, overrides):
    declared = overrides.get(key)
    return declared if declared is not None else capability_artifact_types(key)


def _workflow_results(context, submission, pins, columns, catalog, overrides):
    proposal = submission.proposal
    source = pins.get("workflow_source")
    if source is None:
        raise NotebookPlanningContractError("operation.multi_step requires one server-pinned raw source")
    if proposal.target != source["target"]:
        raise NotebookPlanningContractError("operation.multi_step target does not copy the server workflow source pin")
    if proposal.preconditions != source["preconditions"]:
        raise NotebookPlanningContractError("operation.multi_step preconditions do not copy the server workflow source pin")
    if not columns:
        raise NotebookPlanningContractError("operation.multi_step requires completed column evidence")
    try:
        steps = validate_workflow_steps(proposal.changes.get("steps"), available_columns=columns)
    except Exception as exc:
        raise NotebookPlanningContractError(f"operation.multi_step source columns are invalid: {exc}") from exc

    def publish(family):
        declaration = catalog.get(family)
        if not isinstance(declaration, Mapping):
            raise NotebookPlanningContractError(
                "model.genesis model_family is not a server-published capability: " + family)
        if declaration.get("model_type") is not None and declaration["model_type"] != family:
            raise NotebookPlanningContractError("model.genesis model_family does not match its server capability identity")
        return _published_artifact_types(family, overrides)

    try:
        products = workflow_products(steps, context.notebook_id, submission.option_id, proposal.canonical_hash(), publish)
    except WorkflowOperationValidationError as exc:
        raise NotebookPlanningContractError(str(exc)) from exc
    if not products.capabilities:
        raise NotebookPlanningContractError("operation.multi_step has no contractible model or P7 result")
    if submission.capability_id not in products.capabilities:
        raise NotebookPlanningContractError("operation.multi_step capability_id must name one declared model_family or P7 operation")
    return products.types, products.counts


def _require_evidence(submission, records, types, counts):
    if not submission.evidence_refs:
        raise NotebookPlanningContractError("every option needs at least one evidence ref")
    expected = expected_results(types, counts) if types else submission.expected_artifacts
    try:
        build_artifact_contract(expected, additional_artifact_types=types)
    except Exception as exc:
        raise NotebookPlanningContractError(
            f"expected artifact failed published artifact vocabulary validation: {exc}") from exc
    for reference in submission.evidence_refs:
        record = records.get(reference.evidence_id)
        if record is None or not record.matches_reference(reference) or record.status != "completed":
            raise NotebookPlanningContractError("option evidence ref is missing, changed, or incomplete")
    return replace(submission, expected_artifacts=expected)


@workflow_compilation()
def _validate_submissions(
    context: NotebookPlanningContextV1,
    evidence: DataEvidencePackV1,
    submissions: tuple[AgentOptionSubmission, ...],
    catalog: Mapping[str, Any],
    *,
    operation_registry: OperationRegistry,
    proposal_validator: ProposalValidator | None,
    artifact_types_by_capability: Mapping[str, Mapping[str, str]],
    max_options: int = 3,
) -> tuple[AgentOptionSubmission, ...]:
    if len(submissions) > max_options or not submissions:
        raise NotebookPlanningContractError(
            f"option batch must contain 1 to {max_options} options"
        )
    if max_options == 1 and submissions[0].rank != 1:
        raise NotebookPlanningContractError("Action mode option must have rank 1")
    evidence_by_id = {record.evidence_id: record for record in evidence.records}
    option_ids = [submission.option_id or f"candidate_{i}" for i, submission in enumerate(submissions, 1)]
    if any(submission.option_id is None for submission in submissions):
        raise NotebookPlanningContractError("every provider option needs a stable option_id")
    if len(set(option_ids)) != len(option_ids):
        raise NotebookPlanningContractError("option ids must be unique")
    ranks = [submission.rank for submission in submissions]
    if len(set(ranks)) != len(ranks):
        raise NotebookPlanningContractError("option ranks must be unique")
    pins = _execution_pins(context)
    columns = evidence.completed_columns()
    normalized = []
    for candidate in submissions:
        submission = _normalize(context, candidate, catalog, pins)
        _validate_proposal(context, submission, operation_registry, proposal_validator)
        proposal, key = submission.proposal, submission.capability_id
        if proposal.operation_id == "operation.multi_step":
            types, counts = _workflow_results(context, submission, pins, columns, catalog, artifact_types_by_capability)
        else:
            recipe = _check_direct(proposal, catalog[key] or {}, columns)
            _require_source(context, proposal, pins, recipe)
            types = by_group_artifact_types(proposal.operation_id, dict(proposal.changes))
            if types is None:
                types = _published_artifact_types(key, artifact_types_by_capability)
            counts = {}
        normalized.append(_require_evidence(submission, evidence_by_id, types, counts))
    if len({item.proposal.canonical_hash() for item in normalized}) != len(normalized):
        raise NotebookPlanningContractError("option batch contains duplicate executable proposals")
    return tuple(normalized)


def _assert_user_visible_domain_language(
    submission: AgentOptionSubmission,
) -> None:
    """Reject executable protocol vocabulary from human-facing option prose."""

    from ..p7_pack_registry import P7PackRegistryError, p7_pack_registry

    protocol_markers = {
        "capability_id",
        "operation_id",
        "proposal_id",
        "server default",
        "the pack",
        "by the pack",
        "typed adapter",
        "typed workflow",
        "typed proposal",
        "server-owned pin",
        submission.proposal.operation_id.casefold(),
    }
    if any(separator in submission.capability_id for separator in (".", "_", ":", "/")):
        protocol_markers.add(submission.capability_id.casefold())
    raw_steps = submission.proposal.changes.get("steps")
    if isinstance(raw_steps, list):
        for step in raw_steps:
            if not isinstance(step, Mapping):
                continue
            operation_id = step.get("operation_id")
            if not isinstance(operation_id, str):
                continue
            protocol_markers.add(operation_id.casefold())
            try:
                request_schema = p7_pack_registry.get(operation_id).request_schema
            except P7PackRegistryError:
                continue
            protocol_markers.update(
                name.casefold()
                for name in (
                    *request_schema.binding_shapes,
                    *request_schema.option_shapes,
                )
                if "_" in name
            )
    visible_text = (
        submission.rationale,
        *submission.assumptions,
        *submission.comparative_claims,
    )
    if any(
        marker and marker in text.casefold()
        for text in visible_text
        for marker in protocol_markers
    ):
        raise NotebookPlanningContractError(
            "user-visible option text contains internal protocol vocabulary"
        )

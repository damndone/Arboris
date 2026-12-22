"""Bind declared capabilities to a checked draft and the selected evidence."""
from __future__ import annotations

from typing import Mapping, NamedTuple, Sequence, Any
import json
from dataclasses import dataclass, replace

from ..contracts.agent.notebook_option import RecommendationDecision, RecommendationDecisionV11, ArtifactContract
from ..capability_factory.notebook_catalog import CapabilityBindingCatalogError, NOTEBOOK_OPTION_PLANNER_CONSUMER
from ..capability_factory.notebook_binding import CapabilityResolutionBinding
from .context import NotebookPlanningContextV1
from ..services.notebook_source_materialization import read_notebook_upload_frame
from ..contracts.common.errors import OperationValidationError
from .execution_results import _TYPED_WORKFLOW_ERROR_CODE
from .errors import OptionBatchInvalid, OptionMaterializationFailed, OptionRevisionStale, OptionValidationFailed
from .memory_defaults import MemoryDefaultApplicationError, validate_memory_default_sources
from .proposal import OptionDraft, TypedProposal
from .store import Notebook, OptionView, dataset_workflow_source_pin
from ..contracts.workflow.graph import validate_workflow_steps
from ..research_contracts import workflow_compilation
from .lifecycle import MAX_OPTIONS_PER_BATCH, notebook_scopes, _REGISTRY_RISK_TO_OPTION_RISK
from ..capability_factory.contracts import CONSUMER_SLOTS
from ..services import operation_requests
from .artifacts import (
    build_artifact_contract,
    by_group_artifact_types,
    capability_artifact_types,
    workflow_products,
)


class VerifiedSources(NamedTuple):
    notebook: Notebook
    decision: RecommendationDecision | RecommendationDecisionV11 | None
    binding: CapabilityResolutionBinding | None


@dataclass(frozen=True)
class PreparedOption:
    draft: OptionDraft
    proposal: TypedProposal
    contract: ArtifactContract
    risk_level: str
    binding_ref: str | None
    proposal_hash: str


class ServicePreparation:
    @workflow_compilation()
    def _prepare(
        self,
        notebook: Notebook,
        context: NotebookPlanningContextV1,
        draft: OptionDraft,
        *,
        current=None,
        stored=None,
    ) -> PreparedOption:
        """Bind and validate one draft without publishing it."""
        key, binding, projection = self._option_declaration(notebook, draft, current)
        if draft.capability_id != key:
            draft = replace(draft, capability_id=key)
        proposal = self._bound_proposal(draft, binding, projection, stored)
        self._validate_defaults(draft, proposal, context, binding)
        try:
            definition = self.registry.require(proposal.operation_id, proposal.operation_version)
        except Exception as error:
            raise OptionValidationFailed(
                f"unknown operation {proposal.operation_id}@{proposal.operation_version}: {error}",
                option_id=draft.option_id, operation_id=proposal.operation_id,
            ) from error
        try:
            operation_requests.validate(proposal.to_operation_request(), definition)
            proposal_hash = proposal.canonical_hash()
            products = None
            if proposal.operation_id == "operation.multi_step":
                steps = validate_workflow_steps(proposal.changes["steps"])
                products = workflow_products(steps, notebook.notebook_id, draft.option_id or "", proposal_hash)
                if products.manifest:
                    self._assert_p7_source_preflight(notebook, proposal, steps)
        except OperationValidationError as error:
            raise OptionValidationFailed.for_draft(
                draft, f"option proposal failed {proposal.operation_id} validation: {error}",
                "OPERATION_VALIDATION", error) from error
        self._validate_model_declaration(notebook, draft, proposal, projection)
        contract = self._artifact_contract(draft, proposal, products, projection)
        risk_level = _REGISTRY_RISK_TO_OPTION_RISK.get(definition.risk_level)
        if risk_level is None:
            raise OptionValidationFailed(
                f"operation {proposal.operation_id} declares unmapped registry risk level {definition.risk_level!r}",
                operation_id=proposal.operation_id,
            )
        return PreparedOption(draft, proposal, contract, risk_level,
                              binding.content_digest if binding is not None else None, proposal_hash)

    def _bound_proposal(self, draft, binding, projection, stored) -> TypedProposal:
        proposal = draft.proposal
        if proposal.operation_id != "model.custom":
            return proposal
        if binding is None:
            raise OptionValidationFailed.for_draft(
                draft, "model.custom requires a current server-owned capability binding",
                "CAPABILITY_BINDING_REQUIRED", "custom capability execution is never resolved from Agent-supplied refs")
        try:
            if projection is None or proposal.operation_id not in projection.get("notebook_proposal_adapters", ()):
                raise ValueError("CAPABILITY_CUSTOM_ADAPTER_NOT_DECLARED")
            if stored is not None:
                fields = dict(stored.proposal.changes)
                if (fields.pop("binding_ref", None) != binding.content_digest
                        or fields.pop("capability_ref", None) != binding.implementation_ref):
                    raise ValueError("The stored custom binding no longer matches the current authority")
                proposal = replace(proposal, changes=fields)
            bound = self._canonicalize_custom_proposal(proposal, binding)
            if stored is not None and bound != stored.proposal:
                raise ValueError("The stored custom operation changed during revalidation")
            return bound
        except Exception as error:
            raise OptionValidationFailed.for_draft(
                draft, "model.custom proposal could not be server-bound",
                "CUSTOM_PROPOSAL_BINDING_INVALID", error) from error

    @staticmethod
    def _validate_defaults(draft, proposal, context, binding):
        if proposal.memory_default_sources and binding is not None:
            raise OptionValidationFailed.for_draft(
                draft, "a memory-default revision cannot combine with a capability binding without an explicit combined contract",
                "MEMORY_DEFAULT_CAPABILITY_BINDING_UNSUPPORTED",
                "memory defaults are only admitted for server-registered native targets")
        try:
            validate_memory_default_sources(proposal, context.domain_memory_projection)
        except MemoryDefaultApplicationError as error:
            raise OptionValidationFailed.for_draft(
                draft, "memory-derived proposal default is no longer current",
                "MEMORY_DEFAULT_SOURCE_INVALID", error) from error

    def _validate_model_declaration(self, notebook, draft, proposal, projection):
        try:
            model_type = self.validate_model_request(
                proposal, projection_source=notebook.projection_source, require_identity=projection is not None)
        except OptionValidationFailed:
            raise
        except Exception as error:
            code = getattr(error, "code", "MODEL_OPTIONS_PATCH_INVALID")
            raise OptionValidationFailed.for_draft(
                draft, f"option model_options failed the target model contract: [{code}] {error}", code, error) from error
        if projection is None or proposal.operation_id == "model.custom":
            return
        try:
            if proposal.operation_id not in projection["notebook_proposal_adapters"]:
                raise ValueError("CAPABILITY_PROPOSAL_ADAPTER_NOT_DECLARED")
            if model_type != projection["model_type"]:
                raise ValueError("CAPABILITY_MODEL_IDENTITY_MISMATCH")
        except Exception as error:
            raise OptionValidationFailed.for_draft(
                draft, "option capability model identity does not match the server declaration",
                "CAPABILITY_MODEL_IDENTITY_MISMATCH", error) from error

    @staticmethod
    def _artifact_contract(draft, proposal, products, projection) -> ArtifactContract:
        types = dict(products.types) if products else {}
        if not types or (products and types.keys() == {products.manifest}):
            types.update(capability_artifact_types(draft.capability_id or ""))
            if projection is not None:
                types.update(projection["artifact_types"])
        groups = by_group_artifact_types(proposal.operation_id, dict(proposal.changes))
        if groups is not None:
            types = dict(groups)
        if products and (result := products.manifest):
            if not any(item.required and item.artifact_id == result for item in draft.expected_artifacts):
                raise OptionValidationFailed.for_draft(
                    draft, "a P7 workflow must require its server-owned result manifest",
                    "WORKFLOW_RESULT_ARTIFACT_REQUIRED", result)
        return build_artifact_contract(draft.expected_artifacts, additional_artifact_types=types)

    @staticmethod
    def _canonicalize_custom_proposal(
        proposal: TypedProposal,
        binding: CapabilityResolutionBinding,
    ) -> TypedProposal:
        """Replace Agent capability names with the exact server-owned binding."""

        changes = dict(proposal.changes)
        forbidden = {"capability_ref", "binding_ref"} & set(changes)
        if forbidden:
            raise ValueError(
                "model.custom server-owned capability fields are not Agent-writable: "
                + ", ".join(sorted(forbidden))
            )
        operation = changes.get("operation")
        if not isinstance(operation, str) or not operation:
            raise ValueError("model.custom operation must be a non-empty string")
        if operation not in binding.allowed_operations:
            raise ValueError("model.custom operation is not admitted by the current binding")
        input_handle = changes.get("input_handle")
        if input_handle is not None and (
            not isinstance(input_handle, str)
            or not input_handle
            or len(input_handle) > 256
            or any(ord(char) < 0x20 for char in input_handle)
        ):
            raise ValueError("model.custom input_handle is invalid")
        parameters = changes.get("parameters", {})
        if not isinstance(parameters, Mapping):
            raise ValueError("model.custom parameters must be an object")
        encoded = json.dumps(
            parameters,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
        if len(encoded) > 256 * 1024:
            raise ValueError("model.custom parameters exceed the bounded input limit")
        requested_consumers = changes.get(
            "consumer_slots", [NOTEBOOK_OPTION_PLANNER_CONSUMER]
        )
        if (
            not isinstance(requested_consumers, list)
            or not requested_consumers
            or len(requested_consumers) > len(CONSUMER_SLOTS)
            or any(not isinstance(item, str) or not item for item in requested_consumers)
            or len(set(requested_consumers)) != len(requested_consumers)
            or not set(requested_consumers) <= set(CONSUMER_SLOTS)
            or not set(requested_consumers) <= set(binding.allowed_consumers)
        ):
            raise ValueError("model.custom consumer_slots are not admitted by the current binding")
        canonical_changes = {
            "capability_ref": binding.implementation_ref,
            "binding_ref": binding.content_digest,
            "operation": operation,
            "input_handle": input_handle or "table_1",
            "parameters": dict(parameters),
            "consumer_slots": list(requested_consumers),
        }
        if "expected_artifacts" in changes:
            expected_artifacts = changes["expected_artifacts"]
            if not isinstance(expected_artifacts, list) or any(
                not isinstance(item, str) or not item for item in expected_artifacts
            ):
                raise ValueError("model.custom expected_artifacts must be strings")
            canonical_changes["expected_artifacts"] = list(expected_artifacts)
        return replace(proposal, changes=canonical_changes)

    def validate_model_request(
        self,
        proposal: TypedProposal,
        *,
        projection_source: Any,
        require_identity: bool = False,
        strict_rerun: bool = False,
    ) -> str | None:
        """Validate model-specific options before persisting an Option revision."""

        changes = proposal.changes
        if proposal.operation_id == "model.rerun":
            patch = changes.get("model_options") or {}
            if not (patch or require_identity or strict_rerun):
                return
            from ..lineage.run_inputs import read_run_inputs
            from ..repository.run_repository import require_run_root
            from ..services.run_service import merge_form_overrides

            try:
                run_root = require_run_root(
                    str(self.project_root), str(proposal.target["run_id"])
                )
            except Exception as error:
                if not strict_rerun and getattr(error, "code", None) == "RUN_NOT_FOUND":
                    return
                raise
            inputs = read_run_inputs(run_root)
            form = inputs.get("form") or {}
            if not isinstance(form, Mapping) or not isinstance(patch, Mapping):
                raise ValueError("model_options target and patch must be objects")
            if strict_rerun or (patch and form.get("model_type")):
                merge_form_overrides(form, {"model_options": dict(patch)})
            return form.get("model_type") or None
        if proposal.operation_id != "model.genesis":
            return None

        from ..contracts.workflow.recipes import recipe_contract_for_model_type
        from ..services.draft_materialization import validate_genesis_options
        from .materialization import NotebookOptionMaterializer

        params = validate_genesis_options(changes, getattr(projection_source, "upload_sha256", None))
        model = params.get("model_type")
        recipe = recipe_contract_for_model_type(model)
        if recipe and getattr(projection_source, "kind", None) == "dataset":
            try:
                NotebookOptionMaterializer(self).check_recipe(projection_source, recipe, params)
            except OptionMaterializationFailed as exc:
                raise OptionValidationFailed(
                    f"option dataset Recipe input preflight failed: {exc}", operation_id=proposal.operation_id,
                    validation_issues=[{"code": "RECIPE_INPUT_PREFLIGHT_FAILED", "detail": str(exc)}],
                ) from exc
        return model

    def _assert_batch_shape(self, drafts: Sequence[OptionDraft]) -> None:
        if not drafts:
            raise OptionBatchInvalid(
                "OPTION_BATCH_EMPTY", "a generation batch must contain at least one option"
            )
        if len(drafts) > MAX_OPTIONS_PER_BATCH:
            raise OptionBatchInvalid(
                "OPTION_BATCH_LIMIT_EXCEEDED",
                f"a planning pass may produce at most {MAX_OPTIONS_PER_BATCH} options "
                f"(DEC-OPT-002), got {len(drafts)}",
                option_count=len(drafts),
                limit=MAX_OPTIONS_PER_BATCH,
            )
        ranks = [draft.rank for draft in drafts]
        out_of_range = sorted({rank for rank in ranks if rank < 1 or rank > MAX_OPTIONS_PER_BATCH})
        if out_of_range:
            raise OptionBatchInvalid(
                "OPTION_BATCH_RANK_OUT_OF_RANGE",
                f"rank must be 1..{MAX_OPTIONS_PER_BATCH}, got {out_of_range}",
                ranks=ranks,
            )
        if len(set(ranks)) != len(ranks):
            raise OptionBatchInvalid(
                "OPTION_BATCH_DUPLICATE_RANK",
                f"ranks within a batch must be distinct, got {ranks}",
                ranks=ranks,
            )

    def _prepare_options(self, notebook, context, drafts):
        prepared = [self._prepare(notebook, context, draft) for draft in drafts]
        hashes = [item.proposal_hash for item in prepared]
        if len(set(hashes)) != len(hashes):
            duplicated = sorted({h for h in hashes if hashes.count(h) > 1})
            raise OptionBatchInvalid(
                "OPTION_BATCH_DUPLICATE_PROPOSAL",
                "two options in the same batch have the same canonical proposal hash; "
                "a parameter-identical pair is one option, not two (spec §6)",
                canonical_proposal_hashes=duplicated,
            )
        return prepared


    def _option_declaration(self, notebook, draft, current):
        reference = getattr(current, "capability_resolution_binding_ref", None)
        try:
            if self.capability_bindings is None:
                if reference is not None:
                    raise CapabilityBindingCatalogError("a current catalog is required")
                return draft.capability_id, None, None
            key, binding, projection = self.capability_bindings.resolve_for_planning(
                draft.capability_id, reference=reference, scope_candidates=notebook_scopes(notebook))
        except CapabilityBindingCatalogError as error:
            raise OptionBatchInvalid(
                "OPTION_CAPABILITY_BINDING_UNAVAILABLE",
                "the server-owned capability binding is not currently usable",
                capability_id=draft.capability_id,
            ) from error
        if current is not None and (
            draft.capability_id not in (None, key)
            or (binding is not None) != (reference is not None)
        ):
            raise OptionBatchInvalid(
                "OPTION_CAPABILITY_BINDING_REVALIDATION_MISMATCH",
                "a bound capability option must retain the same current binding",
                option_id=current.option_id, option_revision=current.option_revision,
            )
        return key, binding, projection

    def _verify_option_sources(self, notebook_id, stored) -> VerifiedSources:
        revision = stored.revision
        decision_id = getattr(revision, "recommendation_decision_id", None)
        bound = getattr(revision, "capability_resolution_binding_ref", None) is not None
        batch_id = revision.batch_id if decision_id or bound else None
        notebook, decision = self.store.option_authority(notebook_id, batch_id, stored)
        if (revision.notebook_id != notebook_id or notebook.notebook_id != notebook_id
                or revision.run_family_id != notebook.run_family_id):
            raise OptionRevisionStale.for_revision(
                revision, "The option belongs to another notebook.", reason="option_notebook_mismatch")
        if (bound and not isinstance(decision, RecommendationDecisionV11)
                or decision is not None and (
                    decision.batch_id != batch_id or decision.recommendation_decision_id != decision_id
                    or revision.option_id not in decision.candidate_option_ids
                    or revision.recommendation_status != decision.outcome)):
            raise OptionBatchInvalid(
                "OPTION_RECOMMENDATION_DECISION_UNAVAILABLE",
                "the persisted recommendation does not match the current option",
                recommendation_decision_id=decision_id, batch_id=batch_id,
            )
        return VerifiedSources(notebook, decision,
                               self._assert_current_capability_binding(revision, notebook=notebook))

    def _assert_current_memory_default_sources(
        self,
        view: OptionView,
        context: NotebookPlanningContextV1,
    ) -> None:
        """Require a v1.3 default's immutable source to still be current.

        Memory is intentionally excluded from the generic freshness fingerprint:
        a visible hint must not make unrelated option context stale. A source
        that actually changed a Draft is different, so it receives this narrow
        materialization-time fail-closed check.
        """

        proposal = view.current_stored_revision.proposal
        if not proposal.memory_default_sources:
            return
        try:
            validate_memory_default_sources(
                proposal,
                context.domain_memory_projection,
            )
        except MemoryDefaultApplicationError as error:
            raise OptionRevisionStale(
                "a server-applied memory default is no longer current; replan before materializing",
                option_id=view.option_id,
                option_revision=view.current_revision.option_revision,
                reason="memory_default_source_not_current",
            ) from error


    def _assert_current_capability_binding(self, revision, *, notebook=None) -> CapabilityResolutionBinding | None:
        """Re-check v1.2 authority before materialization or execution callbacks."""

        reference = getattr(revision, "capability_resolution_binding_ref", None)
        if reference is None:
            return
        if self.capability_bindings is None:
            raise OptionRevisionStale(
                "the persisted capability binding cannot be revalidated by this service",
                option_id=revision.option_id,
                option_revision=revision.option_revision,
                reason="capability_binding_authority_unavailable",
            )
        try:
            book = notebook or self.get_notebook(revision.notebook_id)
            if book.notebook_id != revision.notebook_id:
                raise CapabilityBindingCatalogError("The binding belongs to another notebook.")
            return self.capability_bindings.require_reference(reference, scope_candidates=notebook_scopes(book))[1]
        except CapabilityBindingCatalogError as error:
            raise OptionRevisionStale(
                "the persisted capability binding is no longer currently usable",
                option_id=revision.option_id,
                option_revision=revision.option_revision,
                reason="capability_binding_not_current",
            ) from error


    def _assert_p7_source_preflight(self, notebook, proposal, steps):
        """Use the normalized source edges. Derived frames are checked when their producer finishes."""
        from ..statistical_exploration import resolve_statistical_source, StatisticalExplorationValidationError
        from ..services.workflow_requests import preflight_unchecked_inputs

        projection = notebook.projection_source
        upload = (projection and projection.kind == "dataset" and projection.workflow_source
                  and projection.workflow_source.source_kind == "dataset_upload")
        if upload:
            pin = dataset_workflow_source_pin(projection)
            if not pin or proposal.target != pin["target"] or proposal.preconditions != pin["preconditions"]:
                raise OperationValidationError("WORKFLOW_SOURCE_PIN_MISMATCH")

        def source():
            if upload:
                return read_notebook_upload_frame(self.project_root, projection)
            target = proposal.target
            return resolve_statistical_source(
                self.project_root, source_run_id=str(target["run_id"]),
                source_node_id=str(target["node_ref"]), source_artifact_id=str(target["artifact_id"]),
            )[1]

        try:
            preflight_unchecked_inputs(steps, (), source)
        except (StatisticalExplorationValidationError, OSError, ValueError, OperationValidationError) as error:
            match = _TYPED_WORKFLOW_ERROR_CODE.search(str(error))
            code = match.group(1) if match else "P7_SOURCE_PREFLIGHT_FAILED"
            raise OperationValidationError(f"{code}: {error}") from error

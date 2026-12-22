"""Turn a selected, evidence-backed Notebook Option into a Pipeline Draft."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping, TYPE_CHECKING
from uuid import uuid4

import pandas as pd

from ..tabular_io import STATISTICAL_FORMATS, read_table
from ..contracts.agent.notebook_option import (
    NotebookOptionRevisionV11,
    OptionMaterialization,
    OptionMaterializationV11,
)
from ..engine.capabilities import build_capabilities
from ..lineage.pipeline_drafts import PipelineDraftStore, StoredDraft, schema_hash
from ..lineage.upload_store import verify_upload
from ..contracts.workflow.contracts import proposed_model_params
from ..model_options import ModelOptionsError
from ..services.draft_materialization import (
    create_genesis_draft,
    create_rerun_draft_from_node,
    bind_proposed_model_options,
)
from .context import NotebookPlanningContextV1
from .trace import TraceWriter
from ..contracts.workflow.contracts import GENESIS_RUN_LEVEL_FIELDS
from ..contracts.workflow.proposal import notebook_genesis
from ..contracts.workflow.validation import genesis_run_params
from ..contracts.common.errors import OperationValidationError
from ..contracts.workflow.recipes import (
    RecipeValidationError,
    recipe_contract_for_model_type,
)
from .errors import (
    OptionLifecycleTransitionInvalid,
    OptionMaterializationFailed,
    OptionRevisionStale,
)
from .lifecycle import notebook_scopes
from .lifecycle import assert_executable
from .evidence import MAX_SOURCE_ROWS
from .proposal import OptionRevisionPins

if TYPE_CHECKING:
    from .service import NotebookService


@dataclass(frozen=True)
class MaterializationResult:
    materialization: OptionMaterialization
    draft: StoredDraft

    def to_dict(self) -> dict[str, Any]:
        return {
            "materialization": self.materialization.to_dict(),
            "draft": self.draft.draft,
            "draft_hash": self.draft.draft_hash,
        }


def _fail(message: str, **details: Any) -> OptionMaterializationFailed:
    return OptionMaterializationFailed(message, **details)


class NotebookOptionMaterializer:
    """Own the fail-closed boundary between Option and Draft."""

    def __init__(self, service: "NotebookService") -> None:
        self.service = service

    def check_recipe(self, source, recipe, params, columns=None):
        """Use the complete pinned source during proposal review and again before creating a draft."""
        if columns is None:
            profile = self.service._dataset_header_profile(source)
            columns = tuple(item["name"] for item in profile.get("columns", []) if item.get("name"))
        try:
            recipe.validate_genesis_params(params, columns=columns)
            recipe.validate_input_preflight(params, source=self._read_recipe_preflight_source(source, recipe, params))
        except (RecipeValidationError, ModelOptionsError) as exc:
            raise _fail(f"RECIPE_INPUT_PREFLIGHT_FAILED: {exc}", **getattr(exc, "details", {})) from exc

    def materialize(
        self,
        notebook_id: str,
        option_id: str,
        *,
        context: NotebookPlanningContextV1,
        trace: TraceWriter | None = None,
        materialization_id: str | None = None,
        draft_id: str | None = None,
        pins: OptionRevisionPins | None = None,
    ) -> MaterializationResult:
        view = self.service.store.read_option(notebook_id, option_id)
        current = view.current_revision
        if pins is not None:
            pins.require_current(
                current, message="materialization request does not match the current option revision"
            )
        notebook, decision, _ = self.service._verify_option_sources(notebook_id, view.current_stored_revision)
        self.service._assert_current_memory_default_sources(view, context)
        binding_ref = getattr(current, "capability_resolution_binding_ref", None)
        if not isinstance(current, NotebookOptionRevisionV11):
            self.service.assert_materializable(notebook_id, option_id)
        if view.lifecycle_status not in {"selected", "materialized", "executed"}:
            raise OptionLifecycleTransitionInvalid(
                f"option {option_id} is {view.lifecycle_status}; materialization requires selected",
                option_id=option_id,
                lifecycle_status=view.lifecycle_status,
            )

        existing = self.service.store.read_materialization(
            notebook_id, option_id, current.option_revision
        )
        if existing is not None:
            if (
                materialization_id is not None
                and materialization_id != existing.materialization_id
            ):
                raise _fail(
                    "the requested materialization id conflicts with the persisted materialization",
                    option_id=option_id,
                    reason="MATERIALIZATION_ID_CONFLICT",
                )
            if draft_id is not None and draft_id != existing.draft_id:
                raise _fail(
                    "the requested draft id conflicts with the persisted materialization",
                    option_id=option_id,
                    reason="DRAFT_ID_CONFLICT",
                )
            draft = PipelineDraftStore(self.service.project_root).get(existing.draft_id)
            self._validate_binding_provenance(current, existing, draft)
            return MaterializationResult(existing, draft)
        if view.lifecycle_status == "executed":
            raise _fail("an executed option cannot be materialized again", option_id=option_id)

        assert_executable(current, context)
        if decision is None or decision.recommendation_decision_id != current.recommendation_decision_id:
            raise _fail(
                "the option's recommendation decision is missing or does not match",
                option_id=option_id,
                option_revision=current.option_revision,
            )
        if decision.generation_context_hash != current.generation_context_hash:
            raise OptionRevisionStale(
                f"option {option_id} recommendation context no longer matches its revision",
                option_id=option_id,
                requested_revision=current.option_revision,
                current_revision=current.option_revision,
                reason="recommendation_context_mismatch",
            )
        self._validate_evidence_pins(notebook_id, current, decision)
        proposal = view.current_stored_revision.proposal
        self._validate_proposal(current, proposal, notebook.projection_source)

        provenance = {
            "notebook_id": notebook_id,
            "option_id": option_id,
            "option_revision": str(current.option_revision),
            "recommendation_decision_id": current.recommendation_decision_id,
            "run_family_id": notebook.run_family_id,
        }
        if binding_ref is not None:
            provenance["capability_resolution_binding_ref"] = binding_ref
        source = notebook.projection_source
        try:
            if source is not None and source.kind == "run":
                draft = self._materialize_run(
                    notebook,
                    proposal.to_dict(),
                    provenance,
                    draft_id=draft_id,
                )
                mode = "rerun_child"
                pins = {
                    "source_run_id": proposal.target["run_id"],
                    "source_model_node_id": proposal.target["node_ref"],
                    "source_op_node_id": proposal.target["node_ref"],
                    "source_node_hash": proposal.target["node_hash"],
                    "source_forest_node_key": proposal.target["forest_node_key"],
                    "source_context_fingerprint": proposal.preconditions["context_fingerprint"],
                    "dataset_upload_sha256": None,
                }
            elif source is not None and source.kind == "dataset":
                draft = self._materialize_dataset(
                    notebook,
                    proposal.to_dict(),
                    provenance,
                    draft_id=draft_id,
                )
                mode = "genesis"
                pins = {
                    "source_run_id": None,
                    "source_model_node_id": None,
                    "source_op_node_id": None,
                    "source_node_hash": None,
                    "source_forest_node_key": None,
                    "source_context_fingerprint": None,
                    "dataset_upload_sha256": source.upload_sha256,
                }
            else:
                raise _fail("a source-bound projection is required", option_id=option_id)
        except OptionMaterializationFailed:
            raise
        except (OSError, ValueError, KeyError, ModelOptionsError, TypeError) as exc:
            raise _fail(
                "the selected Option could not produce a valid Pipeline Draft",
                option_id=option_id,
                reason=str(exc),
            ) from exc

        materialization_kwargs: dict[str, Any] = {
            "materialization_id": (
                f"mat_{uuid4().hex}"
                if materialization_id is None
                else materialization_id
            ),
            "option_id": option_id,
            "option_revision": current.option_revision,
            "proposal_id": current.typed_proposal_id,
            "proposal_revision": current.typed_proposal_revision,
            "freshness_dependency_fingerprint": current.freshness_dependency_fingerprint,
            "generation_context_id": current.generation_context_id,
            "draft_id": draft.draft["draft_id"],
            "draft_hash": draft.draft_hash,
            "draft_execution_mode": mode,
            "run_family_id": notebook.run_family_id,
            **pins,
        }
        if binding_ref is not None:
            materialization_kwargs["capability_resolution_binding_ref"] = binding_ref
            materialization = OptionMaterializationV11(**materialization_kwargs)
        else:
            materialization = OptionMaterialization(**materialization_kwargs)
        self._validate_binding_provenance(current, materialization, draft)
        self.service.store.append_materialization(notebook_id, materialization)
        if view.lifecycle_status == "selected":
            self.service._transition(
                notebook_id,
                view,
                to_status="materialized",
                actor="agent",
                reason="draft_materialized",
                trace=trace,
            )
        if trace is not None:
            lifecycle_payload = {
                "option_id": option_id,
                "option_revision": current.option_revision,
                "from_status": "selected",
                "to_status": "materialized",
                "axis": "lifecycle",
                "reason": "draft_materialized",
            }
            if binding_ref is not None:
                lifecycle_payload["capability_resolution_binding_ref"] = binding_ref
            trace.emit(
                "option.lifecycle.changed",
                payload=lifecycle_payload,
            )
        return MaterializationResult(materialization, draft)

    def _validate_binding_provenance(
        self,
        revision: Any,
        materialization: OptionMaterialization,
        draft: StoredDraft,
    ) -> None:
        """Require one binding identity across Option, Materialization, Draft."""

        expected = getattr(revision, "capability_resolution_binding_ref", None)
        materialization_ref = getattr(
            materialization, "capability_resolution_binding_ref", None
        )
        draft_provenance = draft.draft.get("notebook_provenance") or {}
        draft_ref = draft_provenance.get("capability_resolution_binding_ref")
        if expected is None:
            if materialization_ref is not None or draft_ref is not None:
                raise _fail(
                    "an unbound option cannot carry capability binding provenance",
                    option_id=revision.option_id,
                    reason="CAPABILITY_BINDING_PROVENANCE_UNEXPECTED",
                )
            return
        if materialization_ref != expected or draft_ref != expected:
            raise OptionRevisionStale(
                "capability binding provenance does not match the current option",
                option_id=revision.option_id,
                option_revision=revision.option_revision,
                reason="capability_binding_provenance_mismatch",
            )

    def _validate_evidence_pins(
        self,
        notebook_id: str,
        revision: NotebookOptionRevisionV11,
        decision: Any,
    ) -> None:
        packs = []
        for pack_hash in decision.evidence_pack_hashes:
            pack = self.service.store.read_evidence_pack(notebook_id, pack_hash)
            if pack is None:
                raise _fail(
                    "a recommendation evidence pack is missing",
                    option_id=revision.option_id,
                    evidence_pack_hash=pack_hash,
                )
            packs.append(pack)
        records = {
            record.get("evidence_id"): record
            for pack in packs
            for record in pack.get("records", [])
            if isinstance(record, Mapping)
        }
        for reference in revision.evidence_refs:
            record = records.get(reference.evidence_id)
            if not isinstance(record, Mapping) or record.get("result_hash") != reference.result_hash:
                raise _fail(
                    "an option evidence ref is not present in its persisted pack",
                    option_id=revision.option_id,
                    evidence_id=reference.evidence_id,
                )

    def _validate_proposal(
        self,
        revision: NotebookOptionRevisionV11,
        proposal: Any,
        source: Any,
    ) -> None:
        definition = self.service.registry.require(
            proposal.operation_id, proposal.operation_version
        )
        try:
            definition.validate(
                target=proposal.target,
                preconditions=proposal.preconditions,
                changes=proposal.changes,
            )
        except Exception as exc:
            raise _fail("the persisted typed proposal is no longer valid", reason=str(exc)) from exc
        if source is None:
            raise _fail("projection source is missing")
        if source.kind == "run" and proposal.operation_id not in {
            "model.rerun",
            "model.custom",
        }:
            raise _fail("run projections require a model.rerun or model.custom proposal")
        if source.kind == "dataset" and proposal.operation_id not in {
            "model.genesis",
            "model.custom",
        }:
            raise _fail("dataset projections require a model.genesis or model.custom proposal")

    def _materialize_run(
        self,
        notebook: Any,
        proposal: Mapping[str, Any],
        provenance: Mapping[str, str],
        *,
        draft_id: str | None = None,
    ) -> StoredDraft:
        if proposal["target"]["run_id"] != notebook.active_head_run_id:
            raise OptionRevisionStale(
                "the rerun proposal is not pinned to the Notebook active head",
                option_id=provenance["option_id"],
                requested_revision=int(provenance["option_revision"]),
                current_revision=int(provenance["option_revision"]),
                reason="rerun_target_not_active_head",
            )
        changes = proposal.get("changes") or {}
        target = proposal["target"]
        custom = proposal.get("operation_id") == "model.custom"
        if not custom and set(changes) - {"model_options"}:
            raise _fail("run materialization only accepts model_options changes")
        if custom:
            params = self._custom_model_params(notebook, proposal, provenance, dataset=False)
        try:
            source = create_rerun_draft_from_node(
                self.service.project_root,
                source_run_id=target["run_id"],
                source_model_node_id=target["node_ref"],
                source_op_node_id=target["node_ref"],
                source_node_hash=target["node_hash"],
                source_forest_node_key=target["forest_node_key"],
                source_context_fingerprint=proposal["preconditions"]["context_fingerprint"],
                notebook_provenance=provenance,
                model_options=None if custom else changes.get("model_options"),
                persist=not custom,
                draft_id=draft_id,
            )
        except (ModelOptionsError, OSError, TypeError, ValueError) as exc:
            if custom or not changes.get("model_options"):
                raise
            raise _fail(
                "run model_options patch failed the target model contract",
                option_id=provenance["option_id"], reason=getattr(exc, "code", str(exc)),
            ) from exc
        if not custom:
            return source
        draft = source.draft
        model = next(node for node in draft["graph"]["nodes"] if node["node_type"] == "model")
        model.update(model_family="custom", model_type="custom", editable_schema=[],
                     editable_schema_hash=schema_hash([]), source_params={}, params=params)
        return PipelineDraftStore(self.service.project_root).create(draft)

    def _custom_model_params(
        self, notebook, proposal, provenance, *, dataset: bool,
    ) -> dict[str, Any]:
        action = "materialization" if dataset else "rerun"
        current = self.service.store.read_option(
            notebook.notebook_id, provenance["option_id"]
        ).current_revision
        expected_binding_ref = getattr(current, "capability_resolution_binding_ref", None)
        changes = dict(proposal.get("changes") or {})
        if not expected_binding_ref or changes.get("binding_ref") != expected_binding_ref:
            raise OptionRevisionStale(
                f"custom capability {action} is not bound to the current resolution",
                option_id=provenance["option_id"],
                option_revision=int(provenance["option_revision"]),
                current_revision=int(provenance["option_revision"]),
                reason="custom_binding_mismatch",
            )
        if self.service.capability_bindings is None:
            raise _fail("custom capability binding catalog is unavailable")
        try:
            _, binding = self.service.capability_bindings.require_reference(
                expected_binding_ref, scope_candidates=notebook_scopes(notebook))
        except Exception as exc:
            raise _fail("custom capability binding is not currently usable") from exc
        if changes.get("capability_ref") != binding.implementation_ref:
            raise _fail("custom capability implementation is not server-bound")
        operation = changes.get("operation")
        if operation not in binding.allowed_operations:
            raise _fail("custom capability operation is not admitted")
        handle = "table_1" if dataset else proposal["target"]["node_ref"]
        input_handle = changes.get("input_handle", handle)
        if input_handle != handle:
            expected = "a verified dataset handle" if dataset else "the pinned source node"
            raise _fail(f"custom capability input_handle is not {expected}")
        parameters = changes.get("parameters", {})
        encoded = json.dumps(
            parameters,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
        if len(encoded) > 256 * 1024:
            raise _fail("custom capability parameters exceed the bounded input limit")
        consumers = changes.get("consumer_slots") or ["notebook_option_planner"]
        if not set(consumers) <= set(binding.allowed_consumers):
            raise _fail("custom capability consumer slot is not admitted")
        model_params: dict[str, Any] = {
            "model_type": "custom",
            "capability_ref": binding.implementation_ref,
            "binding_ref": binding.content_digest,
            "operation": operation,
            "input_handle": input_handle,
            "parameters": dict(parameters),
            "consumer_slots": list(consumers),
        }
        if "expected_artifacts" in changes:
            model_params["expected_artifacts"] = list(changes["expected_artifacts"])
        return model_params

    def _materialize_dataset(
        self,
        notebook: Any,
        proposal: Mapping[str, Any],
        provenance: Mapping[str, str],
        *,
        draft_id: str | None = None,
    ) -> StoredDraft:
        source = notebook.projection_source
        if proposal["target"]["dataset_source_id"] != source.upload_sha256:
            raise OptionRevisionStale(
                "the genesis proposal is not pinned to the Notebook dataset",
                option_id=provenance["option_id"],
                requested_revision=int(provenance["option_revision"]),
                current_revision=int(provenance["option_revision"]),
                reason="dataset_source_changed",
            )
        if proposal.get("operation_id") == "model.custom":
            return self._materialize_custom_dataset(
                notebook,
                proposal,
                provenance,
                draft_id=draft_id,
            )
        profile = self.service._dataset_header_profile(source)
        columns = tuple(item["name"] for item in profile.get("columns", []) if item.get("name"))
        changes = proposal.get("changes") or {}
        table_params = dict(changes.get("table_params") or {})
        try:
            model_params = proposed_model_params(changes)
        except ValueError as error:
            raise _fail(str(error)) from error
        allowed_table = {"sheet_name", "transpose"}
        if set(table_params) - allowed_table:
            raise _fail("genesis materialization received unknown table params")
        model_type = model_params.get("model_type")
        if not isinstance(model_type, str) or not model_type:
            raise _fail("genesis model_params requires model_type")
        capability = next((item for item in build_capabilities().get("model_types", [])
                           if item.get("key") == model_type), None)
        if not capability or not capability.get("schema_id"):
            raise _fail("genesis model_type is not a registered executable capability")
        recipe_contract = recipe_contract_for_model_type(model_type)
        try:
            model_params = bind_proposed_model_options(model_params, source.upload_sha256)
        except ModelOptionsError as exc:
            raise _fail("genesis model_options failed validation", reason=exc.code) from exc
        except ValueError as exc:
            raise _fail(str(exc)) from exc
        try:
            if recipe_contract is not None:
                self.check_recipe(source, recipe_contract, model_params, columns)
                family, spec = None, {}
            else:
                family, spec = notebook_genesis(
                    model_params, columns,
                    requires_x=any(isinstance(p, dict) and p.get("role") == "x" and p.get("required")
                                   for p in capability.get("params", [])),
                )
        except (RecipeValidationError, OperationValidationError) as exc:
            raise _fail(str(exc), **getattr(exc, "details", {})) from exc
        run_level = {key: model_params[key] for key in GENESIS_RUN_LEVEL_FIELDS if key in model_params}
        if family and family.builds_native_params:
            branch = spec["branches"][0]
            model_params = family.build_model_params(
                spec, branch, list(branch["predictors"]), str(spec.get("covariance") or family.default_covariance)
            )
        model_params = {key: value for key, value in model_params.items() if key not in run_level}
        model_params.update(genesis_run_params(run_level))
        draft = create_genesis_draft(
            self.service.project_root,
            upload_sha256=source.upload_sha256 or "",
            filename=source.filename or "dataset.csv",
            sheet_names=tuple(source.sheet_names),
            columns=columns,
            model_family=(recipe_contract.model_family if recipe_contract is not None else "regression"),
            notebook_provenance=provenance,
            draft_id=draft_id,
        )
        store = PipelineDraftStore(self.service.project_root)
        try:
            if table_params:
                draft = store.update_node_params(
                    draft.draft["draft_id"], "table_1", table_params
                )
            if model_params:
                draft = store.update_node_params(
                    draft.draft["draft_id"], "model_1", model_params
                )
            return draft
        except Exception:
            store.delete(draft.draft["draft_id"])
            raise

    def _read_recipe_preflight_source(
        self,
        source: Any,
        recipe_contract: Any,
        model_params: Mapping[str, object],
    ) -> pd.DataFrame:
        """Read only a Recipe's declared columns, completely or not at all.

        Evidence inspection can report a truncated sample. Admission cannot:
        a sample cannot prove there are no later duplicate timestamps, gaps, or
        transform-ineligible values.  This keeps the existing bounded source
        policy while rejecting a source that exceeds it instead of inspecting a
        prefix and treating the result as complete.
        """

        upload_sha256 = getattr(source, "upload_sha256", None)
        if not isinstance(upload_sha256, str) or not upload_sha256:
            raise _fail(
                "RECIPE_PREFLIGHT_SOURCE_UNAVAILABLE: the pinned upload identity is missing"
            )
        try:
            path = verify_upload(self.service.project_root, upload_sha256)
            columns = list(dict.fromkeys(recipe_contract.source_columns(model_params)))
            suffix = Path(getattr(source, "filename", "") or "").suffix.lower()
            read_limit = MAX_SOURCE_ROWS + 1
            if suffix == ".csv":
                frame = pd.read_csv(path, usecols=columns, nrows=read_limit)
            elif suffix in {".xlsx", ".xls"}:
                with pd.ExcelFile(path) as workbook:
                    sheet_names = tuple(getattr(source, "sheet_names", ()) or ())
                    sheet = sheet_names[0] if sheet_names else workbook.sheet_names[0]
                    frame = pd.read_excel(
                        workbook,
                        sheet_name=sheet,
                        usecols=columns,
                        nrows=read_limit,
                    )
            elif suffix in STATISTICAL_FORMATS:
                frame = read_table(path, suffix=suffix, nrows=read_limit, usecols=columns)
            else:
                raise ValueError(f"unsupported dataset upload type: {suffix or 'unknown'}")
        except RecipeValidationError:
            raise
        except (ImportError, OSError, TypeError, UnicodeError, ValueError) as exc:
            raise _fail(
                "RECIPE_PREFLIGHT_SOURCE_UNAVAILABLE: the verified source could not be opened"
            ) from exc
        if len(frame) > MAX_SOURCE_ROWS:
            raise _fail(
                "RECIPE_PREFLIGHT_SOURCE_BOUNDED: the complete source exceeds the preflight row limit"
            )
        try:
            verify_upload(self.service.project_root, upload_sha256)
        except (OSError, ValueError) as exc:
            raise _fail(
                "RECIPE_PREFLIGHT_SOURCE_UNAVAILABLE: the verified source changed during preflight"
            ) from exc
        return frame

    def _materialize_custom_dataset(
        self,
        notebook: Any,
        proposal: Mapping[str, Any],
        provenance: Mapping[str, str],
        *,
        draft_id: str | None = None,
    ) -> StoredDraft:
        """Create a provenance-only Draft for the authorized custom gateway."""

        source = notebook.projection_source
        if source is None or source.kind != "dataset":
            raise _fail("custom capability materialization requires a dataset source")
        model_params = self._custom_model_params(notebook, proposal, provenance, dataset=True)
        profile = self.service._dataset_header_profile(source)
        columns = tuple(item["name"] for item in profile.get("columns", []) if item.get("name"))
        try:
            return create_genesis_draft(
                self.service.project_root,
                upload_sha256=source.upload_sha256 or "",
                filename=source.filename or "dataset.csv",
                sheet_names=tuple(source.sheet_names),
                columns=columns,
                model_family="custom",
                model_params=model_params,
                notebook_provenance=provenance,
                draft_id=draft_id,
            )
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise _fail(
                "the custom capability could not produce a valid provenance Draft",
                reason=str(exc),
            ) from exc


__all__ = ["MaterializationResult", "NotebookOptionMaterializer"]

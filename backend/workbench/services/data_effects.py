"""One receipt for a newly published or a recovered child dataset."""

from __future__ import annotations

from pathlib import Path

from ..code_execution import (CodeExecuteSpecV1, CodeExecuteValidationError, NondeterministicCodeError,
                              apply_code_execute, preview_code_execute)
from ..data_operations import DataColumnsCastSpecV1, StaleDataPreview, confirm_cast, preview_data_column_cast, preview_data_columns_cast
from ..data_operations.specs import cast_spec
from ..graph_model import NodeKind
from ..graph_store import GraphStore
from ..research_contracts import same_request
from .pinned_run_directory import PinnedRunError
from .server_run_artifacts import RegisteredRunArtifacts
from .operation_execution import OperationEffect
from ..repository.proposals import ProposalConfirmationError, ProposalStaleError
from .workflow_operations import ConfirmedOperationHandler


_CAST_PREVIEWS = {"data.column.cast": preview_data_column_cast, "data.columns.cast": preview_data_columns_cast}
DATA_EFFECTS = frozenset(_CAST_PREVIEWS) | {"code.execute"}


def review_data_operation(service, session_id, chain_id, spec, preview):
    """Admit the preview once, keeping the review identity stable for risk grants and retries."""
    operation = spec.operation_id
    if operation not in DATA_EFFECTS:
        raise ValueError("This operation has no manual dataset effect.")
    name = operation.replace(".", "-")
    conditions = dict(context_version=f"{name}.v1", context_fingerprint=preview.fingerprint,
                      active_head_run_id=spec.source_run_id, owner_resolution="typed_data_node")
    if isinstance(spec, CodeExecuteSpecV1):
        prefix = "code_exec"
        changes = dict(code=spec.code, language=spec.language, output_format=spec.output_format)
        conditions["source_sha256"] = preview.source_sha256
        risks = ["arbitrary user code, run sandboxed against a copy of the source",
                 "sandboxed does not mean low risk; downstream model rerun required"]
    else:
        prefix = "data_casts" if isinstance(spec, DataColumnsCastSpecV1) else "data_cast"
        changes = spec.changes()
        risks = ["downstream model rerun required"]
    target = dict(run_id=spec.source_run_id, node_ref=spec.source_node_id,
                  artifact_id=spec.source_artifact_id, **changes)
    service.operation_registry.require(operation, spec.operation_version).validate(
        target=target, preconditions=conditions, changes=changes)
    request = dict(proposal_id=f"proposal_{prefix}_{preview.fingerprint[:24]}", session_id=session_id, chain_id=chain_id,
                   operation_id=operation, operation_version=spec.operation_version, command_id=None, target=target,
                   preconditions=conditions, changes=changes, risks=risks, evidence_refs=[f"{name}-preview"],
                   expected_effect=["create one immutable child data artifact"])
    store = service.proposal_store
    try:
        proposal = store.create(**request)
    except ProposalConfirmationError:
        proposal = store.latest_revision(request["proposal_id"])
        row = proposal.to_dict()
        if not proposal.has_valid_fingerprint() or not same_request({k: row[k] for k in request}, request):
            raise ProposalConfirmationError("A different proposal owns this preview fingerprint.") from None
    else:
        service.events.emit(session_id, "proposal_ready", proposal.to_dict())
        service.events.emit(session_id, "needs_confirmation",
                            {"proposal_id": proposal.proposal_id, "revision": proposal.revision})
    return proposal


def manual_data_handler(service, record, *, notebook_service, **options):
    session = service.repository.get_metadata(record.agent_session_id)
    if (record.operation_id not in DATA_EFFECTS or options["executor_key"] != record.operation_id
            or record.actor_type != "human_ui" or record.execution.get("capability_notebook_id")
            or session.get("role") != "chain" or session.get("chain_id") != record.chain_id
            or record.chain_id != "data_chain:" + record.target["run_id"]):
        raise PermissionError("Manual execution requires a confirmed data operation on the selected chain.")
    return DataOperationHandler(service, **options)


class DataOperationHandler(ConfirmedOperationHandler):
    async def validate(self, record):
        await super().validate(record)
        if self.executor_key != record.operation_id:
            raise ProposalStaleError("The data operation no longer matches its executor.")
        if self.executor_key in _CAST_PREVIEWS and not record.execution.get("bindings"):
            preview = _CAST_PREVIEWS[self.executor_key](self.project_root, data_spec(record))
            if preview.fingerprint != record.preconditions.get("context_fingerprint"):
                raise ProposalStaleError(f"{self.executor_key.replace('.', ' ')} preview is stale")

    async def prepare(self, record, *, execution_key, failpoint):
        return OperationEffect(status="submitted")

    async def execute(self, record, *, execution_key, failpoint):
        return execute_data_effect(self.project_root, record, execution_key)

    async def reconcile(self, record, *, execution_key, failpoint):
        return reconcile_data_effect(self.project_root, record, execution_key)


def data_spec(record):
    target = record.target
    if record.operation_id == "code.execute":
        return CodeExecuteSpecV1(target["run_id"], target["node_ref"], target["artifact_id"], target["code"],
                                 target.get("language", "python"), target.get("output_format", "csv"))
    return cast_spec(record.operation_id, target)


def execute_data_effect(project_root, record, execution_key):
    spec = data_spec(record)
    if isinstance(spec, CodeExecuteSpecV1):
        preview = preview_code_execute(project_root, spec)
        expected_fingerprint = record.preconditions.get("context_fingerprint")
        if preview.fingerprint != expected_fingerprint:
            if preview.status != "ready":
                raise CodeExecuteValidationError(
                    f"code failed when re-run for execution: {preview.error or 'unknown error'}"
                )
            if preview.source_sha256 != record.preconditions.get("source_sha256", preview.source_sha256):
                raise ProposalStaleError("code execute preview is stale")
            raise NondeterministicCodeError(
                "the code produced a different result than the one confirmed; it is "
                "not a deterministic transform, so nothing was written"
            )
        effect = apply_code_execute(project_root, spec, preview, execution_key_value=execution_key)
    else:
        try:
            preview, effect = confirm_cast(project_root, spec, record.preconditions.get("context_fingerprint"),
                                           execution_key_value=execution_key)
        except StaleDataPreview as exc:
            raise ProposalStaleError(f"{spec.operation_id.replace('.', ' ')} preview is stale") from exc
    index = RegisteredRunArtifacts(Path(project_root) / "runs" / spec.source_run_id)
    return _receipt(spec, preview.to_dict(), index, effect.artifact_id, effect.recipe_artifact_id, effect.child_node_id)


def reconcile_data_effect(project_root, record, execution_key):
    """Reconstruct a bound effect from its registered recipe without dispatching user code."""
    spec = data_spec(record)
    bound = record.execution["bindings"]
    data_id, recipe_id = bound["data_artifact_id"], bound["data_recipe_artifact_id"]
    child_id = bound["data_child_node_id"]
    runs = Path(project_root) / "runs"
    try:
        index = RegisteredRunArtifacts(runs / spec.source_run_id)
        recipe = index.verified(recipe_id)
        output = index.verified(data_id)
        source = index.verified(spec.source_artifact_id)
    except PinnedRunError as exc:
        raise ValueError("Cannot verify the registered dataset and recipe.") from exc
    if (recipe is None or not recipe.payload or output is None or source is None
            or bound.get("data_sha256", output.sha256) != output.sha256
            or bound.get("data_recipe_sha256", recipe.sha256) != recipe.sha256):
        raise ValueError("The bound data, recipe or source is missing or changed.")
    saved = recipe.payload
    preview = saved["preview"]
    graph = GraphStore(runs).read(spec.source_run_id)
    child = graph.nodes[child_id]
    if (saved["execution_key"] != execution_key or not same_request(saved["spec"], spec.to_dict())
            or preview["fingerprint"] != record.preconditions.get("context_fingerprint")
            or preview["status"] != "ready" or saved["source"]["artifact_id"] != source.artifact_id
            or saved["source"]["sha256"] != source.sha256 or preview["source_sha256"] != source.sha256
            or saved["result"]["artifact_id"] != output.artifact_id
            or saved["result"]["path"] != index.entry(data_id)["path"]
            or graph.run_id != spec.source_run_id or child.id != child_id or child.kind != NodeKind.DATASET_STAGE
            or child.payload_ref != saved["result"]["path"] or child.parent_stage_id != spec.source_node_id
            or child.node_hash and child.node_hash != output.sha256
            or not any(item.get("operation_id") == spec.operation_id and item.get("execution_key") == execution_key
                       and item.get("recipe_path") == index.entry(recipe_id)["path"]
                       and item.get("schema_fingerprint") == preview["schema_fingerprint_after"]
                       for item in child.annotations)):
        raise ValueError("The bound recipe does not describe the confirmed child dataset.")
    return _receipt(spec, preview, index, data_id, recipe_id, child_id)


def _receipt(spec, preview, index, data_id, recipe_id, child_id):
    data, recipe = index.entry(data_id), index.entry(recipe_id)
    if (not index.current() or data["artifact_type"] != "derived_data" or recipe["artifact_type"] != "metadata"
            or spec.operation_id != data["step"] or spec.operation_id != recipe["step"]
            or data["inputs"] != [spec.source_artifact_id] or recipe["inputs"] != [spec.source_artifact_id, data_id]):
        raise ValueError("The registered output does not match the confirmed source and operation.")
    execution = dict(source_run_id=spec.source_run_id, source_node_ref=spec.source_node_id,
                     source_artifact_id=spec.source_artifact_id, data_preview_fingerprint=preview["fingerprint"],
                     source_sha256=preview["source_sha256"])
    outputs = dict(status="completed", source_run_id=spec.source_run_id, source_node_id=spec.source_node_id,
                   source_artifact_id=spec.source_artifact_id, artifact_id=data_id, artifact_path=data["path"],
                   recipe_artifact_id=recipe_id, recipe_path=recipe["path"], child_node_id=child_id,
                   preview_fingerprint=preview["fingerprint"])
    diff = dict(kind="data.schema_diff.v1", source_fingerprint=preview["schema_fingerprint_before"],
                result_fingerprint=preview["schema_fingerprint_after"])
    checks = dict(source_immutable=True, artifact_registered=True, graph_child=True, preview_matches_effect=True,
                  downstream_rerun_required=preview["downstream_invalidation"])
    if isinstance(spec, CodeExecuteSpecV1):
        execution.update(language=spec.language, code_sha256=spec.code_sha256)
        outputs["stdout"] = preview["stdout"]
        checks.update(sandboxed=True, deterministic=True)
        diff.update({key: preview[key] for key in ("columns_added", "columns_removed", "dtype_changes",
                                                   "row_count_before", "row_count_after")})
    elif isinstance(spec, DataColumnsCastSpecV1):
        execution["casts"] = [item.to_dict() for item in spec.casts]
        checks["columns_cast"] = [item.column for item in spec.casts]
        diff["casts"] = [{key: item[key] for key in ("column", "before_dtype", "after_dtype")} for item in preview["items"]]
    else:
        execution.update(column=spec.column, target_dtype=spec.target_dtype)
        diff.update(column=spec.column, before_dtype=preview["before_dtype"], after_dtype=preview["after_dtype"])
    return OperationEffect(outputs=outputs, diff_ref=diff, execution=execution,
                           bindings=dict(data_artifact_id=data_id, data_child_node_id=child_id,
                                         data_recipe_artifact_id=recipe_id, data_sha256=data["sha256"],
                                         data_recipe_sha256=recipe["sha256"]),
                           verification=dict(passed=True, status="completed", checks=checks))

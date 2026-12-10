"""Request-independent preparation and submission for model reruns."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from pydantic import ValidationError

from ..canonical import sha256_canonical
from ..events import get_event_manager
from ..graph_model import NodeKind, Stage
from ..graph_store import GraphStore
from ..lineage.op_contract import (
    OpOverrideError,
    resolve_operation_contract,
    resolve_overrides_target,
    validate_overrides,
)
from ..lineage.hashing import override_hash
from ..lineage.node_write_validation import (
    NodeWriteOperationRequestV1,
    validate_rerun_operation_target,
)
from ..lineage.run_inputs import read_run_inputs
from ..lineage.upload_store import UploadHashMismatch, resolve_upload, sha256_bytes
from ..model_options import ModelOptionsError
from ..repository.run_repository import _read_manifest, _resolve_run_root
from .run_service import (
    RerunDeclarationError,
    _submit_run,
    merge_form_overrides,
    reject_invalid_rerun_declarations,
)


TERMINAL_RUN_STATUSES = frozenset(
    {"completed", "failed", "cancelled", "interrupted", "partial", "blocked"}
)


def editable_rerun_nodes(project_root: Path | str, run_id: str) -> list[str]:
    """Nodes of a run that a rerun can start from (its editable stages)."""

    runs_root = Path(project_root) / "runs"
    graph = GraphStore(runs_root=runs_root).read(run_id)
    manifest = _read_manifest(runs_root / run_id)
    return sorted(
        node_id
        for node_id, node in graph.nodes.items()
        if resolve_operation_contract(
            stage=node.stage.value if node.stage is not None else None, manifest=manifest
        )
        is not None
    )


_DATA_RECORD_STAGES = (Stage.CLEAN, Stage.SOURCE)


def data_record_node(project_root: Path | str, run_id: str) -> str | None:
    """The dataset node a whole-run edit is recorded from when the run has no model.

    It is the pipeline dataset the run's analyses read (the cleaned stage, else
    the source), and only when the run's saved request reproduces the run: its
    form names the run's own pipeline mode. A rerun from it repeats that request
    with the new declarations and nothing else.
    """

    runs_root = Path(project_root) / "runs"
    run_root = runs_root / run_id
    manifest = _read_manifest(run_root)
    try:
        inputs = read_run_inputs(run_root)
    except (OSError, ValueError):
        return None
    form = inputs.get("form") if isinstance(inputs, dict) else None
    if not isinstance(form, dict) or form.get("mode", "auto") != manifest.get("mode"):
        return None
    graph = GraphStore(runs_root=runs_root).read(run_id)
    for stage in _DATA_RECORD_STAGES:
        nodes = sorted(node_id for node_id, node in graph.nodes.items()
                       if node.kind == NodeKind.DATASET_STAGE and node.stage == stage)
        if nodes:
            return nodes[0]
    return None


def metadata_record_nodes(project_root: Path | str, run_id: str) -> list[str]:
    """Nodes a whole-run metadata edit may be recorded from: the run's model nodes, else its data record node."""

    nodes = editable_rerun_nodes(project_root, run_id)
    if nodes:
        return nodes
    data_node = data_record_node(project_root, run_id)
    return [data_node] if data_node is not None else []


def run_record_node(project_root: Path | str, run_id: str) -> str | None:
    """The node a whole-run edit (variable metadata) is recorded from.

    A run with a model records it from its first model node (the run is
    re-estimated); a run with only data records it from its data record node
    (the data is re-imported with the new declarations). None only when the run
    has neither.
    """

    nodes = metadata_record_nodes(project_root, run_id)
    return nodes[0] if nodes else None


class RerunServiceError(RuntimeError):
    """A request-independent rerun rejection with a stable error code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class RerunBusyError(RerunServiceError):
    def __init__(self) -> None:
        super().__init__("slot_busy", "A run is already in progress.")


@dataclass(frozen=True)
class RerunSubmissionRequest:
    source_run_id: str
    from_node: str
    op_overrides: dict[str, Any]
    rerun_reason: str = "manual_override"
    rerun_from: dict[str, Any] | None = None
    workbench_context: dict[str, Any] | None = None
    before_dispatch: Callable[[str], None] | None = None
    # True only for an explicit variable-metadata edit, which may declare
    # columns outside the model (see reject_invalid_rerun_declarations).
    metadata_edit: bool = False
    rerun_input_fingerprint: str | None = None


@dataclass(frozen=True)
class RerunSubmissionResult:
    run_id: str
    status: str


@dataclass(frozen=True)
class RerunReconciliationRequest:
    source_run_id: str
    target_run_id: str
    from_node: str
    op_overrides: dict[str, Any]
    workbench_context: dict[str, Any]


@dataclass(frozen=True)
class RerunReconciliationResult:
    status: str
    target_run_id: str
    outputs: dict[str, Any]
    diff_ref: dict[str, Any] | None = None
    verification: dict[str, Any] = field(default_factory=dict)
    error: dict[str, Any] | None = None


_CANONICAL_CONTEXT_FIELDS = (
    "context_version",
    "context_fingerprint",
    "owner_run_id",
    "op_node_id",
    "node_hash",
    "forest_node_key",
    "owner_resolution",
    "active_head_run_id",
)


def rerun_input_fingerprint(inputs: dict[str, Any]) -> str:
    """Hash the saved values used to reconstruct a model run."""
    upload = inputs.get("upload") if isinstance(inputs, dict) else None
    if not isinstance(upload, dict) or not isinstance(inputs.get("form"), dict):
        raise ValueError("Saved rerun inputs need a form and upload identity.")
    sha, filename = upload.get("sha256"), upload.get("filename")
    if (not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{64}", sha)
            or (filename is not None and not isinstance(filename, str))):
        raise ValueError("Saved rerun upload identity is invalid.")
    from ..contracts.model.result_versions import VERSIONS_KEY

    evidence = {"form": inputs["form"], "upload": {"sha256": sha, "filename": filename}}
    if VERSIONS_KEY in inputs:
        evidence[VERSIONS_KEY] = inputs[VERSIONS_KEY]
    return sha256_canonical(evidence)


def saved_rerun_inputs(project_root: Path, run_id: str) -> dict[str, Any]:
    """Read the submitted form and the version receipts of its source models."""
    from ..contracts.model.result_versions import VERSIONS_KEY

    run_root = _resolve_run_root(str(project_root), run_id)
    inputs = read_run_inputs(run_root)
    if (inputs.get("form") or {}).get("model_type") == "linear_mixed_effects":
        from .lmm_result_adapter import read_lmm_public_results

        receipts = {model["model_id"]: model["payload"][VERSIONS_KEY] for model in read_lmm_public_results(run_root)
                    if VERSIONS_KEY in model["payload"]}
        if receipts:
            return {**inputs, VERSIONS_KEY: receipts}
    return inputs


def saved_rerun_input_fingerprint(project_root: Path, run_id: str) -> str:
    """Fingerprint the registered inputs needed for a rerun of an existing run."""
    return rerun_input_fingerprint(saved_rerun_inputs(project_root, run_id))


def read_verified_rerun_upload(project_root: Path, sha: str) -> bytes:
    if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{64}", sha):
        raise ValueError("Saved rerun upload SHA-256 is invalid.")
    data = resolve_upload(project_root, sha).read_bytes()
    if sha256_bytes(data) != sha:
        raise UploadHashMismatch("Saved rerun upload differs from its registered SHA-256.")
    return data


def _validate_workbench_context(
    runs_root: Path,
    request: RerunSubmissionRequest,
) -> None:
    """Reuse the node-operation validator for Agent-originated reruns."""

    context = request.workbench_context
    if context is None:
        return
    if not isinstance(context, dict):
        raise RerunServiceError(
            "invalid_workbench_context",
            "workbench_context must be an object.",
        )

    missing = [field for field in _CANONICAL_CONTEXT_FIELDS if not context.get(field)]
    if missing:
        raise RerunServiceError(
            "invalid_workbench_context",
            "workbench_context missing canonical fields: " + ", ".join(missing),
        )
    if context["owner_run_id"] != request.source_run_id:
        raise RerunServiceError(
            "context_mismatch",
            "workbench_context owner_run_id does not match source_run_id.",
        )
    if context["op_node_id"] != request.from_node:
        raise RerunServiceError(
            "context_mismatch",
            "workbench_context op_node_id does not match from_node.",
        )

    try:
        target = NodeWriteOperationRequestV1(
            request_id=str(
                context.get("operation_record_id")
                or context.get("proposal_id")
                or f"rerun:{request.source_run_id}:{request.from_node}"
            ),
            operation="rerun",
            context_version=context["context_version"],
            context_fingerprint=context["context_fingerprint"],
            owner_run_id=context["owner_run_id"],
            op_node_id=context["op_node_id"],
            node_hash=context["node_hash"],
            forest_node_key=context["forest_node_key"],
            owner_resolution=context["owner_resolution"],
            active_head_run_id=context["active_head_run_id"],
        )
    except ValidationError as exc:
        raise RerunServiceError(
            "invalid_workbench_context",
            "workbench_context failed node-operation schema validation.",
        ) from exc

    try:
        validate_rerun_operation_target(runs_root, target)
    except ValueError as exc:
        message = str(exc)
        code = message.split(":", 1)[0]
        raise RerunServiceError(code, message) from exc


def _require_data_record_edit(project_root: Path, request: RerunSubmissionRequest) -> None:
    """Admit a rerun from a node without a model contract only as a metadata edit from the run's data record node."""

    if not request.metadata_edit or request.from_node not in metadata_record_nodes(
        project_root, request.source_run_id
    ):
        raise RerunServiceError(
            "node_not_editable",
            f"Node {request.from_node} is not editable.",
        )
    if set(request.op_overrides) != {"labels"} or not isinstance(request.op_overrides["labels"], dict):
        raise RerunServiceError(
            "invalid_overrides",
            "A metadata edit recorded from data changes only labels.",
        )


class RerunService:
    """Prepare and submit a rerun without depending on FastAPI request types."""

    def __init__(self, project_root: Path | str) -> None:
        self.project_root = Path(project_root).resolve()

    def submit(self, request: RerunSubmissionRequest) -> RerunSubmissionResult:
        source_run_root = _resolve_run_root(str(self.project_root), request.source_run_id)
        manifest = _read_manifest(source_run_root)
        if manifest.get("status") not in TERMINAL_RUN_STATUSES:
            raise RerunServiceError(
                "parent_not_terminal",
                f"Parent run not terminal (status={manifest.get('status')}).",
            )

        graph = GraphStore(runs_root=self.project_root / "runs").read(
            request.source_run_id
        )
        node = graph.nodes.get(request.from_node)
        if node is None:
            raise RerunServiceError(
                "unknown_from_node",
                f"from_node not in run graph: {request.from_node}",
            )
        stage = node.stage.value if node.stage is not None else None
        contract = resolve_operation_contract(stage=stage, manifest=manifest)
        if contract is None:
            _require_data_record_edit(self.project_root, request)
        else:
            try:
                target = resolve_overrides_target(contract, request.op_overrides)
                validate_overrides(target, request.op_overrides)
            except OpOverrideError as exc:
                raise RerunServiceError("invalid_overrides", str(exc)) from exc

        _validate_workbench_context(self.project_root / "runs", request)

        try:
            inputs = saved_rerun_inputs(self.project_root, request.source_run_id)
        except (FileNotFoundError, OSError) as exc:
            raise RerunServiceError(
                "missing_run_inputs",
                "Parent run has no run_inputs.json (not rerunnable).",
            ) from exc
        if request.rerun_input_fingerprint is not None:
            try:
                current_fingerprint = rerun_input_fingerprint(inputs)
            except (TypeError, ValueError) as exc:
                raise RerunServiceError("stale_rerun_inputs", "The saved rerun inputs became invalid.") from exc
            if current_fingerprint != request.rerun_input_fingerprint:
                raise RerunServiceError("stale_rerun_inputs", "The saved rerun form or upload changed after proposal admission.")
        parent_sha = (inputs.get("upload") or {}).get("sha256")
        if not parent_sha:
            raise RerunServiceError(
                "missing_upload_sha256",
                "Parent run_inputs.json has no upload sha256.",
            )
        try:
            upload_bytes = read_verified_rerun_upload(self.project_root, parent_sha)
        except (OSError, ValueError) as exc:
            raise RerunServiceError("unusable_parent_upload", str(exc)) from exc

        try:
            reject_invalid_rerun_declarations(
                inputs["form"],
                request.op_overrides,
                upload_bytes,
                str((inputs.get("upload") or {}).get("filename") or ""),
                metadata_edit=request.metadata_edit,
            )
        except RerunDeclarationError as exc:
            raise RerunServiceError(exc.code, str(exc)) from exc

        try:
            merged_form = merge_form_overrides(inputs["form"], request.op_overrides)
        except ModelOptionsError as exc:
            raise RerunServiceError(exc.code, str(exc)) from exc
        events = get_event_manager()
        if not events.try_acquire_slot():
            raise RerunBusyError()
        child_id: str | None = None
        try:
            result = _submit_run(
                self.project_root,
                form=merged_form,
                upload_bytes=upload_bytes,
                upload_filename=inputs["upload"].get("filename") or "upload.csv",
                started_at=datetime.now(timezone.utc).isoformat(),
                rerun_of=request.source_run_id,
                from_node=request.from_node,
                rerun_reason=request.rerun_reason,
                op_overrides=request.op_overrides,
                rerun_from=request.rerun_from,
                workbench_context=request.workbench_context,
                before_dispatch=request.before_dispatch,
                source_inputs=inputs,
            )
            child_id = result["run_id"]
            return RerunSubmissionResult(run_id=child_id, status=result["status"])
        except ModelOptionsError as exc:
            events.release_slot(child_id)
            raise RerunServiceError(exc.code, str(exc)) from exc
        except Exception:
            events.release_slot(child_id)
            raise

    def reconcile_submission(
        self,
        request: RerunReconciliationRequest,
    ) -> RerunReconciliationResult:
        """Observe a child run and verify immutable rerun provenance deterministically."""

        try:
            target_root = _resolve_run_root(str(self.project_root), request.target_run_id)
        except Exception:
            return RerunReconciliationResult(
                status="failed",
                target_run_id=request.target_run_id,
                outputs={
                    "target_run_id": request.target_run_id,
                    "status": "missing",
                },
                verification={
                    "passed": False,
                    "checks": {"child_run_present": False},
                },
                error={
                    "type": "ChildRunMissing",
                    "target_run_id": request.target_run_id,
                },
            )
        target_manifest = _read_manifest(target_root)
        target_status = str(target_manifest.get("status"))
        outputs = {
            "target_run_id": request.target_run_id,
            "status": target_status,
        }
        if target_status not in TERMINAL_RUN_STATUSES:
            return RerunReconciliationResult(
                status=target_status,
                target_run_id=request.target_run_id,
                outputs=outputs,
            )

        if target_status != "completed":
            return RerunReconciliationResult(
                status="failed",
                target_run_id=request.target_run_id,
                outputs=outputs,
                verification={
                    "passed": False,
                    "checks": {"child_terminal_status": target_status},
                },
                error={
                    "type": "ChildRunFailed",
                    "status": target_status,
                },
            )

        source_root = _resolve_run_root(str(self.project_root), request.source_run_id)
        source_inputs = read_run_inputs(source_root)
        target_inputs = read_run_inputs(target_root)
        target_form = dict(target_inputs.get("form") or {})
        source_form = dict(source_inputs.get("form") or {})
        checks = {
            "child_terminal_status": target_status == "completed",
            "rerun_of": target_inputs.get("rerun_of") == request.source_run_id,
            "from_node": target_inputs.get("from_node") == request.from_node,
            "override_hash": target_inputs.get("override_hash")
            == override_hash(request.op_overrides),
            "workbench_context": target_inputs.get("workbench_context")
            == request.workbench_context,
        }
        changed_fields = sorted(
            key for key in request.op_overrides if source_form.get(key) != target_form.get(key)
        )
        verification = {
            "passed": all(checks.values()),
            "checks": checks,
            "changed_fields": changed_fields,
        }
        diff_ref = {
            "kind": "input_diff.v1",
            "source_run_id": request.source_run_id,
            "target_run_id": request.target_run_id,
            "changed_fields": changed_fields,
        }
        if not verification["passed"]:
            return RerunReconciliationResult(
                status="failed",
                target_run_id=request.target_run_id,
                outputs=outputs,
                diff_ref=diff_ref,
                verification=verification,
                error={"type": "VerificationFailed"},
            )
        return RerunReconciliationResult(
            status="completed",
            target_run_id=request.target_run_id,
            outputs=outputs,
            diff_ref=diff_ref,
            verification=verification,
        )

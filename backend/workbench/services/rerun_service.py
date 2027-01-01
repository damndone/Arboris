"""Request-independent preparation and submission for model reruns."""

from __future__ import annotations

from contextlib import contextmanager
import json
import os
import re
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from functools import cached_property
from pathlib import Path
from typing import Any, Callable

from pydantic import ValidationError

from ..api_errors import WorkbenchAPIError
from ..artifact_index import locked_owner_index
from ..artifacts import write_json
from ..canonical import sha256_canonical
from .pinned_run_directory import PinnedRunError, _open_project_run, _workflow_metadata, valid_project_run_id
from ..events import get_event_manager
from ..domain import RERUN_PARENT_STATUSES, TERMINAL_RUN_STATUSES
from ..graph_model import NodeKind, Stage
from ..graph_store import GraphStore
from ..lineage.op_contract import (
    OpOverrideError,
    RerunCatalog,
    resolve_operation_contract,
    resolve_overrides_target,
    validate_overrides,
)
from ..lineage.manual_patch_validation import ManualRerunPatch, validate_manual_patch
from ..lineage.node_write_validation import (
    NodeWriteOperationRequestV1,
    validate_rerun_operation_target,
)
from ..lineage.run_inputs import fit_contract_fields, redact_form
from ..research_contracts import same_request
from .effect_evidence import SensitivityEvidenceError, recorded_sensitivity
from .server_run_artifacts import read_saved_run_inputs as read_run_inputs
from ..lineage.upload_store import verify_upload
from ..model_options import ModelOptionsError
from ..repository.run_repository import _resolve_run_root
from .run_lifecycle import read_run_manifest, reconcile_run
from .run_service import (
    RerunDeclarationError,
    _submit_run,
    RunSubmission, prepare_rerun,
    reject_invalid_rerun_declarations,
)


@dataclass(frozen=True)
class RerunSource:
    """One proposal or submission. Execution always reopens and verifies its source."""

    project_root: Path | str
    run_id: str

    @cached_property
    def root(self):
        root = _resolve_run_root(str(self.project_root), self.run_id)
        if root != Path(self.project_root).resolve() / "runs" / self.run_id or not valid_project_run_id(self.run_id):
            raise WorkbenchAPIError(409, "INVALID_PATH", "Invalid run identity.")
        return root

    @cached_property
    def manifest(self):
        return read_run_manifest(self.root)

    @cached_property
    def graph(self):
        return GraphStore(runs_root=self.root.parent).read(self.run_id)

    @cached_property
    def inputs(self):
        return _saved_inputs(self.root)

    @cached_property
    def catalog(self):
        return RerunCatalog()

    @cached_property
    def _stage_contracts(self):
        return {}

    def cluster_review(self, patch):
        """Select the review path and inherited column from the source family."""
        from ..contracts.model.family import MODEL_FAMILY_CONTRACTS

        form = self.inputs["form"]
        model = form.get("model_type")
        owner = MODEL_FAMILY_CONTRACTS.get(model)
        options = patch.get("model_options")
        if (owner and not owner.clustered_rerun) or (owner is None and options):
            return False, None
        if options and not isinstance(options, dict):
            raise ValueError("Use an object for model options.")
        if options and owner.request_covariance:
            if owner.request_covariance(patch.get("covariance", ""), options) != "clustered":
                raise ValueError("The reviewed covariance differs from the model options.")
        return True, form.get("entity_col")

    def contract(self, node):
        stage = node.stage.value if node.stage is not None else None
        if stage not in self._stage_contracts:
            self._stage_contracts[stage] = resolve_operation_contract(
                stage=stage, manifest=self.manifest, catalog=self.catalog,
            )
        return self._stage_contracts[stage]


def editable_rerun_nodes(project_root: Path | str, run_id: str, source=None) -> list[str]:
    source = source or RerunSource(project_root, run_id)
    return sorted(key for key, node in source.graph.nodes.items() if source.contract(node) is not None)


_DATA_RECORD_STAGES = (Stage.CLEAN, Stage.SOURCE)


def data_record_node(project_root: Path | str, run_id: str, source=None) -> str | None:
    """The cleaned or raw dataset only if its saved form reproduces the pipeline mode."""
    source = source or RerunSource(project_root, run_id)
    manifest = source.manifest
    try:
        inputs = source.inputs
    except (OSError, ValueError):
        return None
    form = inputs.get("form") if isinstance(inputs, dict) else None
    if not isinstance(form, dict) or form.get("mode", "auto") != manifest.get("mode"):
        return None
    graph = source.graph
    for stage in _DATA_RECORD_STAGES:
        nodes = sorted(node_id for node_id, node in graph.nodes.items()
                       if node.kind == NodeKind.DATASET_STAGE and node.stage == stage)
        if nodes:
            return nodes[0]
    return None


def metadata_record_nodes(project_root: Path | str, run_id: str, source=None) -> list[str]:
    source = source or RerunSource(project_root, run_id)
    nodes = editable_rerun_nodes(project_root, run_id, source)
    if nodes:
        return nodes
    data_node = data_record_node(project_root, run_id, source)
    return [data_node] if data_node is not None else []


def run_record_node(project_root: Path | str, run_id: str) -> str | None:
    """Record a whole-run edit on its first model or the reproducible dataset."""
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
    operation_target: NodeWriteOperationRequestV1 | None = None


@dataclass(frozen=True)
class _PreparedRerun:
    request: RerunSubmissionRequest
    inputs: dict
    submission: RunSubmission
    upload_path: Path

    def arguments(self):
        request = self.request
        return dict(form=self.submission, registered_upload=self.upload_path,
                    upload_filename=self.inputs["upload"].get("filename") or "upload.csv",
                    rerun_of=request.source_run_id, from_node=request.from_node, rerun_reason=request.rerun_reason,
                    op_overrides=request.op_overrides, rerun_from=request.rerun_from,
                    workbench_context=request.workbench_context)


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
    rerun_reason: str | None = None
    rerun_from: dict[str, Any] | None = None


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
    summary = inputs.get("contract_summary")
    if isinstance(summary, dict) and summary.get("covariance_explicit") is False:
        evidence["implicit_covariance"] = [summary.get("model_type"), summary.get("covariance")]
    if VERSIONS_KEY in inputs:
        evidence[VERSIONS_KEY] = inputs[VERSIONS_KEY]
    if "recorded_sensitivity" in inputs:
        evidence["recorded_sensitivity"] = inputs["recorded_sensitivity"]
    return sha256_canonical(evidence)


def saved_rerun_inputs(project_root: Path, run_id: str) -> dict[str, Any]:
    """Read the submitted form and the version receipts of its source models."""
    return _saved_inputs(_resolve_run_root(str(project_root), run_id))


def _saved_inputs(run_root):
    from ..contracts.model.result_versions import VERSIONS_KEY
    from ..contracts.model.linear_mixed_effects import LMM_MODEL_TYPE

    inputs = read_run_inputs(run_root)
    if inputs == {}:
        raise FileNotFoundError("Missing run inputs")
    if (not isinstance(inputs, dict) or not isinstance(inputs.get("form"), dict)
            or inputs.get("upload") is not None and not isinstance(inputs["upload"], dict)):
        raise ValueError("Saved rerun inputs have an invalid form or upload record.")
    inputs.pop("recorded_sensitivity", None)
    if receipt := recorded_sensitivity(run_root, inputs):
        inputs["recorded_sensitivity"] = receipt
    if inputs["form"].get("model_type") == LMM_MODEL_TYPE:
        from .lmm_result_adapter import read_lmm_public_results

        receipts = {model["model_id"]: model["payload"][VERSIONS_KEY] for model in read_lmm_public_results(run_root)
                    if VERSIONS_KEY in model["payload"]}
        if receipts:
            return {**inputs, VERSIONS_KEY: receipts}
    return inputs


def saved_rerun_input_fingerprint(project_root: Path, run_id: str) -> str:
    """Fingerprint the registered inputs needed for a rerun of an existing run."""
    return rerun_input_fingerprint(saved_rerun_inputs(project_root, run_id))


def require_reviewed_input(project, proposal):
    from ..repository.proposals import ProposalStaleError

    fingerprint = proposal.preconditions.get("rerun_input_fingerprint")
    if not fingerprint and not proposal.preconditions.get("analysis_loop"):
        return
    try:
        inputs = saved_rerun_inputs(project, proposal.target["run_id"])
        if not fingerprint or rerun_input_fingerprint(inputs) != fingerprint:
            raise ProposalStaleError("Review the current run inputs before confirming this rerun.")
        verify_upload(project, inputs["upload"]["sha256"])
    except (KeyError, OSError, TypeError, ValueError, WorkbenchAPIError) as exc:
        raise ProposalStaleError("Restore and review the registered rerun inputs.") from exc


def _submission_node(source: RerunSource, request: RerunSubmissionRequest):
    target, context = request.operation_target, request.workbench_context
    if context is not None:
        if target is not None:
            raise RerunServiceError("invalid_operation_target", "Use one rerun target.")
        target = _workbench_target(request, context)
    if target is None:
        return source.graph.nodes.get(request.from_node)
    if target.owner_run_id != request.source_run_id or target.op_node_id != request.from_node:
        raise RerunServiceError("context_mismatch", "context_mismatch: rerun target")
    try:
        return validate_rerun_operation_target(source.root.parent, target)
    except ValueError as exc:
        raise RerunServiceError(str(exc).split(":", 1)[0], str(exc)) from exc


def _workbench_target(request, context):
    if not isinstance(context, dict):
        raise RerunServiceError(
            "invalid_workbench_context",
            "workbench_context must be an object.",
        )

    for key, expected in (("source_run_id", request.source_run_id), ("source_node_ref", request.from_node),
                            ("rerun_input_fingerprint", request.rerun_input_fingerprint)):
        if key in context and context[key] != expected:
            raise RerunServiceError("context_mismatch", f"context_mismatch: {key}")
    if context.get("confirmed_payload_hash") and not request.rerun_input_fingerprint:
        raise RerunServiceError("stale_rerun_inputs", "Review the original inputs before dispatching this saved plan.")
    missing = [field for field in _CANONICAL_CONTEXT_FIELDS if not context.get(field)]
    if missing:
        raise RerunServiceError(
            "invalid_workbench_context",
            "workbench_context missing canonical fields: " + ", ".join(missing),
        )
    try:
        return NodeWriteOperationRequestV1(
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


def _require_data_record_edit(source: RerunSource, request: RerunSubmissionRequest) -> None:
    """Admit a rerun from a node without a model contract only as a metadata edit from the run's data record node."""

    if not request.metadata_edit or request.from_node not in metadata_record_nodes(
        source.project_root, request.source_run_id, source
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


def _review_checks(submission, original, request, child):
    upload = original["upload"]
    expected = submission.record(upload["sha256"], upload.get("filename") or "upload.csv", request.source_run_id,
                                 request.from_node, request.rerun_reason or child["rerun_reason"], request.op_overrides)
    return {key: key in child and same_request(child[key], value) for key, value in redact_form(expected).items()}


def _fit_matches(root, inputs, submission):
    from ..contracts.model.family import MODEL_FAMILY_CONTRACTS
    from ..contracts.model.result_versions import VERSIONS_KEY
    from .results_service import read_verified_model_results

    confirmed = submission.evidence["confirmed_payload"]
    if submission.form.get("mode") != "import":
        results = read_verified_model_results(root, include_sample_rows=False)
        pin = submission.evidence.get("rerun_inputs", {}).get("source_fit_versions")
        if pin:
            key = inputs["from_node"].removeprefix("model:")
            if not same_request(inputs[VERSIONS_KEY][key], pin) or not any(
                result.get("model_id") == key and all(same_request(result.get(k), v) for k, v in pin.items())
                for result in results
            ):
                return False
        for result in results:
            if "source_packet_digest" in result:
                from .lmm_result_adapter import read_lmm_completion_product

                return read_lmm_completion_product(root, result["artifact_id"]) is not None
            owner = MODEL_FAMILY_CONTRACTS.get(result.get("model"))
            if owner and owner.request_contract_version and result.get("model_id") in owner.expected_artifacts:
                fields = fit_contract_fields(result, confirmed)
                return (bool(result.registered_sha256) and confirmed["model_type"] in (owner.family, "auto")
                        and confirmed["covariance"] == result.get("covariance_wire")
                        and all(same_request(inputs.get(k), v) for k, v in redact_form(fields).items()))
    return "contract_metadata" not in inputs and (
        same_request(inputs["executed_payload"], redact_form(confirmed))
        if "executed_payload" in inputs else not confirmed.get("model_options_binding")
    )


def _previous_patch(parent, entry, payload, prepared, response_for):
    if entry["payload"] != payload:
        raise RerunServiceError("patch_conflict", "PATCH_ID_CONFLICT")
    response = entry["response"]
    child = response["run_id"]
    if not valid_project_run_id(child) or child == parent.name:
        raise ValueError
    with _open_project_run(parent.parent / child) as pinned:
        inputs = _workflow_metadata(pinned, ("run_inputs.json",))
        manifest = _workflow_metadata(pinned, ("run_manifest.json",))
    request = prepared.request
    original_id = inputs["rerun_from"]["rerun_request_id"]
    validated_at = response["accepted_context"]["validated_at"]
    if not isinstance(original_id, str) or datetime.fromisoformat(validated_at).tzinfo is None:
        raise ValueError
    origin = dict(request.rerun_from, rerun_request_id=original_id)
    expected = response_for(child, previous_origin=origin, validated_at=validated_at)
    if (response != expected or manifest["run_id"] != child or inputs["rerun_of"] != parent.name
            or inputs["from_node"] != request.from_node or inputs["rerun_from"] != origin
            or not all(_review_checks(prepared.submission, prepared.inputs, request, inputs).values())):
        raise ValueError
    return response


@contextmanager
def _patch_receipt(parent, patch, prepared, response_for):
    """Hold the parent lock from receipt lookup through durable publication before dispatch."""
    name = "manual_patch_idempotency.json"
    payload = json.dumps(patch.model_dump(), sort_keys=True, separators=(",", ":"))
    with _open_project_run(parent) as pinned, locked_owner_index(pinned._require_open()):
        try:
            try:
                os.stat(name, dir_fd=pinned._require_open(), follow_symlinks=False)
            except FileNotFoundError:
                patches = {}
            else:
                patches = _workflow_metadata(pinned, (name,))["patches"]
                if not isinstance(patches, dict):
                    raise ValueError
            previous = None
            if patch.patch_id in patches:
                previous = _previous_patch(parent, patches[patch.patch_id], payload, prepared, response_for)
        except (PinnedRunError, TypeError, KeyError, ValueError, OSError) as exc:
            raise RerunServiceError("patch_conflict", "PATCH_RECEIPT_INVALID") from exc

        def save(child):
            if not os.path.samestat(parent.lstat(), os.fstat(pinned._require_open())):
                raise RerunServiceError("patch_conflict", "PATCH_PARENT_CHANGED")
            patches[patch.patch_id] = {"payload": payload, "response": response_for(child)}
            write_json(parent / name, {"patches": patches})

        yield previous, save


class RerunService:
    """Prepare and submit a rerun without depending on FastAPI request types."""

    def __init__(self, project_root: Path | str) -> None:
        self.project_root = Path(project_root).resolve()

    def submit(self, request: RerunSubmissionRequest) -> RerunSubmissionResult:
        return self._dispatch(self._prepare(request))

    def submit_patch(self, request: RerunSubmissionRequest, patch: ManualRerunPatch, response_for) -> dict:
        target = request.operation_target
        if request.op_overrides or request.before_dispatch or request.metadata_edit:
            raise RerunServiceError("invalid_overrides", "MANUAL_PATCH_WITH_OP_OVERRIDES")
        if not target or patch.source_context_fingerprint != target.context_fingerprint:
            raise RerunServiceError("patch_conflict", "SOURCE_CONTEXT_MISMATCH")
        if (not patch.patch_id.strip() or not request.rerun_from
                or request.rerun_from.get("patch_id") != patch.patch_id
                or any(getattr(target, k) != v for k, v in patch.target.model_dump().items())):
            raise RerunServiceError("patch_conflict", "PATCH_TARGET_MISMATCH")
        prepared = self._prepare(request, patch)
        parent = self.project_root / "runs" / request.source_run_id
        with _patch_receipt(parent, patch, prepared, response_for) as (previous, save):
            if previous is not None:
                return previous
            bound = replace(prepared.request, before_dispatch=save)
            return response_for(self._dispatch(replace(prepared, request=bound)).run_id)

    def review(self, request: RerunSubmissionRequest, source: RerunSource) -> str:
        """Check a proposal against the execution contract without reserving a slot or creating a run."""
        if source.run_id != request.source_run_id or Path(source.project_root).resolve() != self.project_root:
            raise RerunServiceError("context_mismatch", "The source changed during rerun review.")
        prepared = (self._prepare(request, source=source, reviewing=True) if request.from_node
                    else self._merge(request, self._inputs(source, request)))
        return rerun_input_fingerprint(prepared.inputs)

    def prepare_draft(self, request, draft, *, reviewing):
        return self._prepare(request, draft=draft, reviewing=reviewing).arguments()

    def _prepare(self, request, patch=None, *, source=None, draft=None, reviewing=False) -> _PreparedRerun:
        source = source or RerunSource(self.project_root, request.source_run_id)
        manifest = source.manifest
        if manifest.get("status") not in RERUN_PARENT_STATUSES:
            raise RerunServiceError(
                "parent_not_terminal",
                f"Parent run not terminal (status={manifest.get('status')}).",
            )

        node = _submission_node(source, request)
        if node is None:
            raise RerunServiceError(
                "unknown_from_node",
                f"from_node not in run graph: {request.from_node}",
            )
        contract = source.contract(node)
        if contract is None:
            if draft is not None:
                raise RerunServiceError("stale_draft", "The source model is no longer editable.")
            _require_data_record_edit(source, request)
        inputs = self._inputs(source, request)
        if draft is not None:
            from .draft_materialization import checked_draft_contract

            contract = checked_draft_contract(draft, contract, inputs)
        if patch is not None:
            from .draft_materialization import saved_schema_values

            schema = saved_schema_values(contract.editable_schema, inputs["form"])
            overrides = validate_manual_patch(
                patch=patch, editable_schema=schema, editable_schema_version="run_inputs",
                current_values={field["key"]: field.get("value") for field in schema if field.get("key")},
            )
            request = replace(request, op_overrides=overrides)
        if contract is not None:
            try:
                target = resolve_overrides_target(contract, request.op_overrides, catalog=source.catalog)
                if patch is None or target is not contract:
                    validate_overrides(target, request.op_overrides)
            except OpOverrideError as exc:
                raise RerunServiceError("invalid_overrides", str(exc)) from exc
        return self._merge(request, inputs, reviewing=reviewing)

    @staticmethod
    def _inputs(source, request):
        try:
            inputs = source.inputs
        except (FileNotFoundError, OSError) as exc:
            raise RerunServiceError(
                "missing_run_inputs",
                "Parent run has no run_inputs.json (not rerunnable).",
            ) from exc
        except SensitivityEvidenceError as exc:
            raise RerunServiceError("invalid_run_inputs", str(exc)) from exc
        except (TypeError, ValueError) as exc:
            raise RerunServiceError("invalid_run_inputs", "The saved rerun inputs are invalid.") from exc
        if request.rerun_input_fingerprint is not None:
            try:
                current_fingerprint = rerun_input_fingerprint(inputs)
            except (TypeError, ValueError) as exc:
                raise RerunServiceError("stale_rerun_inputs", "The saved rerun inputs became invalid.") from exc
            if current_fingerprint != request.rerun_input_fingerprint:
                raise RerunServiceError("stale_rerun_inputs", "The saved rerun form or upload changed after proposal admission.")
        return inputs

    def _merge(self, request, inputs, *, reviewing=True):
        parent_sha = (inputs.get("upload") or {}).get("sha256")
        if not parent_sha:
            raise RerunServiceError(
                "missing_upload_sha256",
                "Parent run_inputs.json has no upload sha256.",
            )
        try:
            upload_path = verify_upload(self.project_root, parent_sha)
        except (OSError, ValueError) as exc:
            raise RerunServiceError("unusable_parent_upload", str(exc)) from exc

        try:
            reject_invalid_rerun_declarations(
                inputs["form"],
                request.op_overrides,
                upload_path,
                str((inputs.get("upload") or {}).get("filename") or ""),
                metadata_edit=request.metadata_edit,
            )
            submission = prepare_rerun(inputs, request, reviewing=reviewing)
        except (RerunDeclarationError, ModelOptionsError) as exc:
            raise RerunServiceError(exc.code, str(exc)) from exc
        return _PreparedRerun(request, inputs, submission, upload_path)

    def _dispatch(self, prepared):
        request = prepared.request
        events = get_event_manager()
        if not events.try_acquire_slot():
            raise RerunBusyError()
        child_id: str | None = None
        try:
            result = _submit_run(
                self.project_root,
                **prepared.arguments(),
                started_at=datetime.now(timezone.utc).isoformat(),
                before_dispatch=request.before_dispatch,
            )
            child_id = result["run_id"]
            return RerunSubmissionResult(run_id=child_id, status=result["status"])
        except ModelOptionsError as exc:
            events.release_slot(child_id)
            raise RerunServiceError(exc.code, str(exc)) from exc
        except BaseException:
            events.release_slot(child_id)
            raise

    def reconcile_submission(
        self,
        request: RerunReconciliationRequest,
    ) -> RerunReconciliationResult:
        """Observe a child run and verify immutable rerun provenance deterministically."""

        try:
            source = RerunSource(self.project_root, request.target_run_id)
            target_root = source.root
            target_manifest = reconcile_run(target_root, source.manifest)
        except WorkbenchAPIError as exc:
            mismatch = exc.status_code == 409
            return RerunReconciliationResult(
                status="failed",
                target_run_id=request.target_run_id,
                outputs={
                    "target_run_id": request.target_run_id,
                    "status": "mismatched" if mismatch else "missing",
                },
                verification={
                    "passed": False,
                    "checks": {"child_identity" if mismatch else "child_run_present": False},
                },
                error={
                    "type": "ChildRunMismatch" if mismatch else "ChildRunMissing",
                    "target_run_id": request.target_run_id,
                },
            )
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

        checks = {"child_terminal_status": True, "child_identity": target_manifest.get("run_id") == request.target_run_id}
        changed_fields = []
        try:
            original = saved_rerun_inputs(self.project_root, request.source_run_id)
            child = read_run_inputs(target_root)
            context = request.workbench_context
            fingerprint = context.get("rerun_input_fingerprint")
            checks["source"] = (fingerprint == rerun_input_fingerprint(original) if fingerprint
                                else not context.get("confirmed_payload_hash"))
            checks["workbench_context"] = same_request(child["workbench_context"], context)
            if request.rerun_reason is not None:
                checks["rerun_from"] = same_request(child.get("rerun_from"), request.rerun_from)
                checks["source_lineage"] = same_request(child.get("source_lineage"), {
                    "source_run_id": request.source_run_id, "from_node": request.from_node, "rerun_from": request.rerun_from,
                })
            submission = prepare_rerun(original, request)
            checks.update(_review_checks(submission, original, request, child))
            checks["executed"] = all(checks.values()) and _fit_matches(target_root, child, submission)
            changed_fields = sorted(k for k in request.op_overrides if original["form"].get(k) != child["form"].get(k))
        except (AttributeError, KeyError, OSError, TypeError, ValueError, WorkbenchAPIError, PinnedRunError):
            checks["valid_inputs"] = False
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

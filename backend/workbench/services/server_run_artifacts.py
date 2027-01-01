"""Verified reads of server-owned run artifacts for consumer services.

The Agent layer may request a bounded artifact projection, but it must not
read compiler-owned run sources directly.  Keeping manifest parsing and file
fingerprint checks here gives every server-owned consumer one fail-closed
filesystem boundary.
"""

from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import re
import stat
from typing import Any, Mapping

from ..api_errors import WorkbenchAPIError
from ..artifacts import register_artifact, sha256_file
from ..repository.run_repository import validate_artifacts_index
from .pinned_run_directory import (
    PinnedRunError, _INDEX_PART, _RUN_INPUTS_PARTS, _close, _identity, _open_project_run, _parse_json_object,
    _raise, _validate_part, _workflow_metadata,
)


class ServerOwnedArtifactManifestError(ValueError):
    """A server-owned artifact manifest cannot be trusted for completion."""

    def __init__(self, message: str, *, run_id: str | None = None, **details: Any) -> None:
        super().__init__(message)
        self.details = dict(details)
        if run_id is not None:
            self.details["run_id"] = run_id


def read_server_owned_run_artifacts(
    project_root: Path,
    run_id: str | None,
    *,
    required: bool = False,
) -> list[dict[str, Any]]:
    """Read run records, verifying every referenced file when required.

    Non-required reads preserve the ambient-artifact behavior used by legacy
    Notebook paths: unavailable or malformed indexes produce no ambient
    records.  Server-owned completion passes ``required=True`` and therefore
    refuses missing indexes, malformed records, path escapes, missing files,
    and changed fingerprints.
    """

    return _owned_artifacts(project_root, run_id, required=required, terminal=False)[1]


def read_terminal_run_artifacts(project_root, run_id):
    """Read the completion status, index and checked artifacts from one pinned run."""
    return _owned_artifacts(project_root, run_id, required=True, terminal=True)


def _owned_artifacts(project_root, run_id, *, required, terminal):
    try:
        if not isinstance(run_id, str) or Path(run_id).name != run_id or run_id in {"", ".", ".."}:
            raise ServerOwnedArtifactManifestError("Expected one run identifier.", run_id=run_id)
        run_root = project_root / "runs" / run_id
        with _open_project_run(run_root) as pinned:
            status = None
            if terminal:
                path = run_root / "run_manifest.json"
                stamp = _identity(path.lstat())
                manifest = _workflow_metadata(pinned, (path.name,))
                status = manifest.get("status")
                if manifest.get("run_id") not in (None, run_id):
                    raise ServerOwnedArtifactManifestError("Run manifest identity changed.", run_id=run_id)
                if status not in {"completed", "failed"}:
                    raise ServerOwnedArtifactManifestError(
                        "server-owned completion requires a terminal run status", run_id=run_id, status=status)
            generation = _identity((run_root / _INDEX_PART).lstat())
            records = _run_index(pinned, detached=True).get("artifacts")
            if not isinstance(records, list):
                raise ValueError("Expected an artifact list.")
            if not required:
                return status, [item for item in records if isinstance(item, dict)]
            if not _current_index(run_root, generation, pinned):
                raise ValueError("The run index changed.")
            _verify_records(run_root, records, pinned)
            if not _current_index(run_root, generation, pinned):
                raise ValueError("The run index changed.")
            if terminal and stamp != _identity(path.lstat()):
                raise ServerOwnedArtifactManifestError("The terminal run status changed.", run_id=run_id)
            return status, records
    except (AttributeError, OSError, PinnedRunError, TypeError, ValueError, WorkbenchAPIError) as exc:
        if not required:
            return None, []
        if isinstance(exc, ServerOwnedArtifactManifestError):
            raise
        raise ServerOwnedArtifactManifestError(
            "server-owned completion run artifact manifest is unreadable", run_id=run_id,
        ) from exc


def _verify_records(run_root, records, pinned):
    ids, paths = set(), set()
    for item in records:
        if not isinstance(item, dict):
            raise ServerOwnedArtifactManifestError("Non-object artifact record.", run_id=run_root.name)
        key, relative = item.get("artifact_id"), item.get("path")
        if (not isinstance(key, str) or not key or key in ids
                or not isinstance(relative, str) or not relative or relative in paths):
            raise ServerOwnedArtifactManifestError(
                "Missing or duplicated artifact identity or path.", run_id=run_root.name, artifact_id=key,
            )
        ids.add(key)
        paths.add(relative)
        digest, _ = pinned._file_digest(tuple(relative.split("/")), run_root / relative)
        if digest != item.get("sha256"):
            raise ServerOwnedArtifactManifestError(
                "server-owned completion artifact fingerprint changed", run_id=run_root.name, artifact_id=key,
            )


def register_server_owned_run_artifact(
    project_root: Path,
    run_id: str,
    *,
    artifact_id: str,
    artifact_path: Path,
    artifact_type: str,
    step: str,
    inputs: list[str],
) -> dict[str, Any]:
    """Register one server-produced artifact without exposing the run index to Agent code."""

    run_root = project_root / "runs" / run_id
    resolved_run_root = run_root.resolve()
    resolved_artifact = artifact_path.resolve()
    try:
        relative_path = resolved_artifact.relative_to(resolved_run_root).as_posix()
    except ValueError as exc:
        raise ServerOwnedArtifactManifestError(
            "server-owned artifact escapes the run root",
            run_id=run_id,
            artifact_id=artifact_id,
        ) from exc
    if not resolved_artifact.is_file():
        raise ServerOwnedArtifactManifestError(
            "server-owned artifact file is missing",
            run_id=run_id,
            artifact_id=artifact_id,
        )

    records = read_server_owned_run_artifacts(project_root, run_id, required=True)
    existing = [item for item in records if item.get("artifact_id") == artifact_id]
    if len(existing) > 1:
        raise ServerOwnedArtifactManifestError(
            "server-owned artifact identity is duplicated",
            run_id=run_id,
            artifact_id=artifact_id,
        )
    expected = {
        "artifact_id": artifact_id,
        "artifact_type": artifact_type,
        "path": relative_path,
        "step": step,
        "sha256": sha256_file(resolved_artifact),
        "inputs": list(inputs),
    }
    if existing:
        record = existing[0]
        if any(record.get(key) != value for key, value in expected.items()):
            raise ServerOwnedArtifactManifestError(
                "server-owned artifact identity is inconsistent",
                run_id=run_id,
                artifact_id=artifact_id,
            )
        return record
    return register_artifact(
        run_root,
        artifact_id,
        resolved_artifact,
        artifact_type,
        step,
        inputs,
    ).to_dict()


def _run_index(pinned, *, detached=False):
    index = _workflow_metadata(pinned, (_INDEX_PART,), detached=detached)
    try:
        return validate_artifacts_index(index)
    except WorkbenchAPIError as exc:
        raise PinnedRunError("PINNED_RUN_INDEX_INVALID") from exc


def read_workflow_index(run_root):
    """Retain malformed entries for explicit workflow errors and never follow aliases."""
    path = run_root / _INDEX_PART
    if not path.exists() and not path.is_symlink():
        return {"artifacts": []}
    with _open_project_run(run_root) as pinned:
        return _run_index(pinned, detached=True)


def _artifact_records(pinned):
    return _index_entries(_run_index(pinned, detached=True))


def _index_entries(index):
    entries = index.get("artifacts")
    if not isinstance(entries, list):
        _raise("PINNED_RUN_INDEX_INVALID")
    return [entry for entry in entries if isinstance(entry, dict)]


def indexed_records(records):
    """Keep ambiguous IDs visible, and never choose between two owners of one path."""
    entries, owners = {}, {}
    for record in records:
        if not isinstance(record, Mapping):
            continue
        key, path = record.get("artifact_id"), record.get("path")
        unique = isinstance(key, str) and bool(key) and key not in entries
        if isinstance(path, str) and path:
            if path in owners:
                other = owners[path]
                if isinstance(other, str) and other:
                    entries[other] = None
                unique = False
            else:
                owners[path] = key
        if isinstance(key, str) and key:
            entries[key] = record if unique else None
    return entries


def registered_records(run_root: Path) -> list[dict[str, Any]]:
    """Read metadata for discovery only. Access to result bytes requires another check."""
    try:
        with _open_project_run(run_root) as pinned:
            return _artifact_records(pinned)
    except (PinnedRunError, OSError, ValueError, RecursionError):
        return []


def _present(fd, name):
    try:
        os.stat(name, dir_fd=fd, follow_symlinks=False)
        return True
    except FileNotFoundError:
        return False


def _json_files(pinned, *directories):
    parent = pinned._require_open()
    opened = []
    try:
        for name in directories:
            if not _present(parent, name):
                return []
            parent = pinned._open_child(parent, name, directory=True)
            opened.append(parent)
        return sorted(name for name in os.listdir(parent) if name.endswith(".json"))
    finally:
        for fd in reversed(opened):
            _close(fd)


def _digest_counts(records):
    return Counter((item["artifact_type"], item["sha256"]) for item in records
                   if isinstance(item.get("sha256"), str) and isinstance(item.get("artifact_type"), str))


def read_model_sources(run_root: Path, *, include_sample_rows: bool, for_evidence: bool):
    """Bind each legacy JSON model to its own index slot before returning any coefficients."""
    with _open_project_run(run_root) as pinned:
        try:
            records = _artifact_records(pinned) if _present(pinned._require_open(), _INDEX_PART) else []
        except PinnedRunError:
            _raise("ARTIFACT_INDEX_INVALID")
        ids = Counter(item["artifact_id"] for item in records if isinstance(item.get("artifact_id"), str))
        paths = Counter(item["path"] for item in records if isinstance(item.get("path"), str))
        by_path = {item["path"]: item for item in records if isinstance(item.get("path"), str)}
        digests = _digest_counts(records) if for_evidence else None
        versioned = any(item.get("artifact_type") == "model_result_packet" for item in records)
        results = []
        seen = set()
        names = _json_files(pinned, "model_results")
        if for_evidence:
            registered = {path for path, record in by_path.items() if path.startswith("model_results/")
                          and path.endswith(".json") and record.get("artifact_type") == "model_result"}
            if registered.difference("model_results/" + name for name in names):
                _raise("MODEL_RESULT_SOURCE_MISSING")
        for name in names:
            path = "model_results/" + name
            entry = by_path.get(path)
            if entry is not None and paths[path] == 1 and entry.get("artifact_type") in {"model_checks", "model_diagnostic"}:
                continue
            raw = pinned._read_regular_snapshot(("model_results", name), 512 * 1024 * 1024)
            digest = hashlib.sha256(raw).hexdigest() if entry is not None and for_evidence else None
            if digest and (paths[path] != 1 or digest != entry.get("sha256")):
                _raise("MODEL_RESULT_SOURCE_CHANGED")
            data = _model_payload(raw, include_sample_rows=include_sample_rows)
            del raw
            if not isinstance(data.get("coefficients"), dict):
                continue
            key = data.get("model_id")
            if not isinstance(key, str) or not key or key in seen:
                _raise("MODEL_RESULT_ID_AMBIGUOUS")
            if data.get("run_id", run_root.name) != run_root.name:
                _raise("MODEL_RESULT_RUN_MISMATCH")
            if entry is not None or ids[key]:
                if (not entry or entry.get("artifact_id") != key or ids[key] != 1
                        or entry.get("artifact_type") not in {"model_result", "workflow_result"}):
                    _raise("MODEL_RESULT_REGISTRATION_INVALID")
            seen.add(key)
            if digest and digests[entry["artifact_type"], digest] != 1:
                _raise("MODEL_RESULT_ID_AMBIGUOUS")
            results.append((data, digest))
        return results, versioned


def _model_payload(raw, *, include_sample_rows):
    from ..artifacts import without_sample_rows

    return _parse_json_object(raw if include_sample_rows else without_sample_rows(raw.decode("utf-8")))


def _read_product_bytes(pinned, relative, digest, limit):
    raw = pinned._read_regular_snapshot(tuple(relative.split("/")), limit)
    if hashlib.sha256(raw).hexdigest() != digest:
        _raise("PINNED_RUN_SNAPSHOT_INVALID")
    return raw


def _read_product_json(pinned, relative, digest, limit):
    raw = _read_product_bytes(pinned, relative, digest, limit)
    return _parse_json_object(raw), len(raw)


def read_completed_draft(run_root: Path) -> dict[str, Any]:
    return _read_draft_execution(run_root, completed=True)


def _read_draft_execution(run_root: Path, *, completed: bool) -> dict[str, Any]:
    """Read the executed draft and the corresponding terminal status through the same run handle."""
    from ..lineage.pipeline_drafts import EXECUTED_DRAFT_FILENAME
    from ..domain import TERMINAL_RUN_STATUSES

    with _open_project_run(run_root) as pinned:
        manifest = pinned._read_json_snapshot(("run_manifest.json",), 16_000_000).value
        allowed = {"completed"} if completed else TERMINAL_RUN_STATUSES | {"running"}
        if manifest.get("status") not in allowed or manifest.get("run_id") != run_root.name:
            raise ValueError(f"The approved fit {run_root.name} did not complete in its owner run.")
        return pinned._read_json_snapshot((EXECUTED_DRAFT_FILENAME,), 16_000_000).value


def verify_draft_execution(store, draft_id, key, digest, mode, *, completed_run=None, previous=None):
    """Reuse a receipt only when the same owner run still contains the reviewed request."""
    from .pinned_run_directory import valid_project_run_id

    from ..lineage.pipeline_drafts import same_draft_origin

    receipt = store.get_dedupe(draft_id, key)
    name = store.dedupe_path(draft_id, key).name
    if receipt is None and completed_run is None:
        if previous and previous.get("executed_draft_hash") == digest:
            run = previous["executed_run_id"]
            if not valid_project_run_id(run):
                raise ValueError("Invalid previous draft execution.")
            saved = _read_draft_execution(store.root / "runs" / run, completed=False)
            if (saved.get("receipt", name) == name or saved.get("source_draft_id") != draft_id
                    or saved.get("executed_draft_hash") != digest):
                raise ValueError("A previous execution lost its receipt.")
        return None
    if (not receipt or receipt.executed_draft_hash != digest or not valid_project_run_id(receipt.run_id)
            or completed_run is not None and receipt.run_id != completed_run):
        raise ValueError("The approved fit has no matching execution record.")
    run = receipt.run_id
    saved = _read_draft_execution(store.root / "runs" / run, completed=completed_run is not None)
    require_draft_snapshot(saved, run, name, draft_id, digest, mode)
    if previous and not same_draft_origin(saved["draft"], previous):
        raise ValueError("The executed draft belongs to a different source.")
    return run


def require_draft_snapshot(saved, run, name, draft_id, digest, mode):
    from ..lineage.pipeline_drafts import compute_executable_draft_hash

    legacy = "run_id" not in saved and "receipt" not in saved
    if (not legacy and (saved.get("run_id") != run or saved.get("receipt") != name)
            or saved.get("source_draft_id") != draft_id or saved.get("executed_draft_hash") != digest
            or saved["draft"].get("draft_id") != draft_id
            or saved["execution_request"].get("validated_draft_hash") != digest
            or saved["execution_request"].get("execution_mode") != mode
            or compute_executable_draft_hash(saved["draft"]) != digest):
        raise ValueError("The execution no longer matches its approved draft.")


def matches_step_receipt(state, artifact):
    from .workflow_runtime_parts.artifacts import POST_ESTIMATION_ARTIFACT_TYPES

    return (artifact is not None and (artifact.artifact_type not in POST_ESTIMATION_ARTIFACT_TYPES
            or state.get("product_sha256") is None or artifact.sha256 == state["product_sha256"]))


def _receipt_step(root, workflow, step_id):
    from ..contracts.common.errors import WorkflowExecutionError
    from .workflow_state import WorkflowStateStore

    try:
        store = WorkflowStateStore(root, workflow, create=False)
        state = store.current()
    except WorkflowExecutionError as exc:
        raise ExecutionReceiptError("Invalid execution record. Restore the original project.") from exc
    if state is None:
        return store, None
    step = state.steps.get(step_id) if isinstance(step_id, str) else None
    if not step:
        raise ExecutionReceiptError("Missing execution step. Restore the original project.")
    return store, step


@dataclass(frozen=True)
class _ExecutionReceipt:
    workflow: str
    step_id: str
    fingerprint: str
    product: str
    digest: str

    def current(self, root):
        _, step = _receipt_step(root, self.workflow, self.step_id)
        return bool(step and step.status == "completed" and step.fingerprint == self.fingerprint
                    and step.artifact_ids and step.artifact_ids[0] == self.product and step.product_sha256 == self.digest)


class ExecutionReceiptError(ValueError):
    def __init__(self, message, *, receipt=None):
        super().__init__(message)
        self.receipt = receipt
        self.original = None


def _require_execution_receipt(run_root, entry, payload, publishing_digest):
    from ..contracts.model.execution_profile import declares_fit_policy
    from ..contracts.model.result_versions import FIT_POLICY_KEY, recorded_fit_policy
    from .workflow_runtime_parts.artifacts import addressed_by_workflow, product_address

    source = payload.get("source")
    operation = entry.get("step")
    kind = entry["artifact_type"]
    versioned = False
    if isinstance(operation, str) and declares_fit_policy(operation):
        result = payload.get("result")
        analysis = result.get("result") if isinstance(result, dict) else None
        if not isinstance(analysis, dict):
            raise ExecutionReceiptError("Missing inference result. Check the original analysis.")
        version = recorded_fit_policy(analysis)
        if kind == "workflow_capability_result":
            requested = recorded_fit_policy(payload["request"]["options"])
            if (requested >= 7 or FIT_POLICY_KEY in analysis) and version != requested:
                raise ExecutionReceiptError("The result version differs from the reviewed settings. Check the original analysis.")
        versioned = version >= 7
    key = entry.get("artifact_id")
    addressed = addressed_by_workflow(key, kind)
    if not isinstance(source, dict) or not source.get("workflow_id"):
        if versioned or addressed:
            raise ExecutionReceiptError("Missing workflow identity. Restore the original project.")
        return
    workflow = _validate_part(source["workflow_id"])
    fingerprint = source.get("workflow_step_fingerprint")
    if addressed and (source.get("run_id") != run_root.name or not isinstance(fingerprint, str)
                      or entry.get("inputs") != [source.get("artifact_id")]):
        raise ExecutionReceiptError("Result and registered source differ. Restore the original project.")
    step_id = source.get("workflow_step_id")
    store, step = _receipt_step(run_root.parent.parent, workflow, step_id)
    matches = key == product_address(workflow, operation, fingerprint, kind)
    if addressed and not matches:
        from ..native_research import native_result_node_matches

        if step is not None or versioned or not native_result_node_matches(run_root, entry):
            raise ExecutionReceiptError("Result and registered workflow differ. Restore the original project.")
    if not versioned and (step is None or step.product_sha256 is None):
        return
    if step is None or step.fingerprint != fingerprint or not matches:
        raise ExecutionReceiptError(f"Result for {operation} belongs to another step. Check the original project.")
    if (publishing_digest and step.status == "running" and step.product_sha256 is None
            and publishing_digest == entry.get("sha256") and store.executing()):
        return
    if step.status != "completed" or not step.artifact_ids or step.artifact_ids[0] != key or not step.product_sha256:
        raise ExecutionReceiptError(f"Missing completed result for {operation}. Restore the original project.")
    receipt = _ExecutionReceipt(workflow, step_id, fingerprint, key, step.product_sha256)
    if receipt.digest != entry.get("sha256"):
        raise ExecutionReceiptError(f"Result for {operation} differs from its execution record. "
                                    "Restore the original project or repeat the analysis.", receipt=receipt)
    return receipt


def require_workflow_product(run_root, entry, payload, lookup=None, *, publishing_digest=None):
    """Verify the registered operation, input and both v1 digests on one decoded snapshot."""
    from ..research_contracts import workflow_fingerprint
    from .workflow_runtime_parts.artifacts import POST_ESTIMATION_ARTIFACT_TYPES

    kind = entry.get("artifact_type")
    if kind not in ("workflow_capability_result", "statistical_exploration"):
        if kind in POST_ESTIMATION_ARTIFACT_TYPES and isinstance(payload, dict):
            return _require_execution_receipt(run_root, entry, payload, publishing_digest)
        return
    lookup = lookup or indexed_records(registered_records(run_root)).get
    if kind == "statistical_exploration":
        from ..statistical_exploration_spec import SCHEMA_VERSION

        if not isinstance(payload, dict) or payload.get("schema_version") != SCHEMA_VERSION:
            raise ValueError("Invalid exploration schema")
        key, spec = payload.get("source_artifact_id"), payload.get("spec")
        parent = lookup(key) if isinstance(key, str) else None
        digest = payload.get("source_sha256")
        fingerprint = workflow_fingerprint({"source_sha": digest, "spec": spec}).removeprefix("sha256:")
        if (not parent or not isinstance(digest, str) or digest != parent.get("sha256")
                or entry.get("inputs") != [key] or entry.get("step") != kind
                or not isinstance(spec, dict) or not isinstance(payload.get("result"), dict)
                or payload.get("fingerprint") != fingerprint
                or entry.get("artifact_id") != f"{kind}_{fingerprint[:24]}"):
            raise ValueError("Exploration differs from its registered source or request")
        return
    if not isinstance(payload, dict) or payload.get("schema_version") != "workbench.workflow.capability/v1":
        raise ValueError("Invalid registered workflow capability schema")
    source, request, result = (payload.get(key) for key in ("source", "request", "result"))
    required = ("run_id", "artifact_id", "node_ref", "sha256", "operation_id", "workflow_id",
                "workflow_step_id", "workflow_step_fingerprint")
    if (not all(isinstance(part, dict) for part in (source, request, result))
            or not all(isinstance(source.get(k), str) and source[k] for k in required)
            or source["run_id"] != run_root.name or entry.get("inputs") != [source["artifact_id"]]
            or any(item.get("operation_id") != entry.get("step") for item in (source, request, result))):
        raise ValueError("Workflow capability does not match its registered origin")
    parent = lookup(source["artifact_id"])
    if not parent or not re.fullmatch("[0-9a-f]{64}", source["sha256"]) or source["sha256"] != parent.get("sha256"):
        raise ValueError("Workflow capability input is ambiguous or its digest changed")
    bindings = request.get("column_bindings")
    if (not isinstance(bindings, dict) or not isinstance(request.get("options"), dict)
            or not isinstance(payload.get("result_schema"), str) or not payload["result_schema"]
            or "source_columns" in result and result["source_columns"] != bindings.get("columns")
            or payload.get("request_fingerprint") != workflow_fingerprint(request)
            or payload.get("result_sha256") != workflow_fingerprint(result).removeprefix("sha256:")):
        raise ValueError("Workflow capability differs from its registered request or result")
    return _require_execution_receipt(run_root, entry, payload, publishing_digest)


def read_product_bytes(run_root, entry, limit):
    """No redirects or substitution between checking a product and reading its bytes."""
    with _open_project_run(run_root) as pinned:
        return _read_product_bytes(pinned, entry["path"], entry.get("sha256"), limit)


def _native_product(run_root, entry, operation):
    from ..native_research import read_native_result_bytes

    raw = read_native_result_bytes(run_root, entry, run_root / entry["path"], operation)
    if raw is None:
        raise ValueError("registered native result identity does not match its bytes or node")
    return _parse_json_object(raw), len(raw)


def read_workflow_product(run_root: Path, entry: Mapping[str, Any], *, lookup=None, native_operation=None,
                          publishing_digest=None) -> dict[str, Any]:
    """Decode the same file snapshot that matched a workflow's selected index entry."""
    relative = entry.get("path")
    if not isinstance(relative, str) or not relative.endswith(".json"):
        _raise("PINNED_RUN_PART_INVALID")
    if native_operation is None:
        payload = _parse_json_object(read_product_bytes(run_root, entry, 512 * 1024 * 1024))
    else:
        payload, _ = _native_product(run_root, entry, native_operation)
    require_workflow_product(run_root, entry, payload, lookup, publishing_digest=publishing_digest)
    return payload


def registered_entry(entries, artifact_id, relative, kind=None, **attributes):
    """Resolve ID and path together, rejecting both duplicates and aliases."""
    matches = [entry for entry in entries if entry.get("artifact_id") == artifact_id or entry.get("path") == relative]
    if not matches:
        return None
    expected = dict(artifact_id=artifact_id, path=relative, **attributes)
    if kind is not None:
        expected["artifact_type"] = kind
    if len(matches) != 1 or any(matches[0].get(k) != v for k, v in expected.items()):
        raise ValueError("Ambiguous or inconsistent registered product.")
    return matches[0]


def read_registered_fit_for_checks(run_root, entries, artifact_id, relative, kind):
    """Read an owned fit under the writer's index transaction before withholding inference."""
    if kind not in {"model_result", "inference_kernel"}:
        raise ValueError("Expected a model result or inference kernel.")
    entry = registered_entry(entries, artifact_id, relative, kind)
    if entry is None:
        if (run_root / relative).exists():
            raise ValueError("Cannot withdraw inference from an unregistered model product.")
        return None
    with _open_project_run(run_root) as pinned:
        payload, _ = _read_product_json(pinned, relative, entry.get("sha256"), 512 * 1024 * 1024)
    return entry, payload


def _require_completed_model(pinned, run_root):
    manifest = _workflow_metadata(pinned, ("run_manifest.json",))
    if manifest.get("status") != "completed" or manifest.get("run_id", run_root.name) != run_root.name:
        _raise("MODEL_NOT_COMPLETED")


def completed_products(model_id):
    return {
        "model": (model_id, f"model_results/{model_id}.json", "model_result"),
        "completion": (model_id + ".completion", f"model_results/{model_id}.completion.json", "analysis_completion_evidence"),
        "diagnostic": ("diagnostic_summary", "diagnostic_summary.json", "metadata"),
    }


def completed_model_inputs(run_root, model_id, evidence, *, entries=None, verified=None):
    """Keep registered content in the review and local file identities only until publication."""
    from ..contracts.model.inference_kernel import kernel_artifact_id, kernel_relative_path

    products = completed_products(model_id) if "completion" in evidence else {}
    if "kernel" in evidence:
        products["kernel"] = kernel_artifact_id(model_id), kernel_relative_path(model_id), "inference_kernel"
    hashes, identities = {}, {}
    with _open_project_run(run_root) as pinned:
        _require_completed_model(pinned, run_root)
        if entries is None:
            entries = _index_entries(_run_index(pinned))
        if "completion" in evidence:
            hashes["inputs"] = hashlib.sha256(pinned.read_run_inputs_snapshot().raw_bytes).hexdigest()
        for label, (key, relative, kind) in products.items():
            record = registered_entry(entries, key, relative, kind)
            digest = record.get("sha256") if record else None
            if not isinstance(digest, str) or not re.fullmatch("[a-f0-9]{64}", digest):
                raise ValueError(f"The saved model {label} is missing or changed.")
            hashes[label] = digest
            with pinned._regular_file(relative.split("/")) as (fd, size):
                info = os.fstat(fd)
                if info.st_nlink != 1 or size > 512 * 1024 * 1024:
                    _raise("PINNED_RUN_SNAPSHOT_INVALID")
                identities[label] = _identity(info)
                key = identities[label], digest
                if verified is not None and key not in verified:
                    with os.fdopen(os.dup(fd), "rb") as stream:
                        if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                            _raise("PINNED_RUN_SNAPSHOT_INVALID")
                    verified.add(key)
    return hashes, identities


def read_completed_kernel(run_root, model_id, *, expected_digest=None, limit=None):
    """Bind a single kernel to an exact registered path, completed owner and optional producer digest."""
    from ..contracts.model.inference_kernel import kernel_artifact_id, kernel_relative_path

    with _open_project_run(run_root) as pinned:
        _require_completed_model(pinned, run_root)
        relative = kernel_relative_path(model_id)
        entry = registered_entry(_index_entries(_run_index(pinned)), kernel_artifact_id(model_id), relative, "inference_kernel")
        if not entry or expected_digest is not None and entry.get("sha256") != expected_digest:
            raise ValueError("the saved inference kernel is missing or changed")
        size = 512 * 1024 * 1024
        digest = entry.get("sha256")
        if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
            raise ValueError("The inference kernel requires a registered digest.")
        return _workflow_metadata(pinned, tuple(relative.split("/")), size if limit is None else min(size, limit),
                                  digest=digest, detached=True)


def read_report_preview(run_root: Path, record: dict[str, Any]) -> bytes | None:
    """Return the exact registered HTML snapshot for a sandboxed local view."""
    try:
        products = RegisteredRunArtifacts(run_root)
        entry = products.entry(record["artifact_id"])
        if entry != record or entry["artifact_type"] != "report" or not entry["path"].lower().endswith(".html"):
            return None
        with _open_project_run(run_root) as pinned:
            content = _read_product_bytes(pinned, entry["path"], entry["sha256"], 16_000_000)
        return content if products.current() else None
    except (KeyError, OSError, PinnedRunError, ValueError, RecursionError):
        return None


def read_saved_run_inputs(run_root: Path) -> dict[str, Any] | None:
    """Distinguish legacy absence from a corrupt or untrusted persisted request."""
    try:
        with _open_project_run(run_root) as pinned:
            if not _present(pinned._require_open(), _RUN_INPUTS_PARTS[0]):
                return {}
            return pinned._read_json_snapshot(_RUN_INPUTS_PARTS, 16_000_000).value
    except (PinnedRunError, OSError, ValueError, RecursionError):
        return None


TIME_SERIES_PUBLIC_ARTIFACTS = (
    "ts.analysis_contract",
    "ts.data_audit",
    "ts.train_validation_split",
    "ts.report",
    "ts.arma_candidates",
    "ts.volatility_candidates",
    "ts.final_model",
    "ts.parameters",
    "ts.final_diagnostics",
    "ts.forecast_metrics",
    "ts.arma_vs_garch_comparison",
    "ts.conditional_series",
    "ts.artifact_manifest",
)


def _check_series_manifest(series, envelopes, selected):
    manifest = envelopes.get("ts.artifact_manifest", {})
    payload = manifest.get("payload", {})
    if not isinstance(payload, dict):
        raise ValueError("Invalid time-series manifest.")
    if "artifacts" not in payload:
        versioned = any(isinstance(row.get("metadata"), dict) and "code_version" in row["metadata"]
                        for row in envelopes.values())
        failed = payload.get("complete") is False and payload.get("status") in ("blocked", "failed", "interrupted")
        if versioned and not (series and failed):
            raise ValueError("Missing time-series registry.")
        return
    saved = _index_entries(payload)
    if (not series or len(saved) != len(payload["artifacts"])
            or len(saved) != payload.get("artifact_count_before_manifest")):
        raise ValueError("Incomplete time-series registry.")
    for key in selected:
        if key == "ts.artifact_manifest":
            continue
        path = f"artifacts/time_series/{key}.json"
        entry = registered_entry(saved, key, path, "time_series_json")
        if (entry is not None) != (key in envelopes) or entry != registered_entry(series, key, path, "time_series_json"):
            raise ValueError("Time-series index and manifest disagree.")


@contextmanager
def _registered_snapshot(run_root):
    with _open_project_run(run_root) as pinned:
        fd = pinned._require_open()
        try:
            generation = _identity(os.stat(_INDEX_PART, dir_fd=fd, follow_symlinks=False))
        except FileNotFoundError:
            generation = None
        yield pinned, _artifact_records(pinned) if generation is not None else []
        if generation is None:
            current = not _present(fd, _INDEX_PART) and os.path.samestat(run_root.lstat(), os.fstat(fd))
        else:
            current = _current_index(run_root, generation, pinned)
        if not current:
            _raise("PINNED_RUN_INDEX_INVALID")


def read_time_series_envelopes(run_root: Path, only=None):
    """Read the approved set from one run, preserving pre-index historical results."""

    with _registered_snapshot(run_root) as (pinned, entries):
        series = [row for row in entries if row.get("artifact_id") in TIME_SERIES_PUBLIC_ARTIFACTS
                  or str(row.get("path", "")).startswith("artifacts/time_series/")]
        files = set(_json_files(pinned, "artifacts", "time_series"))
        result = {}
        selected = [k for k in TIME_SERIES_PUBLIC_ARTIFACTS if only is None or k in only or k == "ts.artifact_manifest"]
        for key in selected:
            name = f"{key}.json"
            path = f"artifacts/time_series/{name}"
            kind = "time_series_manifest" if key == "ts.artifact_manifest" else "time_series_json"
            entry = registered_entry(series, key, path, kind)
            if entry is not None:
                envelope, _ = _read_product_json(pinned, path, entry.get("sha256"), 512 * 1024 * 1024)
            elif name not in files:
                continue
            elif series:
                raise ValueError("Unregistered time-series result.")
            else:
                envelope = pinned._read_json_snapshot(tuple(path.split("/")), 512 * 1024 * 1024).value
            result[key] = envelope
        _check_series_manifest(series, result, selected)
        if only is not None and "ts.artifact_manifest" not in only:
            result.pop("ts.artifact_manifest", None)
        return result


def read_registered_json(run_root: Path, artifact_id: str) -> tuple[str, str, dict[str, Any]] | None:
    """Resolve a unique registry entry and parse exactly the bytes checked against its digest."""
    if not isinstance(artifact_id, str) or not artifact_id:
        return None
    try:
        with _registered_snapshot(run_root) as (pinned, entries):
            matches = [entry for entry in entries if entry.get("artifact_id") == artifact_id]
            if len(matches) != 1:
                return None
            entry = matches[0]
            kind, digest, relative = entry.get("artifact_type"), entry.get("sha256"), entry.get("path")
            if (not isinstance(kind, str) or not kind or not isinstance(relative, str)
                    or not relative.lower().endswith(".json") or not isinstance(digest, str)
                    or not re.fullmatch("[0-9a-f]{64}", digest)):
                return None
            if any(row is not entry and row.get("path") == relative for row in entries):
                return None
            payload, _ = _read_product_json(pinned, relative, digest, 16_000_000)
            return kind, digest, payload
    except (PinnedRunError, OSError, ValueError, RecursionError):
        return None


@dataclass(frozen=True)
class VerifiedCompletionArtifact:
    """Content-bound artifact facts; no caller-controlled filesystem path."""

    artifact_id: str
    artifact_type: str
    sha256: str
    inputs: tuple[str, ...]
    payload: dict[str, Any] | None
    suffix: str
    size_bytes: int
    receipt: _ExecutionReceipt | None = None


def _original_diagnostic(entry, payload, receipt):
    """Recover only the exact bytes recorded at completion, never the edited publication."""
    from ..artifacts import json_output_bytes

    if (not receipt or entry["artifact_type"] != "post_estimation"
            or payload.get("schema_version") != "workbench.workflow.post-estimation/v1"
            or entry["inputs"] != [payload["source"].get("artifact_id")]
            or not isinstance(payload.get("result"), dict)):
        return None
    result = payload["result"]
    candidates = [payload]
    if isinstance(result.get("note"), str):
        candidates.append({**payload, "result": {k: v for k, v in result.items() if k != "note"}})
    for candidate in candidates:
        raw = json_output_bytes(candidate)
        if hashlib.sha256(raw).hexdigest() == receipt.digest:
            return VerifiedCompletionArtifact(entry["artifact_id"], entry["artifact_type"], receipt.digest,
                                              tuple(entry["inputs"]), candidate, ".json", len(raw), receipt)
    return None


def read_completion_dataset_source(run_root: Path, *, include_contract=False) -> dict[str, Any] | None:
    """Project the persisted v1 dataset binding, without reading a source path.

    The declaration becomes an edge only when the caller has verified both
    the child's raw upload digest and the named parent's current bytes.
    """
    try:
        with _open_project_run(run_root) as pinned:
            snapshot = pinned._read_json_snapshot(_RUN_INPUTS_PARTS, 2_000_000)
        value, raw = snapshot.value, snapshot.raw_bytes
    except (PinnedRunError, OSError, ValueError, RecursionError):
        return None
    if not isinstance(value, dict) or value.get("run_input_schema_version") != 1:
        return None
    top = value.get("dataset_source")
    lineage = value.get("source_lineage")
    nested = lineage.get("dataset_source") if isinstance(lineage, dict) else None
    if top is not None and nested is not None and top != nested:
        return None
    source = top if top is not None else nested
    upload = value.get("upload")
    if not isinstance(source, dict) or not isinstance(upload, dict):
        return None
    if not all(isinstance(source.get(key), str) and source[key] for key in ("source_run_id", "source_artifact_id")):
        return None
    hashes = (source.get("source_sha256"), upload.get("sha256"))
    if not all(isinstance(h, str) and len(h) == 64 and all(c in "0123456789abcdef" for c in h) for h in hashes):
        return None
    return {"sha256": hashlib.sha256(raw).hexdigest(), "upload_sha256": hashes[1],
            **({"contract_summary": value.get("contract_summary")} if include_contract else {}),
            "source": {"run_id": source["source_run_id"], "artifact_id": source["source_artifact_id"], "sha256": hashes[0]}}


def _current_index(root, generation, pinned=None):
    owner = root.lstat()
    return (stat.S_ISDIR(root.parent.lstat().st_mode) and stat.S_ISDIR(owner.st_mode)
            and (pinned is None or os.path.samestat(owner, os.fstat(pinned._require_open())))
            and generation == _identity((root / _INDEX_PART).lstat()))


@dataclass(slots=True, repr=False, eq=False)
class _RegisteredReferences:
    root: Path
    generation: tuple
    candidate_ids: tuple
    _entries: dict

    def current(self):
        return _current_index(self.root, self.generation)

    def product_generation(self, artifact_id):
        entry = self._entries.get(artifact_id)
        if not entry or not isinstance(entry.get("path"), str):
            raise ValueError("missing registered artifact")
        parts = tuple(_validate_part(part) for part in entry["path"].split("/"))
        parent = self.root
        for part in parts[:-1]:
            parent /= part
            if not stat.S_ISDIR(parent.lstat().st_mode):
                raise ValueError("invalid artifact directory")
        return self.generation, _identity((parent / parts[-1]).lstat())


class RegisteredRunArtifacts(_RegisteredReferences):
    """One bounded index generation with fail-closed product reads."""

    def __init__(self, root, *, discover=()):
        self.root = root.parent.parent.resolve() / root.parent.name / root.name
        self.generation = _identity((root / _INDEX_PART).lstat())
        with _open_project_run(root) as pinned:
            entries = _artifact_records(pinned)
        self._entries = indexed_records(entries)
        if None in self._entries.values() and len(entries) == len(self._entries):
            self._retain_legacy_report(entries)
        candidates = []
        if discover:
            for entry in entries:
                key, kind = entry.get("artifact_id"), entry.get("artifact_type")
                if isinstance(key, str) and len(key) <= 200 and isinstance(kind, str) and kind in discover:
                    candidates.append(key)
                    if len(candidates) == 48:
                        break
        self.candidate_ids = tuple(candidates)
        self._digests = _digest_counts(entries) if len(entries) != len(self._entries) or None in self._entries.values() else None
        if not self.current():
            _raise("PINNED_RUN_INDEX_INVALID")

    def completed_records(self):
        if None in self._entries.values() or not self.current():
            _raise("PINNED_RUN_INDEX_INVALID")
        with _open_project_run(self.root) as pinned:
            _require_completed_model(pinned, self.root)
        return list(self._entries.values())

    def branch_model(self, artifact_id, model_id):
        """Read the owning model once, authenticating the original bytes before dropping sample rows."""
        entry = self.entry(artifact_id)
        if not self.model_registration(artifact_id):
            raise ValueError("The model registration is ambiguous.")
        if entry["artifact_type"] == "model_result_packet":
            product = self.verified(artifact_id)
            payload = product.payload if product else None
        else:
            if (entry["artifact_type"] != "model_result" or artifact_id != model_id
                    or entry["path"] != f"model_results/{model_id}.json"):
                raise ValueError("Model registration differs from the expected result path.")
            raw = read_product_bytes(self.root, entry, 512 * 1024 * 1024)
            payload = _model_payload(raw, include_sample_rows=False)
        if (not isinstance(payload, dict) or payload.get("model_id") != model_id
                or payload.get("run_id", self.root.name) != self.root.name or not self.current()):
            raise ValueError("Result identity differs from its completed run.")
        return payload

    def verify_selection(self, records):
        with _open_project_run(self.root) as pinned:
            _verify_records(self.root, records, pinned)
            if not self.current():
                _raise("PINNED_RUN_INDEX_INVALID")

    def _retain_legacy_report(self, entries):
        """Old report writers reused report.html. Only one digest can own the remaining bytes."""
        reports = [r for r in entries if r.get("path") == "reports/report.html"]
        if len(reports) < 2 or any(r.get("artifact_type") != "report" or r.get("step") != "reporting" for r in reports):
            return
        try:
            with _open_project_run(self.root) as pinned:
                digest, _ = pinned._file_digest(("reports", "report.html"), self.root / "reports/report.html")
        except (OSError, PinnedRunError):
            return
        matching = [r for r in reports if r.get("sha256") == digest]
        if len(matching) == 1:
            self._entries[matching[0]["artifact_id"]] = matching[0]

    def recent_capabilities(self, operations):
        for entry in reversed(self._entries.values()):
            if (entry and entry.get("artifact_type") == "workflow_capability_result"
                    and isinstance(entry.get("step"), str) and entry["step"] in operations):
                yield entry

    def model_registration(self, model_id):
        """Identity only. Content and lineage are verified separately."""
        item = self._entries.get(model_id) if isinstance(model_id, str) else None
        if not item:
            return None
        kind, digest = item.get("artifact_type"), item.get("sha256")
        if (kind not in ("model_result", "workflow_result", "model_result_packet")
                or not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest)):
            return None
        if self._digests is None:
            self._digests = _digest_counts(self._entries.values())
        if self._digests[kind, digest] != 1:
            return None
        return {"run_id": self.root.name, "artifact_id": model_id,
                "registered_sha256": digest, "binding_status": "registered"}

    def json_registrations(self, requested):
        """Index-only discovery. A repeated ID prevents any unique ownership inference."""
        for name in self._entries.keys() & requested:
            entry = self._entries[name]
            if not entry or not isinstance(entry.get("path"), str):
                yield name, False
            elif Path(entry["path"]).suffix.lower() == ".json":
                yield name, True

    def retain_references(self, verified):
        """Release metadata and inputs while keeping the path checks for cached products."""
        paths = {key: {"path": self._entries[key]["path"]} for key in verified}
        return _RegisteredReferences(self.root, self.generation, self.candidate_ids, paths)

    def entry(self, artifact_id):
        entry = self._entries.get(artifact_id)
        if not entry:
            raise ValueError("unavailable or ambiguous registered artifact")
        relative = entry.get("path")
        if not isinstance(relative, str):
            raise ValueError("invalid registered artifact")
        parts = tuple(_validate_part(part) for part in relative.split("/"))
        path = self.root.joinpath(*parts)
        digest = entry.get("sha256")
        if (path.resolve() != path.absolute() or not path.is_file()
                or not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest)):
            raise ValueError("invalid registered artifact")
        return entry

    def receipt_current(self, item):
        from ..native_research import native_result_node_matches, native_result_operation

        entry = self.entry(item.artifact_id)
        if native_result_operation(item.artifact_id) and not native_result_node_matches(self.root, entry):
            return False
        return _require_execution_receipt(self.root, entry, item.payload, None) == item.receipt

    def verified(self, artifact_id, *, json_limit=None, expected_path=None):
        from ..native_research import native_result_operation

        entry = self.entry(artifact_id)
        if expected_path is not None and expected_path != entry["path"]:
            return None
        inputs, kind = entry.get("inputs"), entry.get("artifact_type")
        if (not isinstance(kind, str) or not kind or not isinstance(inputs, list)
                or not all(isinstance(item, str) for item in inputs)):
            return None
        path = self.root / entry["path"]
        suffix = path.suffix.lower()
        if json_limit is not None and (suffix != ".json" or path.stat().st_size > json_limit):
            return None
        digest = entry["sha256"]
        operation = native_result_operation(artifact_id)
        if operation is not None:
            payload, size = _native_product(self.root, entry, operation)
        elif kind in {"model_result_packet", "lmm_analysis_evidence"}:
            from .lmm_result_adapter import read_lmm_completion_product

            product = read_lmm_completion_product(self.root, artifact_id)
            if product is None or product["sha256"] != digest:
                return None
            payload, size, inputs = product["payload"], product["size_bytes"], product["inputs"]
        else:
            with _open_project_run(self.root) as pinned:
                if suffix == ".json":
                    limit = 16_000_000 if json_limit is None else min(json_limit, 16_000_000)
                    payload, size = _read_product_json(pinned, entry["path"], digest, limit)
                else:
                    observed, size = pinned._file_digest(tuple(entry["path"].split("/")), path)
                    if observed != digest:
                        return None
                    payload = None
        try:
            receipt = require_workflow_product(self.root, entry, payload, self.entry)
        except ExecutionReceiptError as exc:
            if self.current():
                exc.original = _original_diagnostic(entry, payload, exc.receipt)
            raise
        if not self.current() or (json_limit is not None and size > json_limit):
            return None
        return VerifiedCompletionArtifact(artifact_id, kind, digest, tuple(inputs), payload, suffix, size, receipt)


def read_completion_artifact(run_root: Path, artifact_id: str, *, json_limit=None) -> VerifiedCompletionArtifact | None:
    """Verify a single registered product without allowing a caller-supplied path."""
    try:
        return RegisteredRunArtifacts(run_root).verified(artifact_id, json_limit=json_limit)
    except (PinnedRunError, OSError, ValueError, TypeError, RecursionError):
        return None


def bounded_context_index_ready(run_root: Path, *, max_bytes: int, unchanged_before: float | None = None) -> bool:
    """Check both index files against the read limit and an optional prior inspection time."""
    try:
        if run_root.is_symlink():
            return False
        for filename in ("graph.json", "artifacts_index.json"):
            info = (run_root / filename).lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_size > max_bytes:
                return False
            if unchanged_before is not None and info.st_ctime >= unchanged_before:
                return False
    except OSError:
        return False
    return True


__all__ = [
    "RegisteredRunArtifacts",
    "VerifiedCompletionArtifact",
    "bounded_context_index_ready",
    "completed_model_inputs",
    "read_completed_draft",
    "verify_draft_execution",
    "read_completed_kernel",
    "read_completion_artifact",
    "read_completion_dataset_source",
    "read_model_sources",
    "read_registered_fit_for_checks",
    "read_registered_json",
    "read_saved_run_inputs",
    "read_time_series_envelopes",
    "read_report_preview",
    "read_workflow_index",
    "read_workflow_product",
    "registered_records",
    "ServerOwnedArtifactManifestError",
    "read_server_owned_run_artifacts",
    "register_server_owned_run_artifact",
]

"""Verify the executed inputs before public likelihood-ratio comparisons.

Kernels deliberately describe inference, not arbitrary source data. Row labels
alone cannot certify the response and common regressors in two completed runs.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import numpy as np

from ..artifacts import read_json
from ..contracts.common.errors import OperationValidationError, WorkflowExecutionError
from ..contracts.model.inference_kernel import InferenceKernelError, kernel_relative_path, validate_inference_kernel
from ..research_specifications import (
    MODEL_RUN_ID as _RUN_ID, POSTESTIMATION_DISPATCHER as DISPATCHER_KEY, POSTESTIMATION_PREFIX,
    model_id_from_ref, model_step_reference,
)
from ..services.pinned_run_directory import PinnedRunError
from ..services.server_run_artifacts import completed_model_inputs, read_completed_kernel
from ..contracts.model.result_envelope_registry import declaration_for
from .core import MODEL_BASED_COVARIANCES, PostestimationRefusal
from .estimation_data import _dataset_path


def saved_model_evidence(contract, model_id: str) -> Path:
    """The file a run holds when it saved the fit a model reference of this contract reads."""
    return (Path("model_results") / f"{model_id}.completion.json"
            if "completion" in contract.model_evidence else kernel_relative_path(model_id))


class SavedModelReview:
    """Cache independent reads and refusals only for this operation listing."""

    def __init__(self, directory, model_id):
        self.directory, self.model_id = directory, model_id
        self._loaded = {}

    def _read(self, name):
        from ..services.model_evidence import completed_fit

        if name not in self._loaded:
            try:
                self._loaded[name] = (load_completed_kernel(self.directory, self.model_id, suggest_owners=False)
                                      if name == "kernel" else completed_fit(self.directory, self.model_id))
            except (KeyError, TypeError, ValueError, OSError, PinnedRunError, WorkflowExecutionError) as exc:
                self._loaded[name] = f"The saved {name} for model {self.model_id} is unavailable or incompatible: {exc}"
        result = self._loaded[name]
        if isinstance(result, str):
            raise WorkflowExecutionError(result)
        return result

    def require(self, operation_id, contract):
        if "kernel" in contract.model_evidence:
            kernel = self._read("kernel")
            if contract.dispatcher_key == DISPATCHER_KEY:
                from .registry import require_supported_kernels

                require_supported_kernels(operation_id.removeprefix(POSTESTIMATION_PREFIX), (kernel,), complete=False)
            contract.require_model_settings(kernel["model_type"], kernel["covariance_estimator"])
        if "completion" in contract.model_evidence:
            record = self._read("completion")["completion"].payload
            covariance = record
            for key in contract.completion_covariance_path:
                covariance = covariance.get(key) if isinstance(covariance, dict) else None
            contract.require_model_settings(record["model_type"], covariance if contract.completion_covariance_path else None)


def check_model_owner(root, run_id, operation_id, contract, step_id, spec, *, reviews=None):
    """Resolve declared saved owners without loading sample rows or looking for a different run."""
    pending = False
    for field in contract.model_reference_fields:
        if field not in spec:
            continue
        if model_step_reference(spec[field]) is not None:
            pending = True
            continue
        owner = field.replace("_ref", "_run_id")
        selected = spec.get(owner, run_id)
        if not root or not selected:
            pending = True
            continue
        model_id = model_id_from_ref(spec[field])
        runs = Path(root).resolve() / "runs"
        directory = runs / str(selected)
        evidence = saved_model_evidence(contract, model_id)
        path = directory / evidence
        if not isinstance(selected, str) or not _RUN_ID.fullmatch(selected):
            cause = f"{owner} is not a run id"
        elif directory.resolve() != directory or not directory.is_dir():
            cause = f"run {selected} does not exist in this project"
        else:
            if path.resolve() == path and path.is_file():
                review = (reviews if reviews is not None else {}).setdefault(
                    (directory, model_id), SavedModelReview(directory, model_id))
                review.require(operation_id, contract)
                continue
            cause = f"run {selected} has no saved {model_id} result or is incompatible with {operation_id}"
        holders = sorted((item.name for item in runs.iterdir() if not item.is_symlink() and (item / evidence).is_file()), reverse=True)
        shown = ", ".join(holders[:8]) + (f" and {len(holders) - 8} more" if len(holders) > 8 else "")
        raise OperationValidationError(
            f"Step {step_id} cannot resolve {field}: {cause}. "
            + (f"Runs that saved {model_id}: {shown}. Set {owner} to the one you mean, or reference a model step "
               "of this workflow as step:<step_id>:<branch_id>." if holders else
               f"No run of this project saved {model_id}. Fit it first, then set {owner} to its run, or "
               "reference a model step of this workflow as step:<step_id>:<branch_id>.")
        )
    return not pending


def _run_root(root: Path, run_id: str) -> Path:
    if not isinstance(run_id, str) or not _RUN_ID.fullmatch(run_id):
        raise WorkflowExecutionError(f"{run_id!r} is not a run id")
    run_root = root.resolve() / "runs" / run_id
    if run_root.resolve() != run_root or not run_root.is_dir():
        raise WorkflowExecutionError(f"run {run_id} does not exist in this project")
    return run_root


def load_completed_kernel(
    run_root: Path, model_id: str, *, expected_digest=None, suggest_owners: bool = True,
) -> dict[str, Any]:
    if not isinstance(model_id, str) or Path(model_id).name != model_id or not model_id or model_id.startswith("."):
        raise WorkflowExecutionError("the model identity is invalid")
    path = run_root / kernel_relative_path(model_id)
    if suggest_owners and not path.is_file():
        holders = sorted(
            item.name for item in run_root.parent.iterdir()
            if not item.is_symlink() and (item / kernel_relative_path(model_id)).is_file()
        )
        if holders:
            raise WorkflowExecutionError(
                f"run {run_root.name} has no model {model_id}. Runs that fitted one: {', '.join(holders)}. "
                "Set model_run_id to the run you mean."
            )
        raise WorkflowExecutionError(
            f"no run in this project has an inference kernel for model {model_id}. "
            "Models fitted before kernels were recorded need a rerun to use post-estimation."
        )
    try:
        kernel = read_completed_kernel(run_root, model_id, expected_digest=expected_digest)
    except (OSError, ValueError, KeyError, PinnedRunError) as exc:
        raise WorkflowExecutionError(f"the completed kernel binding does not match its owner: {exc}") from exc
    try:
        validate_inference_kernel(kernel)
        if kernel.get("model_id") != model_id:
            raise InferenceKernelError("kernel identity does not match the requested model owner")
    except InferenceKernelError as exc:
        raise WorkflowExecutionError(f"the inference kernel of {model_id} is not usable: {exc}") from exc
    return kernel


def _direct_model(root, run_id, spec, field):
    selected = spec.get(field.replace("_ref", "_run_id")) or run_id
    return _run_root(Path(root), selected), model_id_from_ref(spec.get(field))


def _model_inputs(run_root, model_id, operation, *, entries=None, verified=None):
    from ..contracts.workflow.registry import WORKFLOW_STEP_SPEC_CONTRACTS

    try:
        evidence = WORKFLOW_STEP_SPEC_CONTRACTS[operation].model_evidence
        return completed_model_inputs(run_root, model_id, evidence, entries=entries, verified=verified)
    except (KeyError, OSError, PinnedRunError, TypeError, ValueError) as exc:
        raise WorkflowExecutionError(f"Saved model {model_id} or its kernel is unavailable or changed: {exc}") from exc


def saved_model_inputs(root, run_id, contract, operation, step_id, spec, *, verified=None):
    selected = {}
    for field in contract.model_reference_fields:
        if field not in spec or model_step_reference(spec[field]) is not None:
            continue
        try:
            directory, model_id = _direct_model(root, run_id, spec, field)
            hashes, _ = _model_inputs(directory, model_id, operation, verified=verified)
        except WorkflowExecutionError:
            check_model_owner(root, run_id, operation, contract, step_id, spec)
            raise
        selected[field] = {"run_id": directory.name, "model_id": model_id, **hashes}
    return selected


def check_published_model_inputs(observed, target, entries):
    for (directory, model_id, operation), snapshot in observed.items():
        current = _model_inputs(directory, model_id, operation, entries=entries if directory == target else None)
        if current != snapshot:
            raise WorkflowExecutionError("The selected model changed before publication. Review the current fit.")


def dependent_model_branch(
    step: Any,
    previous: Mapping[str, Any],
) -> dict[str, Any]:
    """Resolve a branch only from a direct completed model dependency."""

    from ..contracts.workflow.registry import WORKFLOW_STEP_SPEC_CONTRACTS

    branch_id = str(step.spec["branch_id"])
    matches: list[dict[str, Any]] = []
    for dependency_id in step.depends_on:
        dependency = previous.get(dependency_id)
        branches = dependency.payload.get("branches") if dependency is not None else None
        if not isinstance(branches, list):
            continue
        for branch in branches:
            if isinstance(branch, Mapping) and branch.get("branch_id") == branch_id:
                matches.append(dict(branch))
    if not matches:
        raise WorkflowExecutionError(
            f"{step.step_id} must directly depend on a completed model branch: {branch_id}"
        )
    if len(matches) != 1:
        raise WorkflowExecutionError(
            f"{step.step_id} has an ambiguous completed model branch: {branch_id}"
        )
    branch = matches[0]
    if not isinstance(branch.get("branch_spec"), Mapping) or not isinstance(
        branch.get("term_groups"), Mapping
    ):
        raise WorkflowExecutionError(
            f"completed model branch {branch_id} lacks declared-term provenance"
        )
    contract = WORKFLOW_STEP_SPEC_CONTRACTS.get(step.operation_id)
    family = branch["branch_spec"].get("model_family")
    if not contract or not contract.accepts_model_family(family, require_declaration=True):
        raise WorkflowExecutionError(
            f"Branch {branch_id} estimated as {family or 'an undeclared family'} is incompatible with "
            f"{step.operation_id}. Supported models: {', '.join(contract.accepted_model_families) if contract else 'none'}."
        )
    return branch


def _producer_model(binding, step, field, previous):
    producer_id, branch_id = binding
    if field.replace("_ref", "_run_id") in step.spec:
        raise WorkflowExecutionError("a plan-local model reference cannot also specify a model run id")
    if producer_id not in step.depends_on or producer_id not in previous:
        raise WorkflowExecutionError(f"model producer {producer_id} has not completed as a direct dependency")
    branches = previous[producer_id].payload.get("branches")
    if not isinstance(branches, list):
        raise WorkflowExecutionError(f"model producer {producer_id} did not publish model branches")
    matched = [branch for branch in branches if isinstance(branch, Mapping) and branch.get("branch_id") == branch_id]
    if len(matched) != 1:
        raise WorkflowExecutionError(f"model branch {branch_id} is missing or ambiguous")
    return matched[0]


def _snapshot(directory, model_id, operation, *, observed=None, verified=None):
    snapshot = _model_inputs(directory, model_id, operation, verified=verified)
    if observed is not None:
        observed[directory, model_id, operation] = snapshot
    return snapshot[0]


def branch_model_inputs(root, branch, operation, *, observed=None, verified=None):
    model_id = model_id_from_ref(branch.get("model_id"))
    if model_id not in branch.get("artifact_ids", []):
        raise WorkflowExecutionError("model branch does not publish the model artifact")
    directory = _run_root(Path(root), str(branch.get("run_id") or ""))
    hashes = _snapshot(directory, model_id, operation, observed=observed, verified=verified)
    if "kernel" in hashes and hashes["kernel"] != branch.get("inference_kernel_sha256"):
        raise WorkflowExecutionError("The model branch inference kernel is missing or changed.")
    for key in ("model", "completion", "diagnostic", "inputs"):
        if key in hashes and hashes[key] != branch.get("model_inputs", {}).get(key):
            raise WorkflowExecutionError("The model branch lacks matching fit evidence. Review a new fit.")
    return directory, model_id, hashes


def verify_completed_model_inputs(root, draft, state, verified):
    from ..contracts.workflow.registry import WORKFLOW_STEP_SPEC_CONTRACTS

    previous = {key: entry.restore() for key, entry in state.steps.items()
                if entry.status == "completed" and entry.model_branches}
    for step in draft.steps:
        if state.steps[step.step_id].status != "completed":
            continue
        contract = WORKFLOW_STEP_SPEC_CONTRACTS[step.operation_id]
        if not contract.model_evidence:
            continue
        if contract.reference_resolver_key == "workflow.model_branch":
            branch_model_inputs(root, dependent_model_branch(step, previous), step.operation_id, verified=verified)
        for field in contract.model_reference_fields:
            if field not in step.spec:
                continue
            if binding := model_step_reference(step.spec[field]):
                branch = _producer_model(binding, step, field, previous)
                branch_model_inputs(root, branch, step.operation_id, verified=verified)
            elif field not in step.spec.get("data_input_fingerprint", {}).get("models", {}):
                directory, model_id = _direct_model(root, draft.target["run_id"], step.spec, field)
                _model_inputs(directory, model_id, step.operation_id, verified=verified)


def resolve_model_binding(root, target_run_id, step, field, previous, *, observed=None):
    binding = model_step_reference(step.spec.get(field))
    reviewed = step.spec.get("data_input_fingerprint", {}).get("models", {})
    if binding is None:
        run_root, model_id = _direct_model(root, target_run_id, step.spec, field)
        hashes = _snapshot(run_root, model_id, step.operation_id, observed=observed)
        if reviewed and reviewed.get(field) != {"run_id": run_root.name, "model_id": model_id, **hashes}:
            raise WorkflowExecutionError("The saved model changed after review. Review the current fit.")
    else:
        branch = _producer_model(binding, step, field, previous)
        run_root, model_id, hashes = branch_model_inputs(root, branch, step.operation_id, observed=observed)
    kernel = (load_completed_kernel(run_root, model_id, expected_digest=hashes["kernel"])
              if "kernel" in hashes else None)
    return run_root, model_id, kernel


def resolve_model_owner(root, target_run_id, step, field, previous, *, observed=None):
    run_root, model_id, _ = resolve_model_binding(root, target_run_id, step, field, previous, observed=observed)
    return run_root, model_id


def _registered_digest(root: Path, path: Path) -> str:
    try:
        relative = path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError as exc:
        raise PostestimationRefusal('ESTIMATION_DATA_UNAVAILABLE', 'the estimation artifact is outside its owner run') from exc
    index = read_json(root / 'artifacts_index.json')
    matches = [item for item in index.get('artifacts', []) if item.get('path') == relative]
    if len(matches) != 1 or not isinstance(matches[0].get('sha256'), str):
        raise PostestimationRefusal('ESTIMATION_DATA_UNAVAILABLE', 'the estimation artifact has no unique recorded hash')
    return matches[0]['sha256']


def read_registered_bytes(root: Path, path: Path, *, limit: int | None = None) -> bytes:
    """Read a registered run artifact and verify its recorded SHA-256."""
    digest = _registered_digest(root, path)
    with path.open("rb") as stream:
        raw = stream.read() if limit is None else stream.read(limit + 1)
    if limit is not None and len(raw) > limit:
        raise PostestimationRefusal("ESTIMATION_DATA_UNAVAILABLE", "model metadata exceeds the projected reader limit")
    if hashlib.sha256(raw).hexdigest() != digest:
        raise PostestimationRefusal('ESTIMATION_DATA_CHANGED', 'the recorded estimation artifact changed after fitting')
    return raw


_bound_bytes = read_registered_bytes


def assert_completed_kernel(root: Path, kernel: Mapping, *, limit: int | None = None) -> None:
    """Bind a kernel to an unchanged registered artifact of a completed run."""
    try:
        recorded_kernel = read_completed_kernel(root, kernel["model_id"], limit=limit)
    except PinnedRunError as exc:
        if exc.code == "MODEL_NOT_COMPLETED":
            raise PostestimationRefusal(exc.code, "post-estimation requires a completed owner run") from exc
        raise PostestimationRefusal("ESTIMATION_DATA_CHANGED", "the recorded inference kernel changed after fitting") from exc
    except (OSError, KeyError, ValueError) as exc:
        raise PostestimationRefusal("ESTIMATION_DATA_UNAVAILABLE", str(exc)) from exc
    if recorded_kernel != kernel:
        raise PostestimationRefusal('MODEL_BINDING_CHANGED', 'the inference kernel changed while resolving its owner')


def _sample_columns(root: Path, kernel: Mapping, *, limit: int | None = None):
    assert_completed_kernel(root, kernel, limit=limit)
    packet = json.loads(_bound_bytes(root, root / 'model_results' / f"{kernel['model_id']}.json", limit=limit))
    if packet.get('model_id') != kernel['model_id']:
        raise PostestimationRefusal('MODEL_BINDING_CHANGED', 'the result artifact identity does not match the inference kernel')
    identity = json.loads(_bound_bytes(root, root / 'diagnostic_summary.json', limit=limit)).get('model_identity', {})
    predictors = identity.get('x_variables')
    if not isinstance(predictors, list) or not all(isinstance(name, str) for name in predictors):
        raise PostestimationRefusal('ESTIMATION_DATA_UNAVAILABLE', 'the actual model inputs cannot be verified for LR')
    outcome = identity.get('y_variable')
    if not isinstance(outcome, str) or not outcome:
        raise PostestimationRefusal('ESTIMATION_DATA_UNAVAILABLE', 'the actual response cannot be verified for LR')
    columns = list(dict.fromkeys([outcome, *predictors]))
    exposure = packet.get("exposure_col")
    if isinstance(exposure, str) and exposure and exposure not in columns:
        columns.append(exposure)
    weights = packet.get('weights')
    if isinstance(weights, Mapping) and kernel.get('weights') != 'none':
        column = weights.get('column')
        if not isinstance(column, str) or not column:
            raise PostestimationRefusal('ESTIMATION_DATA_UNAVAILABLE', 'the actual weight column cannot be verified for LR')
        columns.append(column)
    return outcome, columns, packet


def visit_completed_model_sample(root: Path, kernel: Mapping, consume):
    """Visit complete cases in owner order. Consume must keep interim results private until return."""
    from .parquet_sample import visit_parquet_sample

    outcome, columns, _ = _sample_columns(root, kernel, limit=16 * 2**20)
    path = _dataset_path(root)
    try:
        labels, nobs = visit_parquet_sample(path, _registered_digest(root, path), columns, kernel, consume)
    except PostestimationRefusal:
        raise
    except (OSError, ValueError) as exc:
        raise PostestimationRefusal("ESTIMATION_DATA_UNAVAILABLE", "the completed model's projected sample cannot be read") from exc
    return outcome, labels, nobs


def completed_model_sample(root: Path, kernel: Mapping):
    from .parquet_sample import projected_sample, sample_fingerprint

    outcome, columns, packet = _sample_columns(root, kernel)

    def inputs(available):
        if any(column not in available for column in columns):
            raise PostestimationRefusal('ESTIMATION_DATA_UNAVAILABLE', 'the executed response or inputs are unavailable for LR')
        return columns

    sample = projected_sample(_bound_bytes(root, _dataset_path(root)), inputs)
    if len(sample) != kernel['nobs'] or sample_fingerprint(sample.index) != kernel.get('estimation_sample_fingerprint'):
        raise PostestimationRefusal('SAMPLE_UNVERIFIED', 'the actual estimation sample cannot be verified for LR')
    return outcome, sample, packet


_executed_sample = completed_model_sample


def assert_lr_comparable(full_root: Path, full: Mapping, restricted_root: Path, restricted: Mapping) -> None:
    """Prove same response/data and owner-defined likelihood before consuming LR."""
    # Keep the primitive's original family/variance/weight refusal reasons.
    if full['model_type'] != restricted['model_type'] or any(
        kernel.get('covariance_estimator') not in MODEL_BASED_COVARIANCES
        or kernel.get('weights') == 'sampling' for kernel in (full, restricted)
    ):
        return
    try:
        full_y, full_data, full_packet = completed_model_sample(full_root, full)
        restricted_y, restricted_data, restricted_packet = completed_model_sample(restricted_root, restricted)
    except (OSError, ValueError, KeyError) as exc:
        if isinstance(exc, PostestimationRefusal):
            raise
        raise PostestimationRefusal('ESTIMATION_DATA_UNAVAILABLE', 'the completed models lack verifiable estimation inputs for LR') from exc
    if full_y != restricted_y:
        raise PostestimationRefusal('DIFFERENT_RESPONSES', 'the models have different response variables and are not comparable nested models')
    if not full_data.index.equals(restricted_data.index):
        raise PostestimationRefusal('DIFFERENT_SAMPLES', 'the models use different actual estimation rows')
    for column in set(full_data.columns).intersection(restricted_data.columns):
        if not np.array_equal(full_data[column].to_numpy(), restricted_data[column].to_numpy()):
            raise PostestimationRefusal('DIFFERENT_ESTIMATION_INPUTS', f'the models used different actual data for shared input {column}; LR is not comparable')
    owner = declaration_for(str(full['model_type']))
    for key in owner.likelihood_definition_fields if owner is not None else ():
        if key not in full_packet or key not in restricted_packet:
            raise PostestimationRefusal('LIKELIHOOD_UNVERIFIED',
                                        f'The fixed likelihood setting {key} is unavailable. Refit both models as new analyses for LR.')
        if full_packet[key] != restricted_packet[key]:
            raise PostestimationRefusal('DIFFERENT_LIKELIHOODS',
                                        f'The models use different fixed likelihood settings for {key} '
                                        f'({full_packet[key]} and {restricted_packet[key]}). Refit with matching settings.')

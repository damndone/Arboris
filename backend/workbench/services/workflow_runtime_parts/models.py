"""Models service for workflow execution."""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping
import pandas as pd
from ...formula_terms import quote_column
from ...postestimation import comparison_data
from ...artifacts import read_json
from ...data_operations.frames import recorded_table_options
from ...econometrics.runner import apply_ols_covariance, run_ols
from ...lineage.pipeline_drafts import PipelineDraftStore, draft_context
from ...lineage.upload_store import UploadHashMismatch, store_upload_csv, store_verified_source
from ...model_terms import (
    ModelTermError,
    dummy_column_name,
    expand_branch_terms,
    polynomial_column_name,
)
from ...statistical_exploration import (
    ExplorationSpec,
    STATA_QUANTILE_METHOD,
    exploration_fingerprint,
    resolve_statistical_source,
)
from ..draft_materialization import create_genesis_draft
from ..draft_service import ExecutionValidationError, execute_genesis_draft
from ..workflow import StepComputationFailed, WorkflowDraft, WorkflowExecutionError, WorkflowStepResult
from ...contracts.workflow.validation import genesis_run_params
from ...contracts.workflow.registry import WORKFLOW_STEP_SPEC_CONTRACTS
from ...contracts.model.ols import OLS_MODEL_ID
from ...contracts.model.family import family_context_columns, model_family_contract
from ...research_specifications import frozen_branch_spec, model_step_reference


def _branch_inputs(draft, producer, branch, run_root, model_id, entries):
    from ..server_run_artifacts import completed_model_inputs

    for step in draft.steps:
        if producer not in step.depends_on:
            continue
        contract = WORKFLOW_STEP_SPEC_CONTRACTS[step.operation_id]
        if "completion" in contract.model_evidence and any(
            model_step_reference(step.spec.get(field)) == (producer, branch) for field in contract.model_reference_fields
        ):
            hashes, _ = completed_model_inputs(run_root, model_id, ("completion",), entries=entries)
            return {"model_inputs": hashes}
    return {}


def _branch_owners(store, workflow_id, step_id, branches):
    from ...canonical import sha256_canonical
    from ..workflow_state import WorkflowStateStore

    owners = {b["branch_id"]: "draft_wf_" + sha256_canonical([workflow_id, step_id, b["branch_id"]])[:32]
              for b in branches}
    requests = {key: f"{workflow_id}:{step_id}:{key}" for key in owners}
    receipts = list(store.receipt_owners(requests))
    if not receipts and WorkflowStateStore(store.root, workflow_id, create=False).first_execution():
        return owners, {}
    seen = set()
    for stored in store.stored_drafts():
        origin = stored.draft.get("exploration_context")
        if not isinstance(origin, Mapping) or origin.get("workflow_step_id") != step_id:
            continue
        if workflow_id not in (origin.get("workflow_id"), origin.get("class3_workflow_id")):
            continue
        context = draft_context(stored.draft)
        key = context.get("branch_id")
        if key not in owners or key in seen:
            raise WorkflowExecutionError("The approved workflow has ambiguous branch drafts.")
        seen.add(key)
        owners[key] = stored.draft["draft_id"]
    if any(key not in seen or owner != owners[key] for key, owner in receipts):
        raise WorkflowExecutionError("An execution receipt lost its original workflow branch draft.")
    return owners, dict(receipts)


def _branch_models(index, family, spec):
    from ..model_evidence import grouped_model_members, primary_result_artifact

    if not spec.get("by_group"):
        yield index.branch_model(primary_result_artifact(family), family.expected_artifacts[0])
        return
    collection = index.verified("by_group_collection", expected_path="model_results/collections/by_group.json")
    if not collection or collection.artifact_type != "metadata":
        raise ValueError("Missing by-group collection.")
    for model, key in grouped_model_members(collection.payload, collection.inputs, spec).items():
        result = index.branch_model(model, model)
        group = result.get("by_group") or {}
        if (group.get("key") != key or group.get("column") != spec["by_group"]
                or group.get("collection") != "model_results/collections/by_group.json"):
            raise ValueError("A group model does not belong to the declared collection.")
        yield result


def model_result_digest(entries):
    from ...canonical import sha256_canonical

    return sha256_canonical(sorted((item["artifact_id"], item["sha256"]) for item in entries
        if item["artifact_type"] in ("model_result", "model_result_packet") or item["artifact_id"] == "by_group_collection"))


def branch_evidence(root, family, spec, predictors, label):
    from ...contracts.model.inference_kernel import kernel_artifact_id, kernel_relative_path
    from ..model_evidence import has_coefficient_interval, matches_result, primary_result_artifact
    from ..pinned_run_directory import PinnedRunError
    from ..server_run_artifacts import RegisteredRunArtifacts, registered_entry

    try:
        index = RegisteredRunArtifacts(root)
        entries = index.completed_records()
        ids = [item["artifact_id"] for item in entries]
        grouped = bool(spec.get("by_group"))
        primary = "by_group_collection" if grouped else primary_result_artifact(family)
        missing = {primary, *family.expected_artifacts[1:]} - set(ids)
        if missing:
            raise WorkflowExecutionError(f"{label} is missing required evidence: " + ", ".join(sorted(missing)))
        fitted = list(predictors)
        for result in _branch_models(index, family, spec):
            fitted = result.get("x_columns") or fitted
            if not matches_result(family, result):
                raise ValueError("Result belongs to a different model family.")
            if family.result_shape == "coefficient_intervals" and not has_coefficient_interval(result):
                raise WorkflowExecutionError(f"{label} is missing coefficient confidence intervals")
        if family.requires_branch_figures:
            if len(fitted) != len(predictors):
                raise WorkflowExecutionError(f"{label} fitted {len(fitted)} of its {len(predictors)} predictors")
            missing = required_branch_figures(fitted) - set(ids)
            if missing:
                raise WorkflowExecutionError(f"{label} is missing required diagnostics: " + ", ".join(sorted(missing)))
        kernel = None
        if not grouped:
            model_id = family.expected_artifacts[0]
            path = kernel_relative_path(model_id)
            kernel = registered_entry(entries, kernel_artifact_id(model_id), path, "inference_kernel")
            if kernel is None and (root / path).exists():
                raise ValueError("Unregistered inference kernel.")
        index.verify_selection([kernel] if kernel else [])
        return entries, ids, kernel["sha256"] if kernel else None
    except (KeyError, AttributeError, TypeError, RecursionError, OSError, ValueError, PinnedRunError) as exc:
        raise WorkflowExecutionError(f"{label} has invalid registered evidence: {exc}") from exc


def branch_parameters(family, spec, branch, predictors, covariance):
    """Build exactly the model and run fields persisted in a workflow-owned genesis draft."""
    params = family.build_model_params(spec, branch, list(predictors), covariance)
    params.update(genesis_run_params(spec))
    for field in family.column_spec_fields:
        if params.get(field) is None:
            params.pop(field, None)
    return params


@dataclass
class _GenesisStep:
    store: PipelineDraftStore
    draft: WorkflowDraft
    step_id: str
    spec: Mapping[str, Any]
    family: Any
    columns: tuple[str, ...]
    dataset_source: dict[str, str]
    source_path: Path
    selected: pd.DataFrame
    upload: str | None = None

    @classmethod
    def resolve(cls, root, draft, lineage, step):
        run = str(lineage.get("run_id", draft.target["run_id"]))
        node, artifact = str(lineage["node_ref"]), str(lineage["artifact_id"])
        source, selected = resolve_statistical_source(
            root, source_run_id=run, source_node_id=node, source_artifact_id=artifact,
        )
        if source["source_sha256"] != lineage["sha256"]:
            raise WorkflowExecutionError("model genesis selected source fingerprint changed")
        path = root / "runs" / run / source["source_artifact_path"]
        dataset = {"source_run_id": run, "op_node_id": node, "source_artifact_id": artifact,
                   "source_sha256": source["source_sha256"]}
        family = model_family_contract(str(step.spec["model_family"]))
        return cls(PipelineDraftStore(root), draft, str(step.step_id), step.spec, family,
                   family_context_columns(family, step.spec), dataset, path, selected)

    def source(self, frame, branch_id):
        if not frame.equals(self.selected):
            return store_upload_csv(self.store.root, frame), f"{self.source_path.stem}__{branch_id}.csv", {}
        if self.upload is None:
            try:
                self.upload = store_verified_source(
                    self.store.root, self.source_path, expected_sha256=self.dataset_source["source_sha256"],
                )
            except UploadHashMismatch as exc:
                raise WorkflowExecutionError(f"model genesis: {exc}") from exc
        return self.upload, self.source_path.name, recorded_table_options(self.source_path)

    def context(self, branch, predictors, references, covariance):
        projection = ExplorationSpec(
            operation="summarize_detail", selected_columns=branch_source_columns(self.spec, branch, self.columns),
            options={"quantile_method": STATA_QUANTILE_METHOD},
        )
        digest = self.dataset_source["source_sha256"]
        return {
            "workflow_id": self.draft.workflow_id, "workflow_step_id": self.step_id,
            "branch_id": str(branch["branch_id"]), "workflow_plan_fingerprint": self.draft.plan_fingerprint,
            "source_run_id": self.dataset_source["source_run_id"], "source_node_id": self.dataset_source["op_node_id"],
            "source_artifact_id": self.dataset_source["source_artifact_id"], "source_sha256": digest,
            "exploration_fingerprint": exploration_fingerprint(digest, projection),
            "filters": [], "spec": projection.to_dict(), "outcome_column": branch["outcome"],
            "predictor_columns": list(predictors), "source_predictor_columns": list(map(str, branch["predictors"])),
            "categorical_reference_levels": references, "model_family": str(self.spec["model_family"]),
            "covariance": covariance,
        }

    def materialize(self, branch, terms, covariance, owner, *, persist):
        frame, predictors, references = terms
        upload, filename, table = self.source(frame, branch["branch_id"])
        sheet = table.get("sheet_name")
        params = branch_parameters(self.family, self.spec, branch, predictors, covariance)
        return create_genesis_draft(
            self.store.root, draft_id=owner, upload_sha256=upload, filename=filename, persist=persist,
            sheet_names=(sheet,) if sheet else (), transpose=table.get("transpose", False),
            columns=tuple(map(str, frame.columns)), model_params=params,
            exploration_context=self.context(branch, predictors, references, covariance),
            notebook_provenance=self.draft.bindings.get("notebook_provenance"),
        )

    @staticmethod
    def comparable_fit(draft):
        from ...lineage.pipeline_drafts import executable_payload, schema_hash

        graph = draft["graph"]
        *sources, model = graph["nodes"]
        params = dict(model)
        if params.pop("editable_schema_hash") != schema_hash(params.pop("editable_schema")):
            raise WorkflowExecutionError("The prior fit has a damaged editor schema.")
        return {**executable_payload(draft), "graph": {**graph, "nodes": [*sources, params]}}

    def previous_run(self, expected, key):
        from ..server_run_artifacts import verify_draft_execution
        from ...lineage.pipeline_drafts import same_draft_origin
        from ...research_contracts import same_request

        owner = expected["draft_id"]
        with self.store.execution_lock(owner):
            previous = self.store.get(owner)
            draft = previous.draft
            run = verify_draft_execution(self.store, owner, key, previous.draft_hash, "genesis", previous=draft)
            if not run or not same_draft_origin(draft, expected):
                raise WorkflowExecutionError("The prior fit belongs to another workflow.")
            if not same_request(self.comparable_fit(draft), self.comparable_fit(expected)):
                raise WorkflowExecutionError("The prior fit differs from the reviewed inputs or model.")
            return run

    def estimate(self, stored, branch_id, *, replay):
        key = f"{self.draft.workflow_id}:{self.step_id}:{branch_id}"
        if replay:
            from ..pinned_run_directory import PinnedRunError

            try:
                run_id = self.previous_run(stored.draft, key)
            except (KeyError, TypeError, ValueError, OSError, PinnedRunError) as exc:
                raise WorkflowExecutionError(f"Invalid previous branch fit: {exc}") from exc
        else:
            try:
                result = execute_genesis_draft(
                    stored.draft["draft_id"], self.store.root, self.store, stored,
                    validated_draft_hash=stored.draft_hash, execution_mode="genesis",
                    idempotency_key=key, dataset_source=self.dataset_source,
                )
            except ExecutionValidationError as exc:
                raise WorkflowExecutionError(
                    f"{self.family.family} Draft validation failed for {branch_id}: {exc.checks}"
                ) from exc
            run_id = str(result["run_id"])
        manifest = _wait_for_run(self.store.root, run_id)
        run_root = self.store.root / "runs" / run_id
        if manifest.get("status") != "completed":
            message = f"{self.family.family} branch {branch_id} did not complete" + _recorded_run_error(run_root)
            if replay or manifest.get("status") != "failed":
                raise WorkflowExecutionError(message)
            raise StepComputationFailed(message, refused=_blocking_issue(run_root).get("code") not in _UNEXPLAINED_FAILURES)
        if self.family.requires_branch_figures:
            from ...figure_plans import ensure_figures

            ensure_figures(run_root)
        return run_root

    def execute(self, source_frame, branch, owner, *, replay):
        branch_id = str(branch["branch_id"])
        label = f"{self.family.family} branch {branch_id}"
        frozen = frozen_branch_spec(self.spec, branch, self.family)
        try:
            terms = expand_branch_terms(source_frame, branch)
        except ModelTermError as exc:
            raise WorkflowExecutionError(f"{label} derived terms: {exc}") from exc
        frame, predictors, references = terms
        if self.family.validate_branch_frame is not None:
            self.family.validate_branch_frame(frame, {
                **branch, "model_options": dict(self.spec.get("model_options") or {}),
            })
        stored = self.materialize(branch, terms, frozen["covariance"], owner, persist=not replay)
        run = self.estimate(stored, branch_id, replay=replay)
        entries, ids, digest = branch_evidence(run, self.family, frozen, predictors, label)
        model_id = self.family.expected_artifacts[0]
        return {
            "branch_id": branch_id, "run_id": run.name, "model_id": None if frozen.get("by_group") else model_id,
            "inference_kernel_sha256": digest, "result_sha256": model_result_digest(entries),
            **_branch_inputs(self.draft, self.step_id, branch_id, run, model_id, entries),
            "artifact_ids": ids, "branch_spec": frozen, "predictor_columns": list(predictors),
            "term_groups": _declared_branch_term_groups(branch, frame, predictors, references),
        }


def _execute_model_genesis_branches(
    root: Path,
    draft: WorkflowDraft,
    lineage: Mapping[str, str],
    source_frame: pd.DataFrame,
    step: Any,
) -> WorkflowStepResult:
    request = _GenesisStep.resolve(root, draft, lineage, step)
    branches = request.spec["branches"]
    owners, receipts = _branch_owners(request.store, draft.workflow_id, request.step_id, branches)
    outputs = [request.execute(source_frame, branch, owners[branch["branch_id"]], replay=branch["branch_id"] in receipts)
               for branch in branches]
    return WorkflowStepResult(
        artifact_ids=[f"{item['run_id']}:{key}" for item in outputs for key in item["artifact_ids"]],
        row_counts={"source": len(source_frame)},
        payload={"branches": outputs},
    )


def _declared_branch_term_groups(
    branch: Mapping[str, Any],
    branch_frame: pd.DataFrame,
    branch_predictors: list[str],
    references: Mapping[str, Any],
) -> dict[str, dict[str, list[str]]]:
    """Map only a branch's declared source terms to its fitted columns."""

    groups: dict[str, dict[str, list[str]]] = {
        "linear": {},
        "categorical": {},
        "polynomial": {},
    }
    available = set(branch_predictors)
    for column in [str(item) for item in branch.get("predictors", []) or []]:
        if column in available:
            groups["linear"][column] = [column]
    for column in [str(item) for item in branch.get("categorical", []) or []]:
        reference = references.get(column)
        if reference is None or column not in branch_frame.columns:
            continue
        levels = branch_frame[column].dropna().unique().tolist()
        levels.sort(key=lambda value: (str(type(value)), value))
        terms = [
            dummy_column_name(column, level)
            for level in levels
            if level != reference and dummy_column_name(column, level) in available
        ]
        if terms:
            groups["categorical"][column] = terms
    for entry in branch.get("polynomials", []) or []:
        if not isinstance(entry, Mapping):
            continue
        column = entry.get("column")
        degree = entry.get("degree")
        if not isinstance(column, str) or isinstance(degree, bool) or not isinstance(degree, int):
            continue
        terms = [
            polynomial_column_name(column, power)
            for power in range(2, degree + 1)
            if polynomial_column_name(column, power) in available
        ]
        if terms:
            groups["polynomial"][column] = terms
    return groups


_dependent_model_branch = comparison_data.dependent_model_branch


def _branch_covariance(branch_spec: Mapping[str, Any]) -> str:
    """The covariance estimator the completed branch was actually fitted under.

    Fails closed rather than defaulting. Silently refitting under `unadjusted`
    is what produced a joint test whose p-value belonged to a model the user
    never estimated, while carrying that model's provenance.
    """

    covariance = branch_spec.get("covariance")
    if not isinstance(covariance, str) or not covariance:
        raise WorkflowExecutionError(
            "completed model branch does not record its covariance estimator, so "
            "post-estimation inference cannot reproduce it"
        )
    if covariance not in {"unadjusted", "robust", "hc3", "clustered"}:
        raise WorkflowExecutionError(
            f"completed model branch has an unsupported covariance estimator: {covariance}"
        )
    return covariance


def _refit_completed_ols_branch(
    source_frame: pd.DataFrame,
    branch: Mapping[str, Any],
) -> tuple[Any, list[str], pd.DataFrame]:
    """Reconstruct the completed OLS design and covariance from source data."""

    branch_spec = branch.get("branch_spec")
    if not isinstance(branch_spec, Mapping):
        raise WorkflowExecutionError("completed model branch lacks a branch specification")
    try:
        branch_frame, predictor_columns, _references = expand_branch_terms(
            source_frame,
            branch_spec,
        )
    except ModelTermError as exc:
        raise WorkflowExecutionError(
            f"completed model branch cannot be reconstructed: {exc}"
        ) from exc
    expected = branch.get("predictor_columns")
    if not isinstance(expected, list) or predictor_columns != [str(item) for item in expected]:
        raise WorkflowExecutionError(
            "completed model branch design no longer matches its declared provenance"
        )
    covariance = _branch_covariance(branch_spec)
    if branch_spec.get("by_group"):
        raise WorkflowExecutionError(
            "this post-estimation step refits one model, but the branch was estimated separately by "
            f"{branch_spec['by_group']}; its group-difference tests are already in the result"
        )
    if covariance == "hac":
        raise WorkflowExecutionError(
            "this post-estimation step refits the model and does not support HAC (Newey-West) "
            "standard errors yet; joint tests on the fitted model's inference kernel do"
        )
    cluster_col: str | None = None
    if covariance == "clustered":
        entity_col = branch_spec.get("entity_col")
        if not isinstance(entity_col, str) or not entity_col:
            raise WorkflowExecutionError(
                "clustered post-estimation requires the branch's cluster column"
            )
        cluster_col = entity_col
    try:
        _normalized, plain_fit = run_ols(
            branch_frame,
            str(branch_spec["outcome"]),
            predictor_columns,
            robust=covariance == "robust",
            model_id=OLS_MODEL_ID,
            cluster_col=cluster_col,
            covariance=covariance,
            dataset_snapshot={"postestimation_refit_of_branch": str(branch.get("branch_id"))},
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise WorkflowExecutionError(
            f"completed model branch cannot be refit for post-estimation: {exc}"
        ) from exc
    model_frame = branch_frame.copy()
    if not model_frame.index.is_unique:
        model_frame.index = pd.RangeIndex(len(model_frame), name="__ols_position__")
    row_labels = getattr(plain_fit.model.data, "row_labels", None)
    if row_labels is None:
        raise WorkflowExecutionError("completed model does not expose its analysis sample")
    try:
        analysis_frame = model_frame.loc[row_labels].copy()
    except (KeyError, TypeError, ValueError) as exc:
        raise WorkflowExecutionError(
            "completed model analysis sample cannot be recovered from immutable source data"
        ) from exc
    if len(analysis_frame) != int(plain_fit.nobs):
        raise WorkflowExecutionError(
            "completed model analysis sample does not match its fitted observation count"
        )
    groups = (
        analysis_frame[cluster_col].to_numpy(copy=True) if cluster_col is not None else None
    )
    try:
        fitted = apply_ols_covariance(plain_fit, covariance, groups=groups)
    except ValueError as exc:
        raise WorkflowExecutionError(
            f"completed model covariance cannot be reproduced: {exc}"
        ) from exc
    return fitted, predictor_columns, analysis_frame


def _fitted_term_positions(fitted: Any, terms: list[str]) -> list[int]:
    names = [str(item) for item in getattr(fitted.model, "exog_names", [])]
    positions: list[int] = []
    for term in terms:
        fitted_name = quote_column(term)
        try:
            positions.append(names.index(fitted_name))
        except ValueError as exc:
            raise WorkflowExecutionError(
                f"completed model is missing the declared coefficient term: {term}"
            ) from exc
    return positions


def _selected_model_terms(branch: Mapping[str, Any], selectors: list[Any]) -> list[str]:
    groups = branch.get("term_groups")
    if not isinstance(groups, Mapping):
        raise WorkflowExecutionError("completed model branch lacks declared term groups")
    selected: list[str] = []
    for selector in selectors:
        if not isinstance(selector, Mapping):
            raise WorkflowExecutionError("joint F test selector is invalid")
        kind = str(selector.get("kind"))
        column = str(selector.get("column"))
        by_column = groups.get(kind)
        terms = by_column.get(column) if isinstance(by_column, Mapping) else None
        if not isinstance(terms, list) or not terms:
            raise WorkflowExecutionError(
                "joint F test selector is not declared by the completed model branch: "
                f"{kind}:{column}"
            )
        selected.extend(str(item) for item in terms)
    return list(dict.fromkeys(selected))


def _branch_kernel(root: Path, branch: Mapping[str, Any], *, step=None, observed=None) -> dict[str, Any]:
    """The inference kernel the completed model branch's run persisted."""
    spec = branch.get("branch_spec") if isinstance(branch.get("branch_spec"), Mapping) else {}
    if spec.get("by_group"):
        raise WorkflowExecutionError(
            f"the branch was estimated separately by {spec['by_group']}, one result per group; its "
            "group-difference tests are in the result, and a test within one group names that group's model"
        )
    if step is not None:
        comparison_data.branch_model_inputs(root, branch, step.operation_id, observed=observed)
    directory = root / "runs" / str(branch["run_id"]) / "model_results" / "inference_kernels"
    paths = sorted(directory.glob("*.json")) if directory.is_dir() else []
    if len(paths) != 1:
        raise WorkflowExecutionError(
            "the completed model branch has no single inference kernel; rerun the branch to test it"
        )
    if paths[0].stem != branch.get("model_id"):
        raise WorkflowExecutionError("the branch kernel identity does not match its model owner")
    return comparison_data.load_completed_kernel(
        directory.parent.parent, paths[0].stem, expected_digest=branch.get("inference_kernel_sha256"))


def required_branch_figures(predictors: Iterable[str]) -> set[str]:
    """Residual and fitted plots the branch's own predictors imply.

    This gate used to name one exercise's columns and special-case one of
    its branch ids, so a correct single-predictor branch under any other
    name was rejected for "missing diagnostics".
    """

    from ...figure_plans import PREDICTOR_FIGURES, predictor_figure_id

    return {predictor_figure_id(kind, predictor) for predictor in predictors for kind in PREDICTOR_FIGURES}


def _wait_for_run(root: Path, run_id: str, *, timeout_seconds: float = 1800.0) -> dict:
    from ...domain import TERMINAL_RUN_STATUSES
    from ..run_lifecycle import observed_manifest

    deadline = time.monotonic() + timeout_seconds
    path = root / "runs" / run_id
    while time.monotonic() < deadline:
        if (path / "run_manifest.json").is_file():
            manifest = observed_manifest(path)
            if manifest.get("status") in TERMINAL_RUN_STATUSES:
                return manifest
        time.sleep(0.1)
    raise WorkflowExecutionError(f"run did not reach a terminal state: {run_id}")


_UNEXPLAINED_FAILURES = frozenset({None, "WORKFLOW_FAILED"})


def _blocking_issue(run_root: Path) -> dict[str, Any]:
    """The issue that stopped a failed run: its first blocker, or in an older record its first entry with words."""
    try:
        errors = read_json(run_root / "errors.json")
    except (OSError, ValueError):
        return {}
    entries = (errors.get("issues") or errors.get("errors")) if isinstance(errors, dict) else errors
    found = [entry if isinstance(entry, dict) else {"message": entry} for entry in entries if entry] if isinstance(entries, list) else []
    worded = [entry for entry in found if isinstance(entry.get("message"), str) and entry["message"].strip()]
    return next((entry for entry in worded if entry.get("severity") == "BLOCKER"), worded[0] if worded else {})


def _recorded_run_error(run_root: Path) -> str:
    """Why a failed run stopped, bounded, or nothing."""
    message = str(_blocking_issue(run_root).get("message", "")).strip()
    return ": " + message[:300] if message else ""


def branch_source_columns(branch_spec, branch, family_source_columns) -> tuple[str, ...]:
    """Each source column a branch reads, once, in first-use order: a column may play two roles, such as an LMM's
    time column that is also a fixed predictor."""
    columns = branch_spec.get("context_columns") or (
        str(branch["outcome"]), *[str(c) for c in branch["predictors"]], *family_source_columns)
    return tuple(dict.fromkeys(str(column) for column in columns))

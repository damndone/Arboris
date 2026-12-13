"""Read-only policy and exact request checks for one plan version."""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from stat import S_ISREG
from typing import Any

from .bounds import head

from ..contracts.common.errors import OperationValidationError
from ..graph_model import Graph, NodeKind
from ..graph_store import GraphStore
from ..lineage.node_write_validation import build_rerun_operation_context
from . import permissions
from .chains import ChainStore, session_owns_chain
from .context_compiler import registered_artifact_records
from .operation_definitions import UnknownOperationError
from .operations import OperationRegistry
from .permission_config import project_permission_rules
from .plans import MAX_STEPS, Plan, PlanProposalRef, PlanStep
from .proposals import ProposalRevision, ProposalStore


class PlanBindingError(ValueError):
    """An exact request or its current source could not be verified."""


_SOURCE_BYTES = 1_000_000
SOURCE_CHECK_CELLS = 500_000
_SOURCE_READS = 4
_DIGEST = re.compile(r"[0-9a-f]{64}")
_CONTEXT_FIELDS = ("context_version", "context_fingerprint", "active_head_run_id", "owner_resolution")
PROJECT_OPERATION_DENIED = "PROJECT_OPERATION_DENIED"
WORKFLOW_STEP_OPERATIONS_REQUIRED = "WORKFLOW_STEP_OPERATIONS_REQUIRED"


@dataclass(frozen=True)
class RegisteredSource:
    run_id: str
    node_ref: str
    artifact_id: str
    sha256: str
    path: Path

    def view(self) -> dict[str, str]:
        return {"run_id": self.run_id, "node_ref": self.node_ref, "artifact_id": self.artifact_id, "sha256": self.sha256}

    @property
    def schema_sidecar(self) -> Path:
        from ..data_operations.frames import _schema_sidecar_path

        return _schema_sidecar_path(self.path)

    def file_generation(self) -> str | None:
        """Identify an unchanged regular source with no unbound type schema."""
        try:
            self.schema_sidecar.lstat()
        except FileNotFoundError:
            value = self.path.lstat()
            if S_ISREG(value.st_mode):
                return ":".join(str(part) for part in (
                    value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns, value.st_ctime_ns,
                ))
        return None


@dataclass(frozen=True)
class RegisteredWorkflowContext:
    source: RegisteredSource
    graph: Graph
    records: list[dict[str, Any]]


def registered_workflow_context(root: Path, target: dict[str, Any]) -> RegisteredWorkflowContext:
    """Resolve the dataset and retain the exact graph and index used to identify it."""
    run_id, node_ref = target["run_id"], target["node_ref"]
    runs = root.resolve() / "runs"
    run_root = runs / run_id
    if (Path(run_id).name != run_id or run_id.startswith(".") or "\\" in run_id
            or run_root.resolve() != run_root):
        raise PlanBindingError("The dataset run is outside the project run directory.")
    graph = GraphStore(runs).read(run_id)
    if graph.run_id != run_id:
        raise PlanBindingError("The dataset graph does not belong to this run.")
    node = graph.nodes[node_ref]
    if node.id != node_ref or node.kind != NodeKind.DATASET_STAGE:
        raise PlanBindingError("The request does not target a dataset stage.")
    records = registered_artifact_records(run_root)
    if node.payload_ref:
        matches = [item for item in records if item.get("path") == node.payload_ref]
    else:
        matches = [item for item in records if node_ref in {"stage:raw", "stage:source"}
                   and item.get("artifact_type") == "raw_data"
                   and str(item.get("path") or "").startswith("raw_snapshot/")]
    if len(matches) != 1:
        raise PlanBindingError("The dataset stage needs one registered source artifact.")
    item = matches[0]
    artifact_id, digest = item.get("artifact_id"), item.get("sha256")
    if (not isinstance(artifact_id, str) or not artifact_id or not isinstance(digest, str)
            or not _DIGEST.fullmatch(digest) or sum(r.get("artifact_id") == artifact_id for r in records) != 1):
        raise PlanBindingError("The dataset artifact needs an unambiguous registered digest.")
    path = (run_root / item["path"]).resolve()
    if not path.is_relative_to(run_root) or not path.is_file():
        raise PlanBindingError("The registered dataset artifact is unavailable in its run directory.")
    source = RegisteredSource(run_id, node_ref, artifact_id, digest, path)
    return RegisteredWorkflowContext(source, graph, records)


def registered_workflow_source(root: Path, target: dict[str, Any]) -> RegisteredSource:
    """Read the graph and registered digest without opening observation rows."""
    return registered_workflow_context(root, target).source


def operation_ids(proposal: ProposalRevision) -> list[str]:
    if proposal.operation_id == "operation.multi_step":
        return [str(step.get("operation_id", "")) for step in proposal.changes.get("steps") or ()
                if isinstance(step, dict)]
    return [proposal.operation_id]


def resolve_proposal(repository, session_id: str, ref: PlanProposalRef, *, prepared_only: bool = False) -> ProposalRevision:
    store = ProposalStore(repository.root, create=False)
    try:
        proposal = store.latest_revision(ref.proposal_id)
        if (proposal.session_id != session_id or not session_owns_chain(repository, session_id=session_id,
                                                                       chain_id=proposal.chain_id)):
            raise PlanBindingError("The proposal does not belong to this conversation.")
        if PlanProposalRef.of(proposal) != ref or not proposal.has_valid_fingerprint():
            raise PlanBindingError("The referenced proposal revision or fingerprint has changed. Bind the current revision.")
        allowed_statuses = {"plan_prepared"} if prepared_only else {"plan_prepared", "pending"}
        if store.latest_status(ref.proposal_id) not in allowed_statuses:
            raise PlanBindingError("The referenced proposal has already been decided. Bind a new proposal for new work.")
    except (KeyError, OSError, TypeError) as exc:
        raise PlanBindingError("The referenced proposal is unavailable.") from exc
    return proposal


def _check(level, status, code, message, **details):
    return {"level": level, "status": status, "code": code, "message": message, **details}


def _status(checks):
    states = {check["status"] for check in checks}
    return "blocked" if "blocked" in states else "deferred" if "deferred" in states else "ready"


def _bounded_frame(root, source, cache):
    if source in cache:
        return cache[source]
    size = source.path.stat().st_size
    if len(cache) >= _SOURCE_READS or size > _SOURCE_BYTES:
        return None
    if source.path.suffix.lower() in {".parquet", ".pq"}:
        from pyarrow.parquet import ParquetFile

        metadata = ParquetFile(source.path).metadata
        uncompressed = sum(metadata.row_group(index).total_byte_size for index in range(metadata.num_row_groups))
        if uncompressed > 2 * _SOURCE_BYTES or metadata.num_rows * metadata.num_columns > SOURCE_CHECK_CELLS:
            return None
    elif source.path.suffix.lower() != ".csv":
        return None

    from ..statistical_exploration import resolve_statistical_source

    context, frame = resolve_statistical_source(root, source_run_id=source.run_id, source_node_id=source.node_ref,
                                                 source_artifact_id=source.artifact_id)
    if context["source_sha256"] != source.sha256:
        raise PlanBindingError("The registered dataset contents changed during preflight.")
    cache[source] = frame
    return frame


def _automatic_exploration_group(operation_id, spec):
    if operation_id != "statistical.explore" or "plots" in spec:
        return None
    from ..statistical_exploration import GROUPABLE_OPERATIONS

    options = spec.get("options") or {}
    column = options.get("group_by")
    if (spec["operation"] in GROUPABLE_OPERATIONS and options.get("group_values") is None
            and isinstance(column, str)):
        return column
    return None


def _check_automatic_exploration_groups(frame, column):
    from ..combinators.by_group import ByGroupRefusal, check_group_cardinality

    try:
        check_group_cardinality(frame, column)
    except ByGroupRefusal as exc:
        message = exc.message
        if exc.code == "TOO_MANY_GROUPS":
            message += " Remove options.group_by for a pooled summary or select options.group_values."
        raise OperationValidationError(message) from exc


def _subset_values(frame, spec):
    from ..data_operations.common import check_subset_filters

    return check_subset_filters(frame, spec)


def _network_roles(frame, spec):
    from .network_capability import check_network_bindings

    return check_network_bindings(frame, spec)


def _numeric_derivation(frame, spec):
    import pandas as pd
    from ..data_v2 import numeric_traits

    for recipe in spec["recipes"]:
        for name in recipe["input_columns"]:
            if name not in frame:
                return None
            values = frame[name]
            profile = numeric_traits(values)
            if profile is None:
                numeric = pd.to_numeric(values, errors="coerce")
                if (values.notna() & numeric.isna()).any():
                    raise ValueError(f"numeric derivation input is not numeric: {name}")
                positive = not (numeric <= 0).any()
            else:
                positive = profile.positive or not profile.observed
            if recipe["operator"] == "natural_log" and not positive:
                raise ValueError(f"natural_log requires strictly positive values: {name}")
    return "Numeric inputs and log domains checked. Output finiteness is checked during execution."


def _feature_input(frame, spec):
    import pandas as pd

    if spec["output"] in frame:
        raise ValueError(f"Feature output {spec['output']} already exists. Choose a new column.")
    parameters = spec["parameters"]
    recipe = spec["recipe_operation_id"]
    if recipe in {"log", "ratio"}:
        name = parameters["input" if recipe == "log" else "denominator"]
        if name not in frame:
            raise ValueError(f"Missing feature input {name}")
        values = pd.to_numeric(frame[name], errors="coerce")
        if values.isna().any() or (values <= 0 if recipe == "log" else values == 0).any():
            raise ValueError(f"Invalid {recipe} input {name}. Check missing values and the transformation domain.")
    return "Feature inputs and output binding checked. Results are not materialized."


def _transform(operation):
    from ..data_operation_registry import get_data_operation

    if operation.startswith("data."):
        return get_data_operation(operation.removeprefix("data."))


def _check_transform(operation, spec, frame, root, cache):
    entry = _transform(operation)
    right = None
    if entry.secondary_input:
        if not root:
            return False
        try:
            source = registered_workflow_source(root, {"run_id": spec["secondary_run_id"],
                                                        "node_ref": spec["secondary_node_id"]})
            if source.artifact_id != spec["secondary_artifact_id"]:
                raise ValueError("The declared secondary artifact does not belong to the selected dataset.")
            if source.schema_sidecar.exists() or source.schema_sidecar.is_symlink():
                return False
            right = _bounded_frame(root, source, cache)
        except (KeyError, OSError) as exc:
            raise ValueError("Choose a registered secondary dataset in the project.") from exc
        if right is None:
            return False
    parameters = entry.parameters_of(spec)
    parameters.pop("source_artifact_fingerprint", None)
    entry.check_input(frame, parameters, right)
    return True


_SOURCE_CHECKS = {"data.subset": _subset_values, "network.centrality": _network_roles,
                  "data.feature_recipe": _feature_input, "statistical.derive_numeric": _numeric_derivation}


def check_test_bindings(frame, operation, spec):
    if (not operation.startswith("test.") or "source" in spec or spec.get("by_group")
            or frame.size > SOURCE_CHECK_CELLS):
        return None
    from ..statistical_tests import TEST_FAMILIES

    family = TEST_FAMILIES.get(operation.removeprefix("test."))
    if family and family.source_check:
        try:
            return family.source_check(frame, spec)
        except ValueError as exc:
            raise OperationValidationError(str(exc)) from exc


def _input_request(operation, spec):
    return {"operation_id": operation, "input_mode": spec.get("input_mode"),
            "column_bindings": spec.get("column_bindings"), "options": spec.get("options")}


def _recipe_inputs(outputs, step_id, dependencies, declaration, spec):
    """Track only columns that the runtime can recreate in topological order."""
    inherited = set().union(*(outputs.get(key, ()) for key in dependencies))
    outputs[step_id] = (inherited | {r["output_name"] for r in spec["recipes"]}
                        if declaration.replayable_by_recipe else inherited)
    return inherited


def preflighted_steps(checks):
    """Skip only verified or upstream-dependent inputs in the second pack review."""
    return {item.get("workflow_step_id", item.get("step_id")) for item in checks
            if item["status"] == "passed" or item["code"] == "UPSTREAM_SOURCE_PENDING"}


def check_direct_inputs(frame, steps, *, project_root=None, target=None):
    """Reject invalid direct bindings and identify operations that need no second pack review."""
    from types import SimpleNamespace

    items = [SimpleNamespace(**{"depends_on": (), **s}) if isinstance(s, dict) else s for s in steps]
    checks = []
    check_workflow_inputs(items, frame, checks, project_root=project_root, target=target, direct=True)
    reject_blocked_inputs(checks)
    return preflighted_steps(checks)


def reject_blocked_inputs(checks):
    for item in checks:
        if item["status"] == "blocked":
            raise OperationValidationError(
                f"workflow step {item['workflow_step_id']} ({item['operation_id']}) blocked: {item['message']}"
            )


def _workflow_checks(root, proposal, checks, cache, *, completion=None):
    from .workflow import compile_workflow

    source = registered_workflow_source(root, proposal.target)
    if source.artifact_id != proposal.target["artifact_id"]:
        raise PlanBindingError("The registered artifact is no longer owned by the selected dataset stage.")
    digest = proposal.preconditions.get("source_artifact_fingerprint")
    if digest is not None and digest != source.sha256:
        raise PlanBindingError("The registered dataset digest changed since the proposal was prepared.")
    if digest is None:
        checks.append(_check("L0", "deferred", "SOURCE_DIGEST_UNBOUND",
                             "This proposal does not pin a dataset digest. Prepare a new exact request to bind the data."))
    if len(proposal.changes["steps"]) > MAX_STEPS:
        checks.append(_check("L1", "deferred", "WORKFLOW_CHECK_LIMIT",
                             f"Plan preflight checks at most {MAX_STEPS} operations per workflow."))
        return source, None
    sidecar = source.schema_sidecar
    if sidecar.exists() or sidecar.is_symlink():
        checks.append(_check("L0", "deferred", "SOURCE_SCHEMA_UNBOUND",
                             "The dataset has an auxiliary type schema outside the proposal's source digest."))
        frame = None
    else:
        frame = _bounded_frame(root, source, cache)
    draft = compile_workflow(
        workflow_id="plan-preflight", target=proposal.target, preconditions=proposal.preconditions,
        steps=proposal.changes["steps"], available_columns=list(frame.columns) if frame is not None else None,
    )
    checks.append(_check("L0", "passed", "WORKFLOW_SPEC_CHECKED",
                         "The workflow parameter and dependency declarations passed the registered contract."
                         if frame is None else
                         "The workflow parameter declarations passed the registered contract and source column checks."))
    if completion and completion.get("scope", "analysis") == "analysis":
        from .report_sources import validate_plan_report_sources
        from .workflow import WorkflowExecutionError

        try:
            validate_plan_report_sources(root, proposal.target, [item.to_dict() for item in draft.steps])
        except WorkflowExecutionError as exc:
            checks.append(_check("L0", "blocked", "PLAN_REPORT_RESULT_REFS_REQUIRED", str(exc)[:600],
                                 operation_id="report.compose"))
            return source, draft
    check_workflow_inputs(draft.steps, frame, checks, project_root=root, target=proposal.target, cache=cache)
    return source, draft


def input_check_kind(op):
    """Declare the additional check available on a bounded, direct input; only a receipt can say it passed."""
    from ..native_research import NATIVE_RESEARCH_OPERATIONS
    from ..statistical_tests import TEST_FAMILIES
    from .p7_pack_registry import P7_REQUEST_SCHEMAS, p7_pack_registry
    from .workflow_capability_adapters import get_workflow_capability_adapter
    from .workflow_contracts import WORKFLOW_STEP_SPEC_CONTRACTS

    if op in _SOURCE_CHECKS:
        return "source_bindings"
    if op in P7_REQUEST_SCHEMAS and p7_pack_registry.get(op).has_input_preflight:
        return "pack_validator" if WORKFLOW_STEP_SPEC_CONTRACTS[op].consumes_input_frame else "pack_parameters"
    test = TEST_FAMILIES.get(op.removeprefix("test.")) if op.startswith("test.") else None
    if test is not None and test.preflight is not None:
        return "test_validator"
    if op in NATIVE_RESEARCH_OPERATIONS:
        return "native_size_limit"
    contract = WORKFLOW_STEP_SPEC_CONTRACTS[op]
    if contract.model_reference_fields or contract.reference_resolver_key == "workflow.model_branch":
        return "model_binding"
    if contract.percentile_inputs:
        return "percentile_evidence"
    if contract.reference_resolver_key == "workflow.step_artifacts":
        return "report_evidence"
    if (entry := _transform(op)) and entry.check_input:
        return "secondary_source" if entry.secondary_input else "transform_input"
    key = contract.capability_adapter
    if key and get_workflow_capability_adapter(key).preflight is not None:
        return "adapter_columns"
    if contract.produces_model_branches:
        return "family_dependent"
    if op == "statistical.explore":
        return "group_limit_if_applicable"
    return "deferred"


def check_native_input(operation_id, spec, frame, project_root):
    from ..native_research import validate_native_research_size

    validate_native_research_size(operation_id, spec, len(frame))
    if operation_id == "prediction.native_forest_apply" and project_root is not None:
        from ..services.native_prediction_apply import preview_saved_forest

        preview_saved_forest(project_root, frame, spec["options"])


def check_workflow_inputs(steps, frame, checks, *, project_root=None, target=None, cache=None, direct=False) -> set[str]:
    """Check normalized steps once, returning only roles bound to the original source."""
    from importlib.util import find_spec

    from .p7_pack_registry import p7_pack_registry
    from .plan_model_inputs import check_model_bindings, check_model_inputs
    from .postestimation_steps import check_model_owner
    from .workflow import WorkflowExecutionError
    from .workflow_capability_adapters import get_workflow_capability_adapter, preflight_statistical
    from .workflow_contract_parts.graph import _spec_columns
    from .workflow_contracts import WORKFLOW_STEP_SPEC_CONTRACTS

    cache = {} if cache is None else cache
    groups_checked = set()
    original_columns = set()
    recipe_columns: dict[str, set[str]] = {}
    source_preserving_recipes: set[str] = set()
    for item in steps:
        op, spec = item.operation_id, item.spec
        declaration = WORKFLOW_STEP_SPEC_CONTRACTS[op]
        fields = [] if direct else [f"{field}.{name}" if name else field
                  for field, value in spec.items() if field not in {"source", "source_artifact_fingerprint"}
                  for name in (value if isinstance(value, dict) and value else [""])]
        bound = _spec_columns(op, spec)
        replayed = _recipe_inputs(recipe_columns, item.step_id, item.depends_on, declaration, spec)
        uses_recipe = not bound.isdisjoint(replayed)
        source = spec.get("source")
        if source is None or source["from_step"] in source_preserving_recipes:
            original_columns.update(bound - replayed)
            if declaration.replayable_by_recipe:
                source_preserving_recipes.add(item.step_id)
        columns, columns_omitted = head([] if direct else sorted(bound), 32)
        parameter_fields, fields_omitted = head(sorted(fields), 32)
        details = {"operation_id": op, "workflow_step_id": item.step_id,
                   "columns": [str(column)[:160] for column in columns],
                   **({"columns_omitted": columns_omitted} if columns_omitted else {}),
                   "parameter_fields": [str(field)[:160] for field in parameter_fields],
                   **({"parameter_fields_omitted": fields_omitted} if fields_omitted else {})}
        adapter = get_workflow_capability_adapter(declaration.capability_adapter) if declaration.capability_adapter else None
        if not direct and adapter and adapter.required_module and find_spec(adapter.required_module) is None:
            checks.append(_check("L1", "blocked", "OPTIONAL_DEPENDENCY_MISSING",
                                 f"{op} needs the {adapter.required_module} module. Use an environment with it available.",
                                 **details))
            continue
        kind = input_check_kind(op)
        if kind == "model_binding" and declaration.model_reference_fields:
            try:
                ready = check_model_owner(project_root, (target or {}).get("run_id"), declaration, item.step_id, spec)
            except (ValueError, OperationValidationError, WorkflowExecutionError) as exc:
                checks.append(_check("L1", "blocked", "OWNER_CHECK_FAILED", str(exc)[:600], **details))
                continue
            if ready:
                checks.append(_check("L1", "passed", "MODEL_OWNER_CHECKED",
                                     "Declared model files are present. Fit identity and sample are checked at execution.",
                                     **details))
                continue
        if kind == "report_evidence" and not item.depends_on:
            references = any(spec.get(key) for key in ("result_refs", "specification_curve", "research_review"))
            checks.append(_check("L1", "deferred", "REPORT_EVIDENCE_PENDING",
                                 "Check saved evidence against the selected run." if references else
                                 "Bind earlier results or verify report sources before an analysis delivery.", **details))
            continue
        if source is not None or uses_recipe or kind in {"model_binding", "percentile_evidence", "report_evidence"}:
            checks.append(_check("L1", "deferred", "UPSTREAM_SOURCE_PENDING",
                                 "Bindings checked. The referenced input or model evidence is still needed.", **details))
            continue
        if kind != "pack_parameters" and (
                frame is None or (kind not in {"native_size_limit", "adapter_columns"} and frame.size > SOURCE_CHECK_CELLS
                                  and not (direct and kind == "group_limit_if_applicable"))):
            checks.append(_check("L1", "deferred", "SOURCE_CHECK_DEFERRED",
                                 "This dataset is outside the bounded source scope of plan preflight.", **details))
            continue
        request = _input_request(op, spec)
        message = None
        try:
            column = _automatic_exploration_group(op, spec)
            if column is not None and column in frame:
                if column not in groups_checked:
                    _check_automatic_exploration_groups(frame, column)
                    groups_checked.add(column)
                message = "Automatic grouping is within the registered group limit."
            elif kind == "source_bindings" and not spec.get("by_group") and all(column in frame for column in bound):
                message = _SOURCE_CHECKS[op](frame, spec)
            elif kind in {"transform_input", "secondary_source"}:
                if not _check_transform(op, spec, frame, project_root, cache):
                    checks.append(_check("L1", "deferred", "SECONDARY_SOURCE_PENDING",
                                         "The registered second input is required for schema and key checks.", **details))
                    continue
                message = "The source bindings passed the transformation's declared input checks."
            elif kind == "pack_parameters":
                p7_pack_registry.get(op).preflight_inputs(None, request)
                checks.append(_check("L1", "passed", "PARAMETERS_CHECKED",
                                     "The parameter-only operation accepted the declared design.", **details))
                continue
            elif kind == "pack_validator":
                p7_pack_registry.get(op).preflight_inputs(frame, request)
                message = "The pack's declared input checks passed. Additional checks may run during execution."
            elif direct and kind != "native_size_limit":
                check_test_bindings(frame, op, spec)
                if declaration.produces_model_branches and not spec.get("by_group"):
                    check_model_bindings(frame, spec)
                continue
            elif (kind in {"test_validator", "adapter_columns"} and not spec.get("by_group")
                  and all(column in frame for column in bound)):
                adapter.preflight(frame, adapter.validate_request(op, request))
                message = check_test_bindings(frame, op, spec) or (
                    "The adapter accepted the input dimensions and column roles. Estimability is checked at execution.")
                if kind == "test_validator":
                    preflight_statistical(frame, request)
                    message = "The test family's data validator accepted the bound parameters and source values."
            elif kind == "native_size_limit":
                check_native_input(op, spec, frame, project_root)
                message = "The native operation's size policy accepted the bound parameters and row count."
            elif kind == "family_dependent":
                message = check_model_inputs(frame, spec)
        except (ValueError, OperationValidationError) as exc:
            checks.append(_check("L1", "blocked", "OWNER_CHECK_FAILED", str(exc)[:600], **details))
            continue
        if message is not None:
            checks.append(_check("L1", "passed", "OWNER_CHECK_PASSED", message, **details))
        else:
            checks.append(_check("L1", "deferred", "OWNER_CHECK_UNAVAILABLE",
                                 "This operation has no supported pre-execution data check here.", **details))
    return original_columns


def _project_deny_checks(registry, rules, step: PlanStep, proposal: ProposalRevision | None = None):
    if rules is None or not rules.deny:
        return []
    if proposal is not None:
        definition = registry.require(proposal.operation_id, proposal.operation_version)
        requests = [permissions.request_for_operation(proposal.operation_id, proposal.changes,
                                                      risk_level=definition.risk_level)]
    else:
        from .workflow_contracts import WORKFLOW_STEP_SPEC_CONTRACTS

        requests = []
        for operation_id in step.operation_ids:
            # The wrapper's class depends on workflow members the plan has yet to bind.
            if operation_id == "operation.multi_step":
                continue
            workflow_step = WORKFLOW_STEP_SPEC_CONTRACTS.get(operation_id)
            if workflow_step is not None:
                # The Agent reaches model.genesis as a workflow step, not the separate manual action.
                risk_level = workflow_step.risk_level
            else:
                versions = registry.versions(operation_id)
                if len(versions) != 1:
                    continue
                risk_level = registry.require(operation_id, next(iter(versions))).risk_level
            requests.append(permissions.request_for_operation(operation_id, {}, risk_level=risk_level))

    denied_operations = []
    for request in requests:
        if permissions.decide(permissions.Mode.AUTO, request, rules).outcome == permissions.Outcome.DENY:
            members = [part.operation_id for part in request.components
                       if permissions.decide(permissions.Mode.AUTO, part, rules).outcome == permissions.Outcome.DENY]
            denied_operations.extend(members or [request.operation_id])
    return [_check("L0", "blocked", PROJECT_OPERATION_DENIED,
                   f"The current project rules deny {operation_id}.", operation_id=operation_id)
            for operation_id in dict.fromkeys(denied_operations)]


def check_step(root: Path, repository, session_id: str, step: PlanStep, *, registry, cache,
               rules: permissions.Rules | None = None, completion=None) -> dict[str, Any]:
    checks, source, draft = [], None, None
    if step.status in {"done", "skipped", "failed"}:
        checks.append(_check("L0", "deferred", "STEP_CLOSED", "This step is already recorded as closed."))
    elif step.proposal_ref is None:
        if "operation.multi_step" in step.operation_ids:
            checks.append(_check("L0", "blocked", WORKFLOW_STEP_OPERATIONS_REQUIRED,
                                 "Ask the Agent to revise this plan with the actual workflow step operation IDs "
                                 "for operation.multi_step.", operation_id="operation.multi_step"))
        else:
            checks.append(_check("L0", "deferred", "REQUEST_UNBOUND", "No exact operation proposal is bound to this step."))
        checks.extend(_project_deny_checks(registry, rules, step))
    else:
        try:
            proposal = resolve_proposal(repository, session_id, step.proposal_ref)
            if set(operation_ids(proposal)) != set(step.operation_ids):
                raise PlanBindingError("The proposal's operations do not match this plan step's declared operations.")
            registry.require(proposal.operation_id, proposal.operation_version).validate(
                target=proposal.target, preconditions=proposal.preconditions, changes=proposal.changes)
            head = ChainStore(repository.root, create=False).resolve_active_head(proposal.chain_id)
            if head != proposal.preconditions.get("active_head_run_id"):
                raise PlanBindingError("The active chain head changed since the proposal was prepared.")
            if proposal.operation_id == "operation.multi_step":
                snapshot = build_rerun_operation_context(root / "runs", request_id="plan-preflight",
                    owner_run_id=proposal.target["run_id"], op_node_id=proposal.target["node_ref"], active_head_run_id=head)
                if any(getattr(snapshot, field) != proposal.preconditions.get(field) for field in _CONTEXT_FIELDS):
                    raise PlanBindingError("The dataset node context changed since the proposal was prepared.")
                source, draft = _workflow_checks(root, proposal, checks, cache, completion=completion)
            else:
                checks.append(_check("L1", "deferred", "OWNER_CHECK_UNAVAILABLE",
                                     "This proposal type has no supported plan preflight validator."))
            checks.extend(_project_deny_checks(registry, rules, step, proposal))
        except (PlanBindingError, OperationValidationError, UnknownOperationError) as exc:
            checks.append(_check("L0", "blocked", "REQUEST_OR_SOURCE_INVALID", str(exc)[:600]))
        except (OSError, ValueError, KeyError, TypeError):
            checks.append(_check("L0", "blocked", "SOURCE_UNAVAILABLE",
                                 "The proposal's current source, registered bytes or context could not be verified."))
    status = _status(checks)
    estimate = None
    if status != "blocked" and draft is not None and source is not None:
        from .workflow_timing import estimated_workflow_seconds

        estimate = estimated_workflow_seconds(root, draft, source)
    return {"step_id": step.step_id, "status": status, "checks": checks, "estimated_seconds": estimate,
            **({"source": source.view()} if source is not None else {})}


def check_plan(root, repository, session_id: str, plan: Plan, *, registry=None, rules=None) -> dict[str, Any]:
    """Evaluate one version against current policy with a shared source-frame cache."""
    root = Path(root)
    if rules is None:
        rules = project_permission_rules(root)
    cache = {}
    if registry is None and (rules.deny or any(step.proposal_ref is not None for step in plan.steps)):
        registry = OperationRegistry()
    steps = [check_step(root, repository, session_id, step, registry=registry, cache=cache, rules=rules,
                        completion=plan.completion)
             for step in plan.steps]
    states = {step["status"] for step in steps}
    status = "blocked" if "blocked" in states else "deferred" if "deferred" in states else "ready"
    return {"plan_id": plan.plan_id, "plan_version": plan.version, "status": status,
            "can_approve": status != "blocked", "steps": steps}

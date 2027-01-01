"""Read-only policy and exact request checks for one plan version."""
from __future__ import annotations

from pathlib import Path
from typing import Any

from ..research_contracts import SOURCE_CHECK_CELLS, input_check as _check
from ..services.operation_catalog import check_workflow_inputs, check_direct_inputs, preflighted_steps
from ..services.research_history import (
    SOURCE_REVIEW_BYTES, bounded_source_frame, registered_secondary_frame, verify_data_input_bindings,
    PlanBindingError, RegisteredSource, RegisteredWorkflowContext, registered_workflow_context, registered_workflow_source,
)
from .workflow_contracts import workflow_compilation

from ..contracts.common.errors import OperationValidationError
from ..refusals import refusal_fix
from ..lineage.node_write_validation import build_rerun_operation_context
from . import permissions
from .chains import ChainStore, session_owns_chain
from .operation_definitions import UnknownOperationError
from .operations import OperationRegistry
from .permission_config import project_permission_rules
from .plans import MAX_STEPS, Plan, PlanProposalRef, PlanStep
from ..repository.proposals import ProposalRevision, ProposalStore, operation_ids


__all__ = (
    "PlanBindingError", "RegisteredSource", "RegisteredWorkflowContext", "registered_workflow_context",
    "registered_workflow_source", "registered_secondary_frame", "operation_ids", "resolve_proposal",
    "preflighted_steps", "check_direct_inputs", "check_step", "check_plan", "PROJECT_OPERATION_DENIED",
    "WORKFLOW_STEP_OPERATIONS_REQUIRED", "SOURCE_CHECK_CELLS",
)


_SOURCE_BYTES = SOURCE_REVIEW_BYTES
_CONTEXT_FIELDS = ("context_version", "context_fingerprint", "active_head_run_id", "owner_resolution")
PROJECT_OPERATION_DENIED = "PROJECT_OPERATION_DENIED"
WORKFLOW_STEP_OPERATIONS_REQUIRED = "WORKFLOW_STEP_OPERATIONS_REQUIRED"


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
    from .plan_binding import locked_preparation

    try:
        with locked_preparation(repository, session_id, ref):
            return proposal
    except (KeyError, OSError, TypeError, ValueError) as exc:
        raise PlanBindingError("Prepare this operation again on the current conversation branch.") from exc


def _status(checks):
    states = {check["status"] for check in checks}
    return "blocked" if "blocked" in states else "deferred" if "deferred" in states else "ready"


def _bounded_frame(root, source, cache, schema_sha256=None):
    return bounded_source_frame(root, source, cache, byte_limit=_SOURCE_BYTES, schema_sha256=schema_sha256)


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
    pins = verify_data_input_bindings(root, proposal.target, proposal.changes["steps"], proposal.preconditions)
    schema = next((pin["schema_sha256"] for pin in pins.values() if "schema_sha256" in pin), None)
    sidecar = source.schema_sidecar
    if not schema and (sidecar.exists() or sidecar.is_symlink()):
        checks.append(_check("L0", "deferred", "SOURCE_SCHEMA_UNBOUND",
                             "The dataset has an auxiliary type schema outside the proposal's source digest."))
        frame = None
    else:
        frame = _bounded_frame(root, source, cache, schema)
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


@workflow_compilation()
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
            checks.append(_check("L0", "deferred", "REQUEST_UNBOUND", f"Step {step.step_id} names operations only. Prepare the complete request with "
                                 "prepare_only=true and the same step_id, then check its exact parameters."))
        checks.extend(_project_deny_checks(registry, rules, step))
    else:
        try:
            proposal = resolve_proposal(repository, session_id, step.proposal_ref)
            if not step.matches_bound_operations(operation_ids(proposal)):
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
            fix = refusal_fix(exc)
            checks.append(_check("L0", "blocked", "REQUEST_OR_SOURCE_INVALID", str(exc)[:600],
                                 **({"fix": fix} if fix else {})))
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

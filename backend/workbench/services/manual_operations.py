"""Provider-free manual workflows using the existing proposal lifecycle."""

from __future__ import annotations

import asyncio
import fcntl
import os
import stat
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path
from typing import Any, Literal, Mapping

from ..repository.operation_records import FINAL_RECORD_STATES, RECOVERABLE, OperationRecordStore
from ..research_contracts import reject_blocked_inputs, same_request, uses_saved_kernels, workflow_compilation
from .operation_catalog import check_workflow_inputs
from .calculation_outcome import overall, public_calculation, record_calculations, step_calculation
from .operation_presentation import foreseen_refusals, review_step, reviewed_effects, reviewed_refusal
from ..repository.proposals import ProposalConfirmationError, ProposalStaleError, ProposalStore
from ..repository.sessions import JsonlSessionRepository
from .workflow import compile_workflow
from .workflow_state import WorkflowStateStore
from ..contracts.workflow.registry import WORKFLOW_STEP_SPEC_CONTRACTS
from ..contracts.workflow.graph import validate_workflow_steps
from ..data_operations.source_cache import workflow_source_scope
from ..api_errors import WorkbenchAPIError
from ..artifacts import read_json
from ..canonical import sha256_canonical
from ..contracts.common.errors import OperationValidationError, WorkflowExecutionError
from ..native_research import NATIVE_RESEARCH_OPERATIONS
from ..statistical_exploration import resolve_statistical_source


def _error(code: str, message: str, status: int = 422) -> WorkbenchAPIError:
    return WorkbenchAPIError(status, code, message)


def _safe_run(root: Path, run_id: str) -> None:
    runs = (root / "runs").resolve()
    if not run_id or Path(run_id).name != run_id or run_id.startswith("."):
        raise ValueError("run_id must be a path-safe run identity")
    (runs / run_id).resolve().relative_to(runs)


def validate_upload_selection(filename, sheets):
    from ..tabular_io import MULTI_TABLE_SUFFIXES, TABULAR_SUFFIXES

    suffix = Path(filename).suffix.lower()
    if suffix not in TABULAR_SUFFIXES:
        raise ValueError("Choose a supported tabular file.")
    if sheets and (suffix not in MULTI_TABLE_SUFFIXES or len(sheets) != 1 or not sheets[0]):
        raise ValueError("Choose one named Excel worksheet or SQLite table, or omit the sheet selection.")


def _resolve_target(root: Path, requested: Mapping[str, Any], steps=None):
    """Return server-owned workflow target, data, and optional upload source."""
    kind = requested["kind"]
    if kind == "upload":
        from ..lineage.workflow_source import ProjectionSource, reserve_dataset_upload_workflow_source
        from .notebook_source_materialization import read_notebook_upload_frame

        validate_upload_selection(requested["filename"], requested.get("sheet_names", []))
        source = reserve_dataset_upload_workflow_source(ProjectionSource(
            kind="dataset", upload_sha256=requested["upload_sha256"],
            filename=requested["filename"], sheet_names=tuple(requested.get("sheet_names", [])),
        ))
        frame = read_notebook_upload_frame(root, source)
        binding = source.workflow_source
        assert binding is not None
        return ({"run_id": binding.run_id, "node_ref": binding.node_ref, "artifact_id": binding.artifact_id},
                frame, str(binding.source_sha256), source)
    run_id = requested["run_id"]
    _safe_run(root, run_id)
    if kind == "model_node":
        from .research_history import registered_model_source

        source = registered_model_source(root, run_id, requested["node_id"])
        if uses_saved_kernels(steps):
            from ..data_operations.casts import verified_model_input

            digest, frame = verified_model_input(source.path, source.sha256)
            return source.target(), frame, digest, None
        return source.target(), source.read_frame(), source.sha256, None
    target = {"run_id": run_id, "node_ref": requested["node_id"], "artifact_id": requested["artifact_id"]}
    context, frame = resolve_statistical_source(
        root, source_run_id=target["run_id"], source_node_id=target["node_ref"],
        source_artifact_id=target["artifact_id"],
    )
    return target, frame, str(context["source_sha256"]), None


def _matches_preview(approved, steps):
    """Earlier reviews omitted empty dependency and artifact lists. Never infer a new source for them."""
    if same_request(approved, steps):
        return True
    try:
        reviewed = validate_workflow_steps(approved)
    except (OperationValidationError, TypeError, ValueError, KeyError):
        return False
    if not same_request(reviewed, steps):
        return False
    explicit = {step["step_id"] for step in approved if "source" in step or "source" in step["spec"]}
    return all("source" not in step["spec"] or step["step_id"] in explicit for step in reviewed)


def _compile(root: Path, request: Mapping[str, Any], token: str):
    from ..operation_approvals import Outcome, project_permission_rules
    from ..research_actions import intent_allowed, workflow_decisions
    from .research_history import bind_data_inputs

    rules = project_permission_rules(root)
    if rules.deny and "intent" in request:
        try:
            allowed = intent_allowed(request["intent"], (rules,))
        except (KeyError, TypeError, AttributeError) as exc:
            raise OperationValidationError("Use a declared research design and its required bindings.") from exc
        if not allowed:
            raise _error("OPERATION_DENIED", "Project permission required to compose the requested operations.", 403)
    target, frame, source_sha, upload = _resolve_target(root, request["target"], request.get("steps"))
    operation = None
    if "intent" in request:
        from ..research_intents import compile_intent

        operation = compile_intent(request["intent"], target, frame, project_root=root)
        steps = operation.steps
    else:
        from ..contracts.model.execution_profile import with_new_analysis_defaults
        from .pack_registry import bind_source_options

        steps = with_new_analysis_defaults(bind_source_options(deepcopy(request["steps"]), frame))
    if request["target"]["kind"] == "model_node":
        for step in steps:
            contract = WORKFLOW_STEP_SPEC_CONTRACTS.get(str(step.get("operation_id", "")))
            if contract and "model_ref" in contract.model_reference_fields:
                spec = step.setdefault("spec", {})
                if "model_ref" not in spec and "model_run_id" not in spec:
                    spec.update(model_ref=request["target"]["node_id"], model_run_id=request["target"]["run_id"])
    preconditions = {
        "context_version": "manual-operation-source/v1",
        "context_fingerprint": sha256_canonical({"target": target, "source_sha256": source_sha}),
        "source_artifact_fingerprint": source_sha,
        "active_head_run_id": target["run_id"], "owner_resolution": "explicit_manual_source",
    }
    if operation is not None:
        preconditions.update(operation.preconditions())
    project_review = False
    if rules.deny or rules.ask:
        decision, = workflow_decisions((step["operation_id"] for step in steps), (rules,))
        if decision.outcome == Outcome.DENY:
            raise _error("OPERATION_DENIED", "Project permission required for the selected workflow steps.", 403)
        project_review = decision.requires_explicit_review
    columns = list(map(str, frame.columns)) if frame is not None else None
    if operation is None or request["target"]["kind"] == "model_node":
        steps = validate_workflow_steps(steps, available_columns=columns)
    preconditions = bind_data_inputs(root, target, steps, preconditions)
    draft = compile_workflow(
        workflow_id=f"workflow_manual_{token}", target=target, preconditions=preconditions,
        steps=steps, available_columns=columns,
    )
    for step in draft.steps:
        contract = WORKFLOW_STEP_SPEC_CONTRACTS[step.operation_id]
        if reason := contract.gateway_required:
            raise _error("AUTHORIZED_GATEWAY_REQUIRED", reason)
    checks = []
    if operation is None:
        check_workflow_inputs(draft.steps, frame, checks, project_root=root, target=target)
        reject_blocked_inputs(checks)
    # Upload materialization is itself a mutation even for a read-only step.
    requires_confirmation = project_review or operation is not None or upload is not None or any(
        WORKFLOW_STEP_SPEC_CONTRACTS[step.operation_id].effect_level != "read_only"
        or WORKFLOW_STEP_SPEC_CONTRACTS[step.operation_id].risk_level == "high"
        for step in draft.steps
    )
    refusals = foreseen_refusals(checks)
    effects = reviewed_effects(item for item in checks if item.get("workflow_step_id") not in refusals)
    return draft, steps, upload, requires_confirmation, effects, refusals


def _receipt(proposal, request_id, record, confirmation):
    return {"request_id": request_id, "target": dict(proposal.target),
            "status": record.status if record else confirmation.status if confirmation else "awaiting_confirmation"}


def _registered_outputs(run_root):
    from .server_run_artifacts import indexed_records, registered_records

    artifacts = indexed_records(registered_records(run_root))
    graph_path = run_root / "graph.json"
    graph = read_json(graph_path) if graph_path.is_file() else {}
    nodes = {}
    for key, node in graph.get("nodes", {}).items():
        if path := node.get("payload_ref"):
            nodes.setdefault(path, []).append({"node_id": key, **({"model": True} if node.get("kind") == "model" else {})})
    return artifacts, nodes


def _output_refs(run_id, index, ids):
    artifacts, nodes = index
    prefix = run_id + ":"
    keys = {key for identity in ids for key in (identity, identity.removeprefix(prefix)) if artifacts.get(key)}
    ordered = sorted(keys, key=lambda key: (artifacts[key].get("artifact_type") == "quant_replay_ledger", key))
    formats = {("report", ".html"): "html", ("report", ".pdf"): "pdf", ("table_export", ".xlsx"): "xlsx"}
    referenced = []
    destinations = {}
    for key in ordered:
        item = artifacts[key]
        path = item.get("path")
        ref = {"run_id": run_id, "artifact_id": key}
        if isinstance(path, str):
            fmt = formats.get((item.get("artifact_type"), Path(path).suffix.lower()))
            if fmt and any(parent in keys and artifacts[parent].get("artifact_type") == "report_collection"
                           for parent in item.get("inputs") or [] if isinstance(parent, str)):
                ref["report_format"] = fmt
            for node in nodes.get(path, ()):
                destinations[node["node_id"]] = {"run_id": run_id, **node}
        referenced.append(ref)
    return referenced, list(destinations.values())


def _completed_state(root, proposal, record, confirmation):
    from .workflow_operations import require_workflow_effect
    from .research_history import verify_workflow_reuse

    state, draft = require_workflow_effect(root, record, proposal, confirmation)
    results = verify_workflow_reuse(root, draft, state)
    if not same_request(record.outputs.get("post_estimation_results", []), results):
        raise WorkflowExecutionError("The registered results differ from the approved workflow.")
    return state


def _postestimation_receipt(record, state):
    from ..research_specifications import POSTESTIMATION_DISPATCHER

    steps = record.changes["steps"]
    if len(steps) != 1 or WORKFLOW_STEP_SPEC_CONTRACTS[steps[0]["operation_id"]].dispatcher_key != POSTESTIMATION_DISPATCHER:
        return {}
    if state is None or state.status != "completed":
        raise WorkflowExecutionError("A completed workflow receipt is required.")
    products = record.outputs.get("post_estimation_results")
    if not products or len(products) != 1 or products[0]["operation_id"] != steps[0]["operation_id"]:
        raise WorkflowExecutionError("Expected one verified result of the requested operation.")
    receipt = state.steps[steps[0]["step_id"]]
    return {"run_id": record.target["run_id"], "artifact_ids": list(receipt.artifact_ids),
            "results": [products[0]["result"]]}


def _review_fingerprint(root, proposal):
    from ..identity.root import ProjectRootError, validate_project_root

    try:
        project = validate_project_root(root).binding_key
    except ProjectRootError as exc:
        raise _error("OPERATION_STALE", "Reopen the project before reviewing the operation.", 409) from exc
    return sha256_canonical(["manual-review/v2", project, proposal.created_at, proposal.fingerprint])


def _result(root, proposal, request_id, record=None, confirmation=None, *, origin=None):
    workflow_id = f"workflow_{record.record_id}" if record is not None else None
    if record is not None:
        workflow_id = str(record.execution.get("workflow_id") or workflow_id)
    response: dict[str, Any] = {
        **_receipt(proposal, request_id, record, confirmation), "preview_id": proposal.proposal_id,
        "fingerprint": _review_fingerprint(root, proposal), "revision": proposal.revision,
        "confirmation_required": bool(proposal.preconditions["manual_confirmation_required"]),
        "workflow_id": workflow_id, "operation_record_id": record.record_id if record is not None else None,
        "steps": [], "error": record.error if record is not None else None,
        "expected_effect": list(proposal.expected_effect), "risks": list(proposal.risks),
    }
    source = proposal.preconditions.get("manual_request", {}).get("target", {})
    if source.get("kind") == "upload":
        response["target"].update(upload_sha256=source["upload_sha256"], filename=source["filename"],
                                  sheet_name=next(iter(source.get("sheet_names", [])), ""))
    state = None
    if workflow_id:
        try:
            if confirmation and record.status == "completed":
                state = _completed_state(root, proposal, record, confirmation)
            else:
                state = WorkflowStateStore(root, workflow_id, create=False).current(
                    plan_fingerprint=record.execution.get("workflow_plan_fingerprint"))
                saved = record.outputs.get("workflow_state")
                if (saved is not None and (state is None or not same_request(saved, state.to_dict()))
                        or state is not None and state.steps.keys() != {step["step_id"] for step in proposal.changes["steps"]}):
                    raise WorkflowExecutionError("workflow results differ from their recorded steps")
            if record.status == "completed" and origin == "cli":
                response.update(_postestimation_receipt(record, state))
        except (KeyError, ValueError, TypeError, OSError, OperationValidationError, WorkflowExecutionError) as exc:
            raise _error("WORKFLOW_RECEIPT_INVALID", "The saved workflow no longer matches this operation.", 409) from exc
    calculations = record_calculations({"outputs": {**(record.outputs if record is not None else {}),
                                                    **({"workflow_state": state.to_dict()} if state is not None else {})}})
    if record is None:
        calculations = dict(proposal.preconditions.get("manual_foreseen_refusals") or {})
    source_run = str(proposal.target["run_id"])
    indices = {}
    for step in proposal.changes["steps"]:
        step_id = step["step_id"]
        stored = state.steps.get(step_id) if state is not None else None
        artifacts, nodes = [], []
        run_ids = {source_run}
        if stored is not None:
            for branch in stored.model_branches or []:
                if branch.get("run_id"):
                    run_ids.add(str(branch["run_id"]))
            spec_run = step.get("spec", {}).get("model_run_id")
            if spec_run:
                run_ids.add(str(spec_run))
            for run_id in sorted(run_ids):
                _safe_run(root, run_id)
                if run_id not in indices:
                    indices[run_id] = _registered_outputs(root / "runs" / run_id)
                files, destinations = _output_refs(run_id, indices[run_id], stored.artifact_ids)
                artifacts.extend(files)
                nodes.extend(destinations)
        title, _ = review_step(step["operation_id"], step["spec"], "")
        response["steps"].append({
            "step_id": step_id, "operation_id": step["operation_id"], "display_name": title,
            "spec": deepcopy(step["spec"]),
            "status": stored.status if stored is not None else "pending",
            "artifact_refs": artifacts, "node_refs": nodes,
            "error": stored.error if stored is not None else None,
            "row_counts": dict(stored.row_counts) if stored is not None else {},
            "calculation": public_calculation(calculations.get(step_id) or step_calculation(None)),
        })
    if (state is not None or len(calculations) == len(response["steps"])) and (whole := overall(calculations.values())):
        response["calculation"] = {"state": whole}
    if "research" in proposal.preconditions:
        from ..research_actions import next_actions
        from ..research_intents import summary

        response["research"] = summary(root, proposal.preconditions["research"], record)
        response["next_actions"] = next_actions(response["status"])
    if confirmation and (record is None or record.status == "pending" or record.status in RECOVERABLE):
        response["next_actions"] = ["resume_in_workbench"]
    return response


def _manual_source(token, target):
    return f"manual_operation_{token}", f"manual_source_{sha256_canonical(target)[:24]}"


def _manual_review(root, store, request_id, token):
    try:
        proposal, status = store.latest_revision_status(f"proposal_manual_{token}")
    except KeyError:
        return None, None, None
    try:
        if (proposal.proposal_id != f"proposal_manual_{token}" or proposal.command_id != request_id
                or (proposal.session_id, proposal.chain_id) != _manual_source(token, proposal.target)):
            raise ValueError("unexpected manual request identity")
        records = OperationRecordStore(root / "workbench", create=False)
        record = records.for_confirmation(proposal)
        if status == "pending" and record is None and proposal.has_valid_fingerprint():
            return proposal, None, None
        if status != "confirmed":
            state = status if status in ("declined", "stale") else "unavailable"
            raise _error("OPERATION_STALE", f"The preview is {state}. Review a new request before confirming.", 409)
        reviewed, confirmation = store.confirmed_review(
            proposal.proposal_id, current_context_fingerprint=proposal.preconditions["context_fingerprint"],
            current_active_head_run_id=proposal.target["run_id"])
        actor = {"ui": "human_ui", "cli": "human_cli"}[proposal.preconditions.get("manual_origin", "ui")]
        if (reviewed != proposal or confirmation.actor_type != actor
                or record and (record.command_id != proposal.command_id or not record.matches_confirmation(confirmation))):
            raise ValueError("operation differs from the reviewed request")
        return proposal, record, confirmation
    except (KeyError, TypeError, ValueError, OSError, ProposalConfirmationError, ProposalStaleError) as exc:
        raise _error("OPERATION_RECEIPT_INVALID", "The saved operation no longer matches its confirmation.", 409) from exc


def _research_request(project_root, request_id):
    """Read an existing proposal without running or creating it."""
    root = Path(project_root).expanduser().resolve()
    store = ProposalStore(root / "workbench", create=False)
    token = sha256_canonical({"request_id": request_id})[:24]
    proposal, record, confirmation = _manual_review(root, store, request_id, token)
    if not proposal or "research" not in proposal.preconditions or proposal.command_id != request_id:
        raise _error("PREVIEW_NOT_FOUND", "No research preview exists for this request.", 404)
    return root, proposal, record, confirmation


def research_preview(project_root, request_id):
    root, proposal, record, confirmation = _research_request(project_root, request_id)
    return _result(root, proposal, request_id, record, confirmation)


def research_status(project_root, request_id):
    """Keep the target for the server's scope check without opening any result artifacts."""
    _, proposal, record, confirmation = _research_request(project_root, request_id)
    return {**_receipt(proposal, request_id, record, confirmation),
            "steps": [{"step_id": step["step_id"], "operation_id": step["operation_id"]}
                      for step in proposal.changes["steps"]]}


@contextmanager
def _request_lock(root, token):
    from ..identity.root import ProjectRootError, open_validated_project_root

    try:
        with open_validated_project_root(root) as project:
            locks = root / "workbench" / "manual-operation-locks"
            if locks.resolve() != locks:
                raise ProjectRootError("Invalid manual request lock directory")
            path = locks / f"{token}.lock"
            try:
                locks.mkdir(parents=True, exist_ok=True)
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_NONBLOCK | os.O_NOFOLLOW, 0o600)
            except OSError as exc:
                raise ProjectRootError("Manual request lock unavailable") from exc
            with os.fdopen(fd, "wb") as handle:
                fcntl.flock(handle, fcntl.LOCK_EX)
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not os.path.samestat(path.lstat(), info):
                    raise ProjectRootError("Manual request lock changed")
                project.require_current()
                yield project
                project.require_current()
    except ProjectRootError as exc:
        raise _error("OPERATION_STALE", "Reopen the project before reviewing the operation.", 409) from exc


@workflow_compilation()
@workflow_source_scope()
def run_manual_operation(
    project_root: str | Path, request: Mapping[str, Any], *, origin: Literal["ui", "cli"] = "ui",
) -> dict[str, Any]:
    """Prepare or execute a server-pinned workflow; never contact a provider.

    The request lock serializes creation/replay across processes. Execution
    retains WorkbenchOperationLifecycle's own effect binding and domain lease.
    This synchronous service runs in the HTTP threadpool, not the event loop.
    """
    if origin not in {"ui", "cli"}:
        raise _error("OPERATION_ORIGIN_INVALID", "Unknown trusted operation adapter.")
    role = "manual_operation_cli" if origin == "cli" else "manual_operation"
    actor_type = "human_cli" if origin == "cli" else "human_ui"
    evidence_ref = "workbench data (CLI)" if origin == "cli" else "POST /operations/run"
    root = Path(project_root).expanduser().resolve()
    if not root.is_dir() or not (root / "runs").is_dir():
        raise _error("PROJECT_NOT_FOUND", "Workbench project runs directory was not found.", 404)
    request_id = str(request["request_id"])
    token = sha256_canonical({"request_id": request_id})[:24]
    proposal_id = f"proposal_manual_{token}"
    mode = request["mode"]
    semantic = {"target": request.get("target"), "steps": request.get("steps")}
    if "intent" in request:
        if mode != "preview" or (request.get("target") or {}).get("kind") not in {"dataset_node", "upload"}:
            raise _error("OPERATION_INVALID", "Preview a research design on a dataset node or a verified upload.")
        semantic = {"target": request["target"], "intent": request["intent"]}
    with _request_lock(root, token) as project:
        store = ProposalStore(root / "workbench", create=False)
        proposal, record, confirmation = _manual_review(root, store, request_id, token)
        if proposal is None and mode == "confirm":
            raise _error("PREVIEW_NOT_FOUND", "No manual preview exists for this request_id.", 404)
        if proposal is not None:
            if proposal.preconditions.get("manual_origin", "ui") != origin:
                raise _error("REQUEST_ORIGIN_CONFLICT", "This request_id belongs to another adapter origin.", 409)
            if mode == "confirm":
                if request.get("preview_id") != proposal_id or request.get("fingerprint") != _review_fingerprint(root, proposal):
                    raise _error("CONFIRMATION_CONFLICT", "Confirmation does not match the server preview.", 409)
            elif (sha256_canonical(semantic) != proposal.preconditions["manual_request_hash"]
                  or not same_request(semantic, proposal.preconditions.get("manual_request"))):
                raise _error("REQUEST_ID_CONFLICT", "This request_id already belongs to different parameters or target.", 409)
            if record is not None and record.status in FINAL_RECORD_STATES:
                from ..analysis_ledger import record_operation
                result = _result(root, proposal, request_id, record, confirmation, origin=origin)
                project.require_current()
                record_operation(root, record, repository=JsonlSessionRepository(root / "workbench", create=False))
                return result
            semantic = proposal.preconditions["manual_request"]
        try:
            # Validate new submissions before creating any business records.
            # Recheck at confirmation, even if preview validation succeeded.
            draft, steps, upload, requires_confirmation, effects, refusals = _compile(root, semantic, token)
        except (OSError, ValueError, KeyError, WorkflowExecutionError, OperationValidationError) as exc:
            from ..refusals import refusal_fix

            raise WorkbenchAPIError(409 if proposal else 422, "OPERATION_STALE" if proposal else "OPERATION_INVALID",
                                    str(exc), details={**refusal_fix(exc), **reviewed_refusal(
                                        str(exc), semantic.get("steps") or ())}) from exc
        if proposal is not None and any(proposal.preconditions.get(key) != draft.preconditions.get(key)
                                        for key in ("context_fingerprint", "data_input_bindings")):
            raise _error("OPERATION_STALE", "The source changed after the manual preview.", 409)
        if proposal and (not same_request(proposal.target, draft.target)
                or not _matches_preview(proposal.changes["steps"], steps)
                or any(proposal.preconditions.get(key) != draft.preconditions.get(key)
                       for key in ("research", "design_column_types"))):
            raise _error("OPERATION_STALE", "The research specification changed. Create a new preview.", 409)
        project.require_current()
        repository = JsonlSessionRepository(root / "workbench")
        session_id, chain_id = _manual_source(token, draft.target)
        try:
            metadata = repository.get_metadata(session_id)
        except (KeyError, ValueError):
            metadata = repository.create_session(session_id, chain_id=chain_id, role=role)
        if metadata.get("role") != role or metadata.get("chain_id") != chain_id:
            raise _error("SESSION_CONFLICT", "Manual execution session identity is inconsistent.", 409)
        store = ProposalStore(root / "workbench")
        if proposal is None:
            preconditions = {**draft.preconditions, "manual_request": semantic,
                             "manual_request_hash": sha256_canonical(semantic),
                             "manual_confirmation_required": requires_confirmation, "manual_origin": origin,
                             **({"manual_foreseen_refusals": refusals} if refusals else {})}
            risks = ["Saves a new result. Your data and earlier results stay unchanged."]
            if "research" in preconditions:
                risks.extend(preconditions["research"]["assumptions"])
            native_steps = [step for step in draft.steps if step.operation_id in NATIVE_RESEARCH_OPERATIONS]
            if native_steps:
                risks.append("Preview checks known row limits. Execution validates data values and the local native build.")
                if any("source" in step.spec for step in native_steps):
                    risks.append("A dataset from an earlier step is checked after it is produced.")
            proposal = store.create(
                session_id=session_id, chain_id=chain_id, command_id=request_id,
                operation_id="operation.multi_step", target=draft.target, preconditions=preconditions,
                changes={"steps": steps}, evidence_refs=[evidence_ref],
                expected_effect=[review_step(step.operation_id, step.spec, WORKFLOW_STEP_SPEC_CONTRACTS[step.operation_id].summary)[1]
                                 for step in draft.steps] + effects,
                risks=risks,
                proposal_id=proposal_id,
            )
        requires_confirmation = requires_confirmation or bool(proposal.preconditions["manual_confirmation_required"])
        if mode == "preview" or (mode == "execute" and requires_confirmation):
            return {**_result(root, proposal, request_id, record, confirmation), "confirmation_required": requires_confirmation}
        from ..operation_approvals import OperationApprovalError, OperationApprovalExpired
        from ..repository.session_events import AgentEventStream
        from .operation_service import OperationService

        events = AgentEventStream(root / "workbench")
        service = OperationService(repository, events, proposal_store=store, manual_upload=upload,
                                   implicit_manual_read=mode == "execute")
        try:
            project.require_current()
            record = service.confirm_proposal(
                proposal_id, revision=proposal.revision, fingerprint=proposal.fingerprint, reviewed=proposal,
                actor_type=actor_type, current_context_fingerprint=draft.preconditions["context_fingerprint"],
                current_active_head_run_id=draft.target["run_id"],
            )
            project.require_current()
            record = asyncio.run(service.execute_confirmed_operation(
                record.record_id, project_root=root,
                current_context_fingerprint=draft.preconditions["context_fingerprint"],
                current_active_head_run_id=draft.target["run_id"],
                allow_recovery=record.status in RECOVERABLE,
            ))
        except OperationApprovalExpired as exc:
            raise _error("OPERATION_DENIED", "Your confirmation expired before the analysis started, so nothing ran. "
                                             "Preview the analysis again and confirm it.", 403) from exc
        except (PermissionError, OperationApprovalError) as exc:
            raise _error("OPERATION_DENIED", "Project permission required to confirm this operation.", 403) from exc
        except (ProposalStaleError, ProposalConfirmationError) as exc:
            raise _error("OPERATION_STALE", str(exc), 409) from exc
        project.require_current()
        return _result(root, proposal, request_id, record, origin=origin)

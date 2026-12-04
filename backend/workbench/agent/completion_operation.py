"""Recover an exact approved research operation through the ordinary proposal tool."""

from ..canonical import sha256_canonical
from ..graph_model import NodeKind
from ..graph_store import GraphStore
from ..lineage.node_write_validation import build_rerun_operation_context
from .chains import ChainStore
from .completion import enforce_request_scope, partial_notice
from .completion_report import _call, _pending_card, _reason, finish_pending_card
from .completion_status import decide
from .context_compiler import registered_artifact_records
from .plan_criteria import _approval_basis
from .plan_preflight import _CONTEXT_FIELDS, registered_workflow_source, resolve_proposal
from .plans import Plan, PlanProposalRef, PlanStore, _ready_step_index, _verified_done
from .proposals import ProposalStore
from .turn_messages import detect_language


def _target(root, source):
    run = source["run_id"]
    records = registered_artifact_records(root / "runs" / run)
    paths = [row["path"] for row in records if row.get("artifact_id") == source["artifact_id"]
             and row.get("sha256") == source["sha256"]]
    if len(paths) != 1:
        return None
    graph = GraphStore(root / "runs").read(run)
    nodes = [n.id for n in graph.nodes.values() if n.kind == NodeKind.DATASET_STAGE
             and (n.payload_ref == paths[0] or (not n.payload_ref and n.id in {"stage:source", "stage:raw"}
                  and paths[0].startswith("raw_snapshot/")))]
    if len(nodes) == 1:
        return {"run_id": run, "artifact_id": source["artifact_id"], "node_ref": nodes[0]}
    return None


def _gaps(core, check):
    criteria = check.get("criteria_verification") or {}
    if check.get("scope") == "question":
        return criteria.get("missing_plan_steps") or []
    if check.get("status") != "partial" or not criteria.get("plan_id"):
        return []
    root = core.repository.root.parent
    plan = PlanStore(core.repository.root).current(core.session_id)
    if (not plan or plan.status != "approved" or plan.question != core._user_text
            or (plan.plan_id, plan.version) != (criteria["plan_id"], criteria["plan_version"])
            or not (plan.completion or {}).get("requirements")
            or (plan.completion or {}).get("scope", "analysis") != "analysis"
            or sha256_canonical(core._user_text) not in check.get("analysis_request_sha256", ())):
        return []
    from .completion import _Products
    from .question_plan_obligations import verify_steps

    missing, _, _ = verify_steps(root, plan, _Products(root), {}, receipts_only=True)
    return missing


def _request(core, check, gaps):
    if (check.get("status") != "partial" or not gaps or core.research_review_mode() != "auto"
            or "run_operation" not in {t["tool_id"] for t in core.tools}):
        return None
    root = core.repository.root.parent
    plan = PlanStore(core.repository.root).current(core.session_id)
    if (not plan or plan.status != "approved" or plan.question != core._user_text
            or (plan.plan_id, plan.version) != (check["criteria_verification"]["plan_id"], check["criteria_verification"]["plan_version"])):
        return None
    approval, _ = _approval_basis(root, plan)
    if (not approval or approval["session_id"] != core.session_id
            or approval.get("actor") != "user" or approval.get("authorized_by") != "user"):
        return None
    approved = Plan.from_dict(approval["plan_snapshot"])
    missing = {gap["step_id"] for gap in gaps if gap["reason"] == "approved_operation_receipt_missing"}
    ready = {s.step_id for s in plan.steps if _verified_done(s)} - {gap["step_id"] for gap in gaps}
    for step in plan.steps:
        if step.step_id not in missing or step.status not in {"pending", "awaiting"} or step.completed_operation_ids:
            continue
        original = next((s for s in approved.steps if s.step_id == step.step_id), None)
        if (not original or original.operation_ids != step.operation_ids or original.depends_on != step.depends_on
                or not set(step.depends_on) <= ready):
            continue
        source = approved.completion["source"]
        operations = [r["operation"] for r in approved.completion.get("requirements", [])
                      if r["operation"]["step_id"] == step.step_id]
        if step.proposal_ref:
            proposal = resolve_proposal(core.repository, core.session_id, step.proposal_ref)
            if (original.proposal_ref not in (None, step.proposal_ref) or not (operations or original.proposal_ref)
                    or (operations and proposal.changes.get("steps") != operations)
                    or proposal.target.get("run_id") != source["run_id"]
                    or proposal.target.get("artifact_id") != source["artifact_id"]
                    or proposal.preconditions.get("source_artifact_fingerprint") != source["sha256"]):
                return None
            status = ProposalStore(core.repository.root, create=False).latest_status(proposal.proposal_id)
            return step.step_id, {"proposal_ref": step.proposal_ref.to_dict()}, proposal.to_dict() if status == "pending" else None
        if (len(operations) != 1 or step.operation_ids != (operations[0]["operation_id"],)
                or _ready_step_index(plan, list(step.operation_ids)) != plan.steps.index(step)):
            continue
        target = _target(root, source)
        if target and registered_workflow_source(root, target).sha256 == source["sha256"]:
            store = ProposalStore(core.repository.root, create=False)
            for entry in reversed(core.repository.get_branch(core.session_id, payload_entry_types=frozenset({"custom_message"}))):
                card = entry.payload.get("proposal") or {}
                if (entry.entry_type != "custom_message" or entry.session_id != core.session_id
                        or entry.payload.get("message_type") != "operation_proposal"
                        or card.get("operation_id") != "operation.multi_step" or card.get("target") != target
                        or (card.get("changes") or {}).get("steps") != operations):
                    continue
                status = store.latest_status(card["proposal_id"])
                if status == "pending":
                    ref = PlanProposalRef.from_dict({k: card[k] for k in ("proposal_id", "revision", "fingerprint")})
                    return step.step_id, None, resolve_proposal(core.repository, core.session_id, ref).to_dict()
                if status in {"rejected", "cancelled", "stale"}:
                    return None
            chain_id = core.repository.get_metadata(core.session_id)["chain_id"]
            head = ChainStore(core.repository.root, create=False).resolve_active_head(chain_id)
            snapshot = build_rerun_operation_context(root / "runs", request_id="completion-operation",
                owner_run_id=source["run_id"], op_node_id=target["node_ref"], active_head_run_id=head)
            return step.step_id, {"operation_id": "operation.multi_step",
                "target": target, "preconditions": {k: getattr(snapshot, k) for k in _CONTEXT_FIELDS}, "changes": {"steps": operations},
                "evidence_refs": [], "expected_effect": [], "risks": []}, None
    return None


async def advance(core, payload, entry, *, request_id, context_fingerprint, tool_context):
    if (payload.get("stop_reason") != "stop" or any(payload.get(k) for k in
            ("error", "method_check", "numeric_check", "tool_calls", "completion_operation_attempted"))):
        return None
    check = payload.get("completion_check") or {}
    if core.research_review_mode() != "auto":
        return None
    missing_steps = _gaps(core, check)
    if not missing_steps and not (core.turn_journal and check.get("status") == "requirements_met"):
        return None
    command = core._active_command_id
    charges = {e.payload["identity"]: e.payload for e in core.repository.get_branch(
        core.session_id, payload_entry_types=frozenset({"completion_operation_attempt"}))
        if e.entry_type == "completion_operation_attempt" and e.payload.get("command_id") == command}
    core._steps_used = max([core._steps_used, *(c["step"] for c in charges.values())])
    if not missing_steps:
        return None
    fresh = check
    result = None
    advanced = False
    while True:
        if core._abort_requested:
            return core._persist_terminal_error("agent_timeout" if core._timeout_requested else "agent_aborted")
        try:
            selected = _request(core, fresh, missing_steps)
        except (KeyError, OSError, TypeError, ValueError):
            selected = None
        if not selected:
            break
        step_id, arguments, card = selected
        if card is not None:
            return finish_pending_card(core, card, payload, entry, context_fingerprint)
        identity = sha256_canonical([fresh["criteria_verification"]["plan_id"], step_id])
        digest = sha256_canonical(arguments)
        prior = charges.get(identity)
        if prior:
            if prior["arguments_sha256"] != digest or prior["step"] != core._steps_used or not core.turn_journal:
                break
        elif not core._has_step_left():
            break
        else:
            charge = {"command_id": command, "step": core._steps_used + 1, "identity": identity,
                      "step_id": step_id, "arguments_sha256": digest}
            core.repository.append_once(core.session_id, "completion_operation_attempt", charge,
                                        key=command, stage="completion_operation_attempt:" + identity)
            charges[identity] = charge
            core._steps_used = charge["step"]
        result = await _call(core, "run_operation", arguments, tool_context=tool_context, candidate_id=identity, report=False)
        if core._abort_requested:
            return core._persist_terminal_error("agent_timeout" if core._timeout_requested else "agent_aborted")
        if (card := _pending_card(core, result)) is not None:
            return finish_pending_card(core, card, payload, entry, context_fingerprint)
        fresh = enforce_request_scope(core.completion_check(), core._user_text)
        missing_steps = _gaps(core, fresh)
        advanced = result.ok and (result.output or {}).get("executed") and not any(s["step_id"] == step_id for s in missing_steps)
        if not advanced or not missing_steps:
            break
    if result is None:
        return None
    answer = fresh.get("approved_result_answer") if fresh["status"] == "requirements_met" else None
    full_evidence_ready = fresh["status"] == "requirements_met" and fresh.get("scope") != "question"
    if not answer and (advanced or full_evidence_ready) and core._has_step_left():
        from .recovery import continue_completion_recovery
        return await continue_completion_recovery(core, payload, entry, request_id=request_id,
            context_fingerprint=context_fingerprint, tool_context=tool_context)
    if full_evidence_ready:
        return core._persist_terminal_error("agent_max_steps")
    language = detect_language(core._user_text)
    content = answer or partial_notice(fresh, language)
    if not answer and (reason := _reason(result)):
        content += "\n\n" + reason
    final = {**payload, "content": content, "completion_check": fresh, "completion_operation_attempted": True}
    decide(final, language)
    saved = core.repository.append_once(core.session_id, "message", final, key=core._active_command_id,
                                         stage="completion_operation:" + sha256_canonical(final))
    return await core._finish_assistant(final, saved, request_id=request_id, context_fingerprint=context_fingerprint,
                                        tool_context=tool_context, completion_checked=True)

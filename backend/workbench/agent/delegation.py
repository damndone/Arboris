"""A plan-bound research child can read one verified operation and interpret it."""

from ..canonical import sha256_canonical
from ..egress import load_policy
from . import read_only_policy
from ..repository.operation_records import operation_evidence
from ..services.server_run_artifacts import read_completion_artifact
from ..research_contracts import same_request
from ..refusals import refuse
from .context_tools_support.summaries_public import _public_operation_artifact_result
from .core import AgentCore
from .plan_preflight import registered_workflow_source
from .plans import PlanProposalRef, delegable_research_steps, scope_for
from .session import EntryRef
from . import tool_receipts
from .tools import ToolDefinition, ToolRegistry, ToolVisibleError
from .turn_journal import TurnJournal
from .turn_store import TurnStore

CHILD_CALLS = 2


def charge_key(command_id, provider_step):
    return f"{command_id}/child/{provider_step}"


def _sharing_identity(policy, config):
    return {"sharing_policy_sha256": sha256_canonical(policy.to_dict()),
            "sharing_provider_id": config.provider_id, "sharing_locality": config.data_location}


def _source_generation(source):
    def stamp(path):
        value = path.stat()
        return [value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns, value.st_ctime_ns]

    try:
        schema = stamp(source.schema_sidecar)
    except FileNotFoundError:
        schema = None
    return [stamp(source.path), schema]


def _evidence(orchestrator, record):
    results = orchestrator.context_provider.executed_workflow_results(record)
    _, sources = operation_evidence(record)
    refs = []
    if not results:
        raise ToolVisibleError("This operation has no readable research results.")
    for item in results:
        if item.get("status") != "completed" or not item.get("artifacts"):
            raise ToolVisibleError("A required research result is unavailable.")
        for artifact in item["artifacts"]:
            ref = artifact.get("evidence_ref") or {}
            key = artifact.get("artifact_id")
            source = sources.get(key) if isinstance(key, str) else None
            if (not source or not isinstance(ref, dict) or "result" not in artifact
                    or ref.get("operation_record_id") != record.record_id
                    or ref.get("artifact_id") != key
                    or (ref.get("source_run_id", record.target["run_id"]), ref.get("registered_artifact_id", key)) != source):
                raise ToolVisibleError("The operation has no bounded result for this artifact.")
            run_id, registered = source
            verified = read_completion_artifact(orchestrator.data_operation_project_root / "runs" / run_id, registered)
            if (verified is None or verified.sha256 != ref.get("sha256") or verified.payload is None
                    or verified.artifact_type != ref.get("artifact_type") or verified.artifact_type != artifact.get("artifact_type")):
                raise refuse(ToolVisibleError, "The registered research result changed.",
                             decide="Inspect its registration and source before delegating the analysis.")
            public, _ = _public_operation_artifact_result(verified.artifact_type, verified.payload)
            if public is None or not same_request(public, artifact["result"]):
                raise refuse(ToolVisibleError, "Read the registered research result again before delegating.",
                             next_call={"tool_id": "inspect_operation_artifact",
                                        "arguments": {"operation_record_id": record.record_id, "artifact_id": key}})
            refs.append(ref)
    return results, refs


def _child_handback(repo, root, child_id, command_id, binding, results):
    """Read the child's terminal checkpoint and the actual result read, also after a reconnect."""
    branch = repo.get_branch(child_id, payload_entry_types=frozenset({"delegated_assignment", "turn_input", "tool_intent"}))
    if not any(e.entry_type == "delegated_assignment" and e.payload == binding for e in branch):
        raise ToolVisibleError("The child's durable assignment differs from this approved plan step.")
    turns = [e.payload["initial_checkpoint"]["turn_id"] for e in branch
             if e.entry_type == "turn_input" and e.payload.get("command_id") == command_id]
    if len(turns) != 1:
        raise ToolVisibleError("The child has no unique original turn. Inspect its session before continuing.")
    turn = TurnStore(root).get(turns[0])
    if turn.session_id != child_id or turn.command_id != command_id or turn.status != "completed":
        raise ToolVisibleError("The child has an unfinished or failed turn. Inspect its session before continuing.")
    for entry in branch:
        if entry.entry_type != "tool_intent":
            continue
        intent = entry.payload
        if intent.get("command_id") == command_id and intent["tool_call"]["tool_id"] == "inspect_operation_artifact":
            receipt = tool_receipts.read(repo, **intent)
            returned = receipt.payload["tool_result"] if receipt else {}
            if returned.get("ok") and returned["output"].get("results") == results:
                break
    else:
        raise ToolVisibleError("No original child read receipt matches the current research evidence.")
    terminal = repo.get_entry(EntryRef(child_id, turn.checkpoint["state_entry_id"])).payload
    if (terminal.get("command_id") != command_id or terminal.get("stage") != "terminal"
            or not str(terminal.get("response") or "").strip()):
        raise ToolVisibleError("The child has no completed interpretation for the original evidence.")
    return turn, terminal["response"]


async def _dispatch_child(orchestrator, session, parent, child_id, command_id, key, timeout, binding, results, require_current):
    repo, root = orchestrator.repository, orchestrator.data_operation_project_root
    child_chain = child_id.replace("research_child_", "research_", 1)
    budget = {"max_steps": CHILD_CALLS, "timeout_s": timeout - parent._turn_budget_elapsed()}
    if budget["timeout_s"] <= 0:
        raise ToolVisibleError("The parent turn's time budget is exhausted.")
    repo.append_once(session, "delegated_allowance", {"command_id": command_id, "child_session_id": child_id,
        "max_steps": CHILD_CALLS, "parent_command_id": parent._active_command_id}, key=key, stage="reserve")
    repo.create_session(child_id, chain_id=child_chain, role="chain")
    repo.append_once(child_id, "delegated_assignment", binding, key=command_id, stage="binding")
    child = AgentCore(repo, orchestrator.events, parent.adapter, session_id=child_id, model_name=parent.model_name,
        model_config_identity=parent.model_config_identity, turn_journal=TurnJournal(TurnStore(root), repo,
            session_id=child_id, execution_mode=orchestrator.execution_mode))

    def inspect(_args, ctx):
        if ctx.session_id != child_id or ctx.metadata.get("command_id") != command_id:
            raise ToolVisibleError("This research result belongs to a different assignment.")
        require_current()
        current = _sharing_identity(load_policy(root), parent.adapter.config)
        if any(binding.get(key) != value for key, value in current.items()):
            raise ToolVisibleError("The sharing policy or provider changed before reading the research result.")
        return {"results": results, **current}

    registry = ToolRegistry()
    registry.register(ToolDefinition(tool_id="inspect_operation_artifact", version="v1", input_schema={"type": "object", "properties": {},
        "additionalProperties": False}, side_effect="none", handler=inspect, description="Read this assignment's verified results."))
    child.attach_tools(registry.catalog(), registry)
    orchestrator.register_research_child(child_chain, child)
    command = orchestrator.dispatch_to_chain(child_chain, command_id=command_id, command_type="interpret_plan_step",
        objective=f"Research question: {binding['question']}\nYour approved step: {binding['objective']}\nRead the assigned "
                  "evidence with inspect_operation_artifact, then interpret it and its limitations. "
                  f"Expected outputs: {binding['expected_outputs']}. "
                  "Report all relevant findings regardless of statistical significance.",
        allowed_operations=[], budget=budget, context_fingerprint=binding["context_fingerprint"])
    await orchestrator.execute(command.command_id)


def delegation_tool(orchestrator, session, parent, run_operation):
    async def delegate(arguments, context):
        root = orchestrator.data_operation_project_root
        plan = orchestrator.plan_store.current(session)
        if context.session_id != session or root is None:
            raise ToolVisibleError("Approve a plan with an exact read-only research step first.")
        step_id = arguments["plan_step_id"]
        step = delegable_research_steps(plan).get(step_id)
        if step is None:
            raise ToolVisibleError("This step needs a prepared operation bound to the approved plan.")
        proposal = orchestrator.proposal_store.latest_revision(step.proposal_ref.proposal_id)
        if (PlanProposalRef.of(proposal) != step.proposal_ref or not proposal.has_valid_fingerprint()
                or proposal.session_id != session or proposal.operation_id != "operation.multi_step"
                or not read_only_policy.decide(proposal.operation_id, proposal.changes, prior_inferential_steps=0).allowed
                or proposal.operation_id not in context.metadata.get("allowed_operations", ())):
            raise ToolVisibleError("This delegated step must be the parent's exact permitted read-only workflow.")
        if denied := orchestrator._operation_policy_denial(proposal.to_dict()):
            return denied
        source = registered_workflow_source(root, proposal.target)
        command_scope = context.metadata.get("context_fingerprint")
        plan_source = (plan.completion or {}).get("source")
        if (plan_source and any(plan_source.get(k) not in (None, v) for k, v in source.view().items())
                or command_scope is not None and command_scope != proposal.preconditions["context_fingerprint"]
                or source.artifact_id != proposal.target.get("artifact_id")
                or source.sha256 != proposal.preconditions.get("source_artifact_fingerprint")
                or orchestrator._resolve_chain_head(proposal.chain_id, None) != proposal.preconditions["active_head_run_id"]):
            raise ToolVisibleError("The approved step's source or chain head changed.")
        config = getattr(parent.adapter, "config", None)
        policy = load_policy(root)
        if config is None or not {"workbench_state", "aggregate", "model_result"} <= policy.allowed_classes(
                provider_id=config.provider_id, locality=config.data_location):
            raise ToolVisibleError("Project sharing must permit the child's bounded research results.")
        key = charge_key(parent._active_command_id, parent._steps_used)
        remaining = parent._budget.max_steps
        timeout = parent._budget.timeout_s
        repo = orchestrator.repository
        if not parent.turn_journal or not parent._active_command_id:
            raise ToolVisibleError("Delegate from a durable parent turn.")
        binding = {"parent_session_id": session, "plan_id": plan.plan_id, "approved_version": plan.approved_version,
                   "step_id": step_id, "proposal_ref": step.proposal_ref.to_dict(), "source": source.view(),
                   "context_fingerprint": proposal.preconditions["context_fingerprint"],
                   "question": plan.question, "objective": step.title, "expected_outputs": list(step.expected_outputs),
                   "operation_ids": list(step.operation_ids), "child_tools": ["inspect_operation_artifact"],
                   "model": parent.model_config_identity,
                   **_sharing_identity(policy, config)}
        identity = sha256_canonical(binding)
        binding["source_generation"] = _source_generation(source)
        child_id = f"research_child_{str(identity)[:32]}"
        command_id = f"research_{identity}"
        reused = orchestrator._load_command(command_id) is not None
        if not reused:
            if remaining is None or remaining - parent._steps_used <= CHILD_CALLS or timeout is None:
                raise ToolVisibleError("The parent turn needs two child requests and one request to report back.")
            if repo.count_on_branch(session, entry_type="delegated_allowance", key=key):
                raise ToolVisibleError("The current parent request already dispatched its bounded child.")
        if reused and step.status != "done":
            raise ToolVisibleError("The original delegated operation is no longer a verified completed plan step.")
        if step.status != "done":
            scope = scope_for(plan, list(step.operation_ids), proposal_ref=step.proposal_ref,
                              executed_steps=sum(s.status == "done" for s in plan.steps), bound_preflight_ready=True)
            if not scope["in_plan"] or not scope["within_budget"]:
                raise ToolVisibleError("This step's prerequisites, authority, or plan budget are unavailable.")
            receipt = await run_operation({"plan_step_id": step_id}, context)
            if not receipt.get("executed") or receipt.get("operation", {}).get("status") != "completed":
                return receipt
        confirmation = orchestrator.proposal_store.latest_confirmation(proposal.proposal_id)
        record = orchestrator.operation_store.for_confirmation(confirmation) if confirmation else None
        if (record is None or record.status != "completed" or not record.matches_review(proposal)
                or record.command_id != confirmation.command_id or not record.matches_confirmation(confirmation)):
            raise ToolVisibleError("The approved step has no matching successful operation receipt.")

        def require_current():
            current_plan = orchestrator.plan_store.current(session)
            current = delegable_research_steps(current_plan).get(step_id)
            if (not current or current.status != "done" or current.proposal_ref != step.proposal_ref
                    or current.expected_outputs != step.expected_outputs or current.operation_ids != step.operation_ids
                    or current.title != step.title or current.depends_on != step.depends_on
                    or current_plan.question != plan.question or current_plan.plan_id != plan.plan_id
                    or current_plan.version != plan.version or current_plan.approved_version != plan.approved_version
                    or (current_plan.completion or {}).get("source") != plan_source
                    or load_policy(root) != policy or registered_workflow_source(root, proposal.target) != source
                    or _source_generation(source) != binding["source_generation"]):
                raise ToolVisibleError("The parent plan changed. Review the plan and its receipts before delegating.")

        results, refs = _evidence(orchestrator, record)
        if not reused:
            require_current()
            await _dispatch_child(orchestrator, session, parent, child_id, command_id, key, timeout, binding,
                                  results, require_current)
            if _evidence(orchestrator, record) != (results, refs):
                raise ToolVisibleError("The operation evidence changed before the child returned.")
        turn, text = _child_handback(repo, root, child_id, command_id, binding, results)
        require_current()
        handback = {"command_id": command_id, "child_session_id": child_id, "plan_step_id": step_id,
                    "plan_id": plan.plan_id, "proposal_ref": step.proposal_ref.to_dict(), "source": source.view(),
                    "record_id": record.record_id, "evidence_refs": refs, "interpretation": text,
                    "child_turn_id": turn.turn_id, "child_provider_calls": turn.steps_used,
                    **{key: binding[key] for key in ("sharing_policy_sha256", "sharing_provider_id", "sharing_locality")}}
        repo.append_once(session, "delegated_result", handback, key=command_id, stage="verified")
        return {**handback, "reused": reused}

    return ToolDefinition(tool_id="delegate_plan_step", version="v1", input_schema={"type": "object", "required": ["plan_step_id"],
        "properties": {"plan_step_id": {"type": "string", "minLength": 1}}, "additionalProperties": False},
        side_effect="proposal", handler=delegate, description="Delegate one approved, exactly bound read-only plan step for independent "
        "research interpretation. Its child shares your provider budget. Reuse its verified result on reconnect.")

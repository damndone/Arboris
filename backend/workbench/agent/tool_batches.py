"""One receipt pipeline for serial tools and independent read-only batches."""
from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from itertools import islice

from .operation_states import NOT_DONE, OperationState, receipt_state
from .recovery import closed_step_reason, record_failure
from .tools import ADDRESS_READERS, ToolRegistry, ToolResult, agent_input_fault_names, proposal_form_hint, tool_catalog
from .tool_receipts import review_ready
from .turn_journal import invocation_id
from .tool_activity import describe_tool_call

READ_CONCURRENCY = 4


def partition(core, calls):
    """Only the registered runtime can identify independent reads."""
    runtime = core.tool_runtime
    return runtime.read_batches(calls) if isinstance(runtime, ToolRegistry) else [[call] for call in calls]


def _start(core, call):
    core.events.emit(core.session_id, 'tool_execution_start', {
        'tool_call_id':str(call.get('tool_call_id','')), 'tool_id':str(call.get('tool_id','')),
        'target':describe_tool_call(str(call.get('tool_id','')), call.get('arguments')),
    }, command_id=core._active_command_id)


def _cancelled(core, call):
    return ToolResult(tool_call_id=str(call.get('tool_call_id','')), tool_id=str(call.get('tool_id','')),
        ok=False, error='agent_timeout' if core._timeout_requested else 'agent_aborted')


def _latest_address(core):
    """The address the last node read returned, so a refusal can print the values instead of pointing at them.

    Read only when a refusal names an address field: the branch of an 8 MB session costs time on every
    step, and the common case is that no address field is missing.
    """
    return latest_inspected_address(core.repository, core.session_id)


def latest_inspected_address(repository, session_id):
    """The target and node context of the node the model last read, as that read showed them."""
    try:
        for entry in reversed(repository.get_branch(session_id, payload_entry_types=frozenset({"message"}))):
            payload = getattr(entry, "payload", None) or {}
            if payload.get("role") != "tool" or payload.get("name") not in ADDRESS_READERS:
                continue
            try:
                content = json.loads(payload.get("content") or "")
            except (TypeError, ValueError):
                continue
            address = (content.get("output") or {}).get("inspected_address") if isinstance(content, dict) else None
            if isinstance(address, dict):
                return address
    except Exception:
        return None
    return None


def latest_disclosed_head(repository, session_id):
    """The chain head the model was last shown, and when: by a node read or by the first-turn prefetch."""
    try:
        entries = repository.get_branch(session_id, payload_entry_types=frozenset({"message", "custom_message"}))
    except Exception:
        return None, None
    from .initial_plan_facts import disclosed_seed_head

    for entry in reversed(entries):
        payload = getattr(entry, "payload", None) or {}
        if payload.get("role") == "tool" and payload.get("name") in ADDRESS_READERS:
            try:
                found = json.loads(payload.get("content") or "")
            except (TypeError, ValueError):
                continue
            for key in ("output", "inspected_address", "preconditions", "active_head_run_id"):
                found = found.get(key) if isinstance(found, dict) else None
            head = found
        elif payload.get("name") == "workbench_data_prefetch":
            head = disclosed_seed_head(payload.get("content") or "")
        else:
            continue
        if isinstance(head, str) and head:
            return head, entry.created_at
    return None, None


def _unbound_step(core, step_id):
    from .plans import PlanStore

    plan = PlanStore(core.repository.root).current(core.session_id)
    return plan and any(s.step_id == step_id and s.status == "pending" and s.proposal_ref is None for s in plan.steps)


async def _invoke(core, call, tool_context):
    call_id = str(call.get('tool_call_id',''))
    tool_id = str(call.get('tool_id', ''))
    if getattr(core, "_proposals_closed", False):
        return ToolResult(tool_call_id=call_id, tool_id=tool_id, ok=False, error="proposals_closed",
                          error_details=[{"message": WRAP_UP.format(steps=core._idle_steps)}])
    if (tool_id != "update_plan" and core._steps_used in {1, 2}
            and getattr(core, "initial_plan_context", None) is not None
            and core._initial_plan_context_recorded(core._active_command_id)):
        return ToolResult(tool_call_id=call_id, tool_id=tool_id, ok=False,
                          error="initial_plan_tool_not_offered",
                          error_details=[{"message": "Use update_plan to save the draft before calling other tools."}])
    try:
        from .request_details import DETAIL_TOOL
        scoped = tool_id in {DETAIL_TOOL, "run_operation", "inspect_operation_contract"}
        catalog = tool_catalog(core)
        request_scope = {"request_tool_names": list(catalog.names)} if scoped else {}
        args = call.get("arguments")
        if tool_id == "run_operation" and isinstance(args, dict) and "plan_step_id" in args and len(args) > 1:
            tool_context = {**(tool_context or {}), "unbound_step": lambda key: _unbound_step(core, key)}
        original = (tool_context or {}).get("offered_tools")
        if original is not None:
            from .progressive import offered_call, workflow_form_conflict

            discovery = tool_context["discovery"]
            current = catalog.names
            offered = current & set(original)
            if not offered_call(call, offered, discovery=discovery, plan_reference=tool_context.get("plan_reference", True)):
                guidance = "Nothing ran. Use only tools and forms in the next request."
                if tool_id == "run_operation" and tool_id in offered and discovery:
                    tool = catalog[tool_id]
                    if discovery == "workflow" and (detail := workflow_form_conflict(
                            call.get("arguments"), [tool], tool_context)):
                        return ToolResult(tool_call_id=call_id, tool_id=tool_id, ok=False,
                                          error="invalid_tool_arguments", error_details=[detail])
                    schema = tool.get("input_schema", {})
                    runtime = getattr(core, "tool_runtime", None)
                    if isinstance(runtime, ToolRegistry) and (hint := proposal_form_hint(
                            runtime, core.session_id, schema, args, tool_context, workflow=discovery == "workflow")):
                        return ToolResult(tool_call_id=call_id, tool_id=tool_id, ok=False,
                                          error="tool_not_offered", error_details=[hint])
                    requested = args.get("operation_id") if isinstance(args, dict) else None
                    if (DETAIL_TOOL in offered and requested != "operation.multi_step"
                            and requested in schema.get("properties", {}).get("operation_id", {}).get("enum", ())
                            and ("allowed_operations" not in tool_context
                                 or requested in (tool_context["allowed_operations"] or ()))):
                        guidance = ('Nothing ran. For a standalone operation call inspect_request_details(tools=["run_operation"]) '
                                    'first. Follow its own target with changes contract. Omit plan_step_id for new work.')
                    elif isinstance(args, dict) and "plan_step_id" in args and len(args) > 1:
                        guidance = ("Nothing ran. For new proposals omit plan_step_id. Send only source and intent, "
                                    "or a separate direct workflow once enabled. A prepared step takes plan_step_id alone.")
                    else:
                        guidance = ("Nothing ran. Pair source only with intent. For a direct workflow, inspect "
                                    "operation.multi_step with step_operation_ids, then use target with changes.")
                return ToolResult(tool_call_id=call_id, tool_id=tool_id, ok=False, error="tool_not_offered",
                                  error_details=[{"message": guidance}])
            request_scope = {"request_tool_names": sorted(offered)}
            if discovery and tool_id == DETAIL_TOOL:
                request_scope["discoverable_tool_names"] = sorted(current)
        return await core.tool_runtime.execute(call, session_id=core.session_id, metadata={
            **(tool_context or {}), **request_scope, 'command_id':core._active_command_id, 'provider_step':core._steps_used,
            'address_snapshot':lambda: _latest_address(core),
            'tool_call_id':call_id, 'invocation_id':invocation_id(core.session_id,core._active_command_id,core._steps_used,call_id)})
    except asyncio.CancelledError:
        if core._timeout_requested or core._abort_requested:
            return _cancelled(core,call)
        raise
    except Exception:
        return ToolResult(tool_call_id=call_id,tool_id=str(call.get('tool_id','')),ok=False,error='tool_runtime_error')


def ran_nothing(core, result):
    """A refused read, or a request refused while it was validated: the failure changed nothing and produced no result."""
    read_only = isinstance(core.tool_runtime, ToolRegistry) and core.tool_runtime.is_read_only(result.tool_id)
    form_error = (result.tool_id == "run_operation" and result.error in {"tool_not_offered", "ToolVisibleError"}
                  and result.output is None and result.error_details
                  and result.error_details[0].get("validation_only") is True)
    return not result.ok and (read_only or bool(form_error) or result.error in agent_input_fault_names())


IDLE_STREAK_NOTICE = 4
WRAP_UP = ("{steps} steps in a row produced nothing: calls were refused, or replayed evidence that had not changed. "
           "Proposals and reads are closed for this turn. Answer now with what is already verified, and name exactly "
           "what blocks the rest. Do not call tools again; the next call will not execute.")


def _idle_note(core, result, refused_before):
    """What a call adds when it repeats an earlier refusal, or when a run of steps produced nothing."""
    note = {}
    if refused_before > 1:
        note["refused_before_this_turn"] = refused_before
        note["guidance"] = ("This call repeats one already refused in this turn, with the same arguments. The "
                            "refusal will not change until the arguments or the state it names change.")
        core.events.emit(core.session_id, 'loop_guard',
                         {'tool_id': result.tool_id, 'reason': 'repeated_refusal',
                          'refusal_count': refused_before}, command_id=core._active_command_id)
    if core._idle_steps >= IDLE_STREAK_NOTICE and "guidance" not in note:
        note["idle_steps"] = core._idle_steps
        note["guidance"] = ("{0} steps in a row produced nothing. Change what the refusals name, or answer with what "
                            "is verified and say what blocks the rest.".format(core._idle_steps))
        core.events.emit(core.session_id, 'loop_guard',
                         {'tool_id': result.tool_id, 'reason': 'idle_streak',
                          'idle_steps': core._idle_steps}, command_id=core._active_command_id)
    return note


REPLAY_LIMIT = 3


def _close_proposals(core, result):
    """At the idle limit the turn stops offering tools and asks for what is verified, as Codex and Claude Code do.

    Inspections replayed unchanged REPLAY_LIMIT times in a row close it sooner: explore-refusals-20261211, qrdata 355,
    alternated two already-answered reads for eight steps before the idle limit stopped it.
    """
    limit = core._budget.max_idle_steps
    replays = getattr(core, "_replays_in_a_row", 0)
    if core._proposals_closed or (core._idle_steps < limit and replays < REPLAY_LIMIT):
        return
    core._proposals_closed = True
    core.events.emit(core.session_id, 'loop_guard',
                     {'tool_id': result.tool_id, 'reason': 'proposals_closed', 'idle_steps': core._idle_steps},
                     command_id=core._active_command_id)
    core.repository.append_once(core.session_id, 'custom_message', {
        'message_type': 'idle_wrap_up', 'audience': 'model', 'model_role': 'user',
        'name': 'workbench_idle_wrap_up', 'content': WRAP_UP.format(steps=core._idle_steps),
        'command_id': core._active_command_id,
    }, key=core._active_command_id, stage='idle_wrap_up')


EVIDENCE_KEYS = frozenset({'artifact_id', 'operation_record_id', 'result_ref', 'run_id', 'schema_id'})


def _evidence_ids(output, limit: int = 40) -> set[str]:
    """The ids a result names, two levels deep and in the first ``limit`` items of each list: a new one
    means the step produced something. Nothing here is shown; it only compares two results."""
    found: set[str] = set()

    def walk(node, depth: int) -> None:
        if depth > 2:
            return
        if isinstance(node, Mapping):
            for key, value in node.items():
                if isinstance(value, str) and key in EVIDENCE_KEYS and 0 < len(value) <= 200:
                    found.add(f"{key}:{value}")
                walk(value, depth + 1)
        elif isinstance(node, list):
            for item in islice(node, limit):
                walk(item, depth + 1)

    walk(output, 0)
    return found


def _fresh_evidence(core, result) -> bool:
    """A result that names an id this turn had not seen yet, or names none, moved the work forward."""
    if not result.ok:
        return False
    ids = _evidence_ids(getattr(result, "output", None))
    fresh = ids - core._seen_evidence
    core._seen_evidence |= ids
    return bool(fresh) or not ids


@dataclass(frozen=True, slots=True)
class PublishedCall:
    result: ToolResult
    recovery: dict | None
    fingerprint: str


def _publish(core, call, result, recovered=None):
    repeated = False
    refused_before = 0
    fingerprint = core._tool_call_fingerprint(call)
    refused = not result.ok or receipt_state(result.to_payload()) is OperationState.NOT_SAVED
    if refused:
        refused_before = core._refused_tool_calls.get(fingerprint, 0) + 1
        core._refused_tool_calls[fingerprint] = refused_before
    elif isinstance(core.tool_runtime, ToolRegistry) and core.tool_runtime.is_read_only(result.tool_id):
        data = json.dumps(result.output, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
        digest = hashlib.sha256(data.encode()).hexdigest()
        repeated = core._answered_tool_calls.get(fingerprint) == digest
        core._answered_tool_calls[fingerprint] = digest
    core._replays_in_a_row = getattr(core, "_replays_in_a_row", 0) + 1 if repeated else 0
    fresh = not refused and _fresh_evidence(core, result)
    core._idle_steps = 0 if (not repeated and fresh) else core._idle_steps + 1
    if recovered is not None:
        payload = recovered
    else:
        payload = result.to_payload()
        if repeated:
            payload = {**payload,'already_answered_this_turn':True,'guidance':
                'This exact inspection was already answered in this turn; its evidence is unchanged. '
                'Stop inspecting and either submit a proposal or answer the user.'}
            core.events.emit(core.session_id,'loop_guard',{'tool_id':result.tool_id,'reason':'repeated_inspection_replayed'},
                command_id=core._active_command_id)
        if refused:
            payload = {**payload, **_idle_note(core, result, refused_before)}
        if getattr(result, "error_id", None):
            core.events.emit(core.session_id, 'tool_error',
                             {'error_id': result.error_id, 'tool_id': result.tool_id,
                              'error_class': result.error}, command_id=core._active_command_id)
        _close_proposals(core, result)
        payload = core._annotate_step_budget(payload)
    recovery = payload.get('bounded_recovery') if recovered is not None else None
    if recovery is None:
        recovery = record_failure(core.repository,core.session_id,core._active_command_id,core._steps_used,call,payload,
            ran_nothing=ran_nothing(core,result))
    if recovery is not None:
        if recovered is None:
            payload = {**payload,'bounded_recovery':recovery}
        core._last_tool_failure = recovery['reason']
    _record_receipt(core, call, result, payload)
    return PublishedCall(result, recovery, fingerprint)


def _record_receipt(core, call, result, payload):
    if core.turn_journal:
        entry = core.turn_journal.result_message(core,call,payload)
    else:
        entry = core.repository.append(core.session_id,'message',{'role':'tool','tool_call_id':result.tool_call_id,
            'name':result.tool_id,'command_id':core._active_command_id,
            'content':json.dumps(payload,ensure_ascii=False,sort_keys=True)})
    effect = isinstance(core.tool_runtime, ToolRegistry) and core.tool_runtime.has_effect(result.tool_id)
    state = receipt_state(payload) if effect else None
    core.events.emit(core.session_id,'tool_execution_end',{'tool_call_id':result.tool_call_id,'tool_id':result.tool_id,
        'ok':result.ok and state not in NOT_DONE,'entry_id':entry.entry_id,'error':result.error,
        **({'state':state.value} if state else {})},command_id=core._active_command_id)


def _from_receipt(call,payload):
    return ToolResult(tool_call_id=str(call.get('tool_call_id','')),tool_id=str(call.get('tool_id','')),
        ok=payload['ok'],output=payload.get('output'),error=payload.get('error'),error_details=payload.get('error_details'))


def _is_read(core, call):
    return isinstance(core.tool_runtime, ToolRegistry) and core.tool_runtime.is_read_only(str(call.get('tool_id','')))


async def run_single(core,call,*,tool_context,skip=None):
    original = core.turn_journal.original_receipt(core,call) if core.turn_journal else None
    if skip == "awaiting_confirmation" and (original is None or original.get("error") == skip):
        result = ToolResult(str(call["tool_call_id"]), str(call.get("tool_id", "")), False,
                            output={"executed": False, "status": "skipped"}, error=skip)
        _record_receipt(core, call, result, original or result.to_payload())
        return None
    _start(core,call)
    if original is not None:
        return _publish(core,call,_from_receipt(call,original),original)
    closed = None if skip or _is_read(core, call) else closed_step_reason(
        core.repository, core.session_id, core._active_command_id, call)
    if closed is not None:
        result = ToolResult(tool_call_id=str(call.get('tool_call_id','')),tool_id=str(call.get('tool_id','')),
                            ok=False,error='analysis_recovery_limit',output={'executed':False},
                            error_details=[{'message':closed}])
    elif skip:
        result = ToolResult(tool_call_id=str(call.get('tool_call_id','')),tool_id=str(call.get('tool_id','')),
                            ok=False,error=skip,output={'executed':False})
    else:
        if core.turn_journal:
            core.turn_journal.before_tool(core,call)
        task = asyncio.create_task(_invoke(core,call,tool_context))
        core._active_tool_task = task
        try:
            result = await task
        except asyncio.CancelledError:
            # A task cancelled before its first step never enters _invoke's
            # handler. Owner cancellation still owes the original call a receipt.
            if not (core._timeout_requested or core._abort_requested):
                raise
            result = _cancelled(core,call)
        finally:
            if core._active_tool_task is task:
                core._active_tool_task = None
    return _publish(core,call,result)


async def run_reads(core,calls,*,tool_context):
    """Admit all intents first; settle every outcome before returning control."""
    originals = {}
    for call in calls:
        _start(core,call)
        original = core.turn_journal.original_receipt(core,call) if core.turn_journal else None
        originals[call['tool_call_id']] = original
        if original is None and core.turn_journal:
            core.turn_journal.before_tool(core,call)
    semaphore = asyncio.Semaphore(READ_CONCURRENCY)
    async def invoke(call):
        async with semaphore:
            return await _invoke(core,call,tool_context)
    fresh = [call for call in calls if originals[call['tool_call_id']] is None]
    tasks = [asyncio.create_task(invoke(call)) for call in fresh]
    try:
        results = await asyncio.gather(*tasks,return_exceptions=True)
    except asyncio.CancelledError:
        if not (core._abort_requested or core._timeout_requested):
            raise
        results = await asyncio.gather(*tasks,return_exceptions=True)
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
    produced = {}
    for call, result in zip(fresh,results,strict=True):
        if isinstance(result,asyncio.CancelledError) and (core._abort_requested or core._timeout_requested):
            result = _cancelled(core,call)
        elif isinstance(result,BaseException):
            raise result
        produced[call['tool_call_id']] = result
    # Model-visible results keep request order. This is also the ordinary
    # receipt/repair pipeline; parallel reads create no second receipt owner.
    return {call['tool_call_id']:_publish(core,call,
        _from_receipt(call,originals[call['tool_call_id']]) if originals[call['tool_call_id']] is not None
        else produced[call['tool_call_id']], originals[call['tool_call_id']]) for call in calls}


def _observe(core, published):
    result = published.result
    if not result.ok and result.error in {"agent_aborted", "agent_timeout", "tool_runtime_error"}:
        return result.error
    if core._abort_requested:
        return "agent_timeout" if core._timeout_requested else "agent_aborted"
    if result.error == "analysis_recovery_limit":
        core._last_tool_failure = str((result.error_details or [{}])[0].get("message") or core._last_tool_failure or "")[:300]
        return None
    if published.fingerprint == core._last_tool_call_fingerprint:
        core._consecutive_identical_tool_calls += 1
    else:
        core._last_tool_call_fingerprint = published.fingerprint
        core._consecutive_identical_tool_calls = 1
    if core._consecutive_identical_tool_calls >= core._budget.max_consecutive_identical_tool_calls:
        core.events.emit(core.session_id, "loop_guard", {"tool_id": result.tool_id,
                         "repetition_count": core._consecutive_identical_tool_calls, "reason": "identical_tool_call"},
                         command_id=core._active_command_id)
        return "repeated_tool_call_limit"
    core._tools_used.append(result.tool_id)
    if not result.ok:
        details = result.error_details or []
        first = details[0] if details and isinstance(details[0], Mapping) else {}
        core._last_tool_failure = str(first.get("message") or result.error or "")[:300]


async def run_batch(core, calls, *, tool_context):
    """Settle calls in order. Only adjacent reads overlap. A review leaves later calls unstarted."""
    stop, review = None, None
    closed = advanced = False
    for group in partition(core, calls):
        settled = {}
        if len(group) > 1 and not (stop or review):
            task = asyncio.create_task(run_reads(core, group, tool_context=tool_context))
            core._active_tool_task = task
            try:
                settled = await task
            finally:
                if core._active_tool_task is task:
                    core._active_tool_task = None
        for call in group:
            published = settled.get(call["tool_call_id"])
            if published is None:
                published = await run_single(core, call, tool_context=tool_context,
                                             skip="awaiting_confirmation" if review else stop)
            if published is None:
                continue
            if error := _observe(core, published):
                return error, None
            result = published.result
            if published.recovery and published.recovery["exhausted"]:
                if published.recovery.get("independent_steps"):
                    advanced = True
                else:
                    stop = "analysis_recovery_limit"
            elif result.error == "analysis_recovery_limit":
                closed = True
            elif result.ok:
                advanced = True
            if review is None and review_ready(result.ok, result.output):
                review = result.output
    if any(call.get("tool_id") == "delegate_plan_step" for call in calls):
        from .delegation import CHILD_CALLS, charge_key
        spent = core.repository.count_on_branch(core.session_id, entry_type="delegated_allowance",
                                               key=charge_key(core._active_command_id, core._steps_used))
        core._steps_used += CHILD_CALLS * spent
    if closed and not (stop or review):
        core._closed_step_batches += 1
        if core._closed_step_batches > 1 or not advanced:
            stop = "analysis_recovery_limit"
    return stop, review

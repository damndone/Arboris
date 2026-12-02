"""Durable two-attempt recovery for a logical tool/operation step.

Failure records belong to the current user command and active session branch.
Changing numerical tuning, labels or call IDs does not reset that step. A new
explicit user command has its own budget; this module never retries an effect.
"""
from __future__ import annotations

import json
import re
from collections.abc import Mapping

from ..canonical import sha256_canonical

ATTEMPT_LIMIT = 2


def same_analysis_request(question, source_hashes):
    """Only the originating analysis or a request to continue it may advance its delivery."""
    if question:
        # A partial plan can outlive its command. A coefficient question or
        # a stop request must not silently resume that plan's full analysis.
        if re.search(r'停止|暂停|取消|\b(?:stop|pause|cancel)\b', question, re.I):
            return False
        explicit = re.fullmatch(r'\s*(?:请)?(?:继续|完成)(?:(?:原|全部|完整)?(?:分析|研究))?(?:和报告)?[。！!]?\s*'
                                r'|\s*(?:please\s+)?(?:continue|complete|finish)(?:\s+the)?\s+(?:analysis|research)[.!]?\s*',
                                question, re.I)
        # A request to finish this analysis, in any wording (the harness's
        # "请继续，把这项分析做完……" failed the exact match above, so three
        # nudges in the paid fix2 round ended with the bare partial note).
        # A narrowed request ("继续，但只告诉我系数") does not match.
        finish = re.search(r'(?:继续|做完|完成|接着做).{0,12}(?:分析|研究)|(?:分析|研究).{0,8}(?:做完|完成)'
                           r'|\b(?:continue|finish|complete)\b.{0,24}\b(?:analysis|analyses|research)\b',
                           question, re.I)
        if source_hashes and sha256_canonical(question) not in source_hashes and not explicit and not finish:
            return False
    return True


def prepare_completion_recovery(core, payload, entry):
    """Persist one bounded correction; restart reuses it and the original budget."""
    result = payload.get('completion_check') or {}
    if (payload.get('stop_reason') != 'stop' or payload.get('tool_calls')
            or result.get('status') != 'partial' or result.get('recovery_action') != 'inspect_and_repair'
            or not core._has_step_left()):
        return False
    source = result.get('recovery_question_sha256')
    if not same_analysis_request(getattr(core, '_user_text', None), (source,) if source else ()):
        return False
    previous = [e for e in core.repository.get_branch(core.session_id)
                if e.entry_type == 'custom_message' and e.payload.get('message_type') == 'completion_recovery'
                and e.payload.get('command_id') == core._active_command_id]
    if any(e.payload.get('candidate_entry_id') == entry.entry_id for e in previous):
        return True
    if len(previous) >= ATTEMPT_LIMIT:
        return False
    action = ('Follow the exact next step below; inspect only if a required binding is absent. '
              if result.get('next_step') else
              'Call inspect_analysis_completion to obtain exact verified artifact bindings and repair_steps. ')
    scope = ('This is a focused question with an already-computed result. Bind that result and its source '
        'through update_plan, keeping scope question and playbooks empty. Do not add models, diagnostics '
        'or a full report merely to create a completion contract. '
        if result.get('recovery_scope') == 'question' else
        'Bind exactly one primary model chosen by the fixed research question/specification; other '
        'predeclared fits belong in sensitivity. If AR has not been requested for the fixed native IV fit, '
        'propose iv.ar_confidence explicitly through the shared operation path. Use an actual report '
        'that covers all selected models, diagnostics, sensitivity and new AR evidence, composing one '
        'through the existing operation path if needed. ')
    content = ('The delivery gate still reports partial completion. Continue this same analysis within '
        'the ORIGINAL remaining command budget, plan, source, permissions and approval rules. '
        + action + scope + 'Do not select by significance, guess artifact IDs, '
        'refit merely to repair a reference, or weaken completion. Stop for approval, '
        'a scientific/method limitation, or an unresolved selection that needs the user; state the '
        'precise remaining gap instead of claiming completion.\nMissing: '
        + json.dumps(result.get('missing', [])[:32], ensure_ascii=False)
        + _next_step(result))[:6000]
    core.repository.append_once(core.session_id, 'custom_message', {
        'message_type': 'completion_recovery', 'audience': 'model', 'model_role': 'user',
        'name': 'workbench_completion_recovery', 'content': content,
        'command_id': core._active_command_id, 'candidate_entry_id': entry.entry_id,
        'attempt': len(previous)+1, 'limit': ATTEMPT_LIMIT,
    }, key=core._active_command_id, stage='completion_recovery:' + entry.entry_id)
    return True


def _next_step(result):
    """The gate's concrete next action, so the repair is a proposal, not a guess."""
    lines = []
    if result.get('next_step'):
        lines.append('Next step: ' + str(result['next_step']))
    if result.get('compose_report'):
        lines.append('compose_report: ' + json.dumps(result['compose_report'], ensure_ascii=False))
    if result.get('sensitivity_options'):
        lines.append('sensitivity_options: ' + json.dumps(result['sensitivity_options'], ensure_ascii=False))
    if result.get('primary_candidates'):
        lines.append('primary_candidates: ' + json.dumps(result['primary_candidates'], ensure_ascii=False))
    return ('\n' + '\n'.join(lines)) if lines else ''


async def continue_completion_recovery(core, payload, entry, *, request_id, context_fingerprint, tool_context):
    command = core._active_command_id
    core.events.emit(core.session_id, 'message_end', {'entry_id': entry.entry_id,
        'content': payload['content'], 'stop_reason': 'revised', 'error': None}, command_id=command)
    core.events.emit(core.session_id, 'turn_end', {'stop_reason': 'completion_recovery'}, command_id=command)
    core.events.emit(core.session_id, 'save_point', {'entry_id': entry.entry_id,
        'context_fingerprint': context_fingerprint}, command_id=command)
    core._active_request_id = None
    core._active_message_started = False
    core._active_turn_started = False
    if core.turn_journal:
        core.turn_journal.save(core, 'ready')
    return await core._run_turn(None, append_user=False, tool_context=tool_context)


def failure_scope(repository, session_id, call):
    arguments = call.get('arguments')
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except (ValueError, TypeError):
            arguments = {}
    arguments = arguments if isinstance(arguments, Mapping) else {}
    if call.get('tool_id') == 'run_operation' and set(arguments) == {'request_ref'}:
        from .operation_request_refs import RequestRefError, read
        try:
            # Scope an error by the immutable original request, not by its short
            # spelling. This read grants no execution authority and changes no call SHA.
            arguments = read(repository, session_id=session_id, request_ref=arguments['request_ref'])['arguments']
        except RequestRefError:
            pass  # Unverified refs retain the ordinary unknown-operation failure scope.
    bound_step = None
    if call.get('tool_id') == 'run_operation' and 'proposal_ref' in arguments:
        from .plan_preflight import PlanBindingError, resolve_proposal
        from .plans import PlanError, PlanProposalRef, PlanStore
        try:
            ref = PlanProposalRef.from_dict(arguments['proposal_ref'])
            proposal = resolve_proposal(repository, session_id, ref)
            arguments = proposal.to_dict()
            plan = PlanStore(repository.root).current(session_id)
            if plan and plan.status == 'approved':
                bound_step = next(((plan.plan_id, step.step_id) for step in plan.steps if step.proposal_ref == ref), None)
        except (PlanError, PlanBindingError):
            pass  # Inventing or changing an unverified selector must not buy another attempt.
    target = arguments.get('target') or arguments.get('source') or arguments
    target = target if isinstance(target, Mapping) else {}
    changes = arguments.get('changes')
    steps = changes.get('steps', []) if isinstance(changes, Mapping) else []
    steps = steps if isinstance(steps, list) else []
    return {'tool_id': call.get('tool_id'), 'operation_id': arguments.get('operation_id'),
        **({'bound_step': bound_step} if bound_step else {}),
        'source': {k: target.get(k) for k in ['run_id', 'artifact_id', 'node_ref']},
        'operations': sorted({s['operation_id'] for s in steps if isinstance(s, Mapping)
                              and isinstance(s.get('operation_id'), str)})}


def independent_plan_step(repository, session_id, scope):
    """Scheduling hint only. The ordinary tool admission path owns all permissions."""
    from .plans import PlanStore, scope_for

    try:
        plan = PlanStore(repository.root).current(session_id)
    except (OSError, ValueError, KeyError):
        return False
    if plan is None or plan.status != 'approved':
        return False
    attempted = set(scope['operations']) or {str(scope['operation_id'] or scope['tool_id'])}
    bound_step = scope.get('bound_step')
    for step in plan.steps:
        other_binding = bound_step and step.proposal_ref and (plan.plan_id, step.step_id) != bound_step
        if not (other_binding or attempted.isdisjoint(step.operation_ids)):
            continue
        if scope_for(plan, list(step.operation_ids), proposal_ref=step.proposal_ref, bound_preflight_ready=True)['in_plan']:
            return True
    return False


def scope_keys(scope):
    key = sha256_canonical(scope)
    if 'bound_step' in scope:
        return key, sha256_canonical({k: v for k, v in scope.items() if k != 'bound_step'})
    return key, key


def _attempts(failures, base, key):
    """Unbound attempts are shared; two independently bound failures never add together."""
    from collections import Counter
    counts = Counter(r['scope_sha256'] for r in failures)
    unbound = counts.pop(base, 0)
    return unbound + (max(counts.values(), default=0) if key == base else counts[key])


def _blocked(failures, base):
    keys = {r['scope_sha256'] for r in failures} | {base}
    blocked = {}
    for key in keys:
        if _attempts(failures, base, key) >= ATTEMPT_LIMIT:
            relevant = next(r for r in reversed(failures) if key == base or r['scope_sha256'] in {key, base})
            blocked[key] = relevant['reason']
    if sum(r['scope_sha256'] == base for r in failures) >= ATTEMPT_LIMIT:
        blocked['unbound:' + base] = failures[-1]['reason']
    return blocked


def restore_exhausted(core):
    """Reconstruct the command-local blocklist on the active branch after process loss."""
    from .tools import ToolRegistry

    groups = {}
    for entry in core.repository.get_branch(core.session_id, payload_entry_types=frozenset({'analysis_step_failure'})):
        data = entry.payload
        if entry.entry_type != 'analysis_step_failure' or data['command_id'] != core._active_command_id:
            continue
        if isinstance(core.tool_runtime, ToolRegistry) and core.tool_runtime.is_read_only(data['tool_id']):
            continue
        base = data.get('base_sha256', data['scope_sha256'])
        groups.setdefault(base, []).append(data)
    for base, failures in groups.items():
        core._exhausted_steps.update(_blocked(failures, base))


def record_failure(repository, session_id, command_id, provider_step, call, payload):
    output = payload.get('output')
    output = output if isinstance(output, Mapping) else {}
    operation = output.get('operation')
    operation = operation if isinstance(operation, Mapping) else {}
    failed = (payload.get('ok') is False or operation.get('status') == 'failed'
              or output.get('status') in {'failed', 'needs_target_decision'}
              or output.get('executed') is False and (output.get('error') or output.get('denied')))
    # Malformed arguments ran nothing: they are answered with the schema error, as in Codex,
    # and do not spend the step's two analysis attempts (a live turn stopped after one).
    if not failed or payload.get('error') in {'agent_aborted', 'agent_timeout', 'tool_runtime_error', 'analysis_recovery_limit',
                                              'invalid_tool_arguments'}:
        return None
    scope = failure_scope(repository, session_id, call)
    scope_hash, base_hash = scope_keys(scope)
    details = payload.get('error_details') or []
    first = details[0] if details and isinstance(details[0], Mapping) else {}
    reason = str(first.get('message') or operation.get('error') or output.get('error')
                 or output.get('reason') or payload.get('error') or output.get('status'))[:300]
    invocation = sha256_canonical([command_id, provider_step, call.get('tool_call_id')])
    repository.append_once(session_id, 'analysis_step_failure', {
        'command_id': command_id, 'scope_sha256': scope_hash, 'tool_id': call.get('tool_id'),
        **({'base_sha256': base_hash} if base_hash != scope_hash else {}),
        'reason': reason, 'invocation_sha256': invocation,
    }, key=invocation, stage='analysis_step_failure')
    records = [e.payload for e in repository.get_branch(session_id, payload_entry_types=frozenset({'analysis_step_failure'}))
               if e.entry_type == 'analysis_step_failure' and e.payload['command_id'] == command_id]
    matching = [r for r in records if r.get('base_sha256', r['scope_sha256']) == base_hash]
    attempts = _attempts(matching, base_hash, scope_hash)
    return {'attempts': attempts, 'limit': ATTEMPT_LIMIT, 'exhausted': attempts >= ATTEMPT_LIMIT,
        **({'blocked_scopes': _blocked(matching, base_hash)} if attempts >= ATTEMPT_LIMIT else {}),
        'reason': reason, 'scope_sha256': scope_hash,
        'guidance': ('Stop automatic retries of this step. Report this gap and its cause. Continue independent steps under existing permissions.'
                     if attempts >= ATTEMPT_LIMIT else
                     'A project denial cannot be retried. Continue only with a separately permitted operation or report the blocked work.'
                     if output.get('denied') is True else
                     'Inspect the actual failure before one remaining corrective attempt. Preserve source and approval requirements; do not tune to obtain significance.')}

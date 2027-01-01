"""Durable two-attempt recovery for a logical tool/operation step.

Failure records belong to the current user command and active session branch.
Changing numerical tuning, labels or call IDs does not reset that step. A step
whose two attempts are spent is closed for the command; independent steps of an
approved plan continue. A new explicit user command has its own budget; this
module never retries an effect.
"""
from __future__ import annotations

import json
import re
from collections.abc import Mapping

from ..canonical import load_request_json, sha256_canonical
from .bounds import head
from .step_attempts import (
    ATTEMPT_LIMIT, approved_plan, attempts, closed_attempts, continues_plan, model_families, named_step, prepared_arguments,
    runnable_without,
)
from .turn_messages import detect_language

REASON_LIMIT = 600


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


def _request_hashes(result):
    """The request a delivery answers: the plan's own question and the person's words the plan was saved for.

    W0 dev18-ask on 90fcbe68: plan.question is the model's restatement, so in five of six tasks the first command's
    recovery never matched the person's request and each task waited for a nudge.
    """
    hashes = [result.get('recovery_question_sha256'), *(result.get('analysis_request_sha256') or ())]
    return tuple(dict.fromkeys(item for item in hashes if item))


def prepare_completion_recovery(core, payload, entry):
    """Persist one bounded correction; restart reuses it and the original budget."""
    result = payload.get('completion_check') or {}
    if (payload.get('stop_reason') != 'stop' or payload.get('tool_calls')
            or result.get('status') != 'partial' or result.get('recovery_action') != 'inspect_and_repair'
            or getattr(core, '_proposals_closed', False) or not core._has_step_left()):
        return False
    if result.get('recovery_scope') == 'plan_steps':
        records = _command_failures(core.repository, core.session_id, core._active_command_id)
        if len(records) >= ATTEMPT_LIMIT and not runnable_without(approved_plan(core.repository, core.session_id), records):
            return False
    source = result.get('recovery_question_sha256')
    if not same_analysis_request(getattr(core, '_user_text', None), _request_hashes(result)):
        return False
    gap = sha256_canonical(sorted(result.get('missing', [])))
    attempts = 0
    already_sent = False
    for receipt in _recovery_receipts(core):
        if receipt.get('command_id') == core._active_command_id:
            if receipt.get('candidate_entry_id') == entry.entry_id:
                return True
            attempts += 1
        if receipt.get('question_sha256') == source:
            already_sent |= (receipt.get('missing_sha256') == gap
                             or result.get('recovery_scope') == receipt.get('recovery_scope') == 'focused_evidence')
    if attempts >= ATTEMPT_LIMIT or already_sent:
        return False
    missing, more_missing = head(result.get('missing', []), 32)
    action = ('Follow the exact next step below; inspect only if a required binding is absent. '
              if result.get('next_step') else
              'Call inspect_analysis_completion to obtain exact verified artifact bindings and repair_steps. ')
    if result.get('recovery_scope') == 'plan_steps':
        scope = 'Check the missing approved steps and their existing receipts before proposing outstanding work. '
    elif result.get('recovery_scope') == 'focused_evidence':
        scope = ('Obtain the missing evidence for this question through the authorized Workbench tools. '
                 'Use existing receipts when available. ')
    else:
        scope = ('This is a focused question with an already-computed result. Bind that result and its source '
            'through update_plan, keeping scope question and playbooks empty. Do not add models, diagnostics '
            'or a full report merely to create a completion contract. '
            if result.get('recovery_scope') == 'question' else
            'Bind exactly one primary model chosen by the fixed research question/specification; other '
            'predeclared fits belong in sensitivity. '
            + ('If AR has not been requested for the fixed native IV fit, propose iv.ar_confidence explicitly '
               'through the shared operation path. ' if any(str(code).startswith('iv:') for code in missing) else '')
            + 'Use an actual report that covers all selected models, diagnostics, sensitivity'
            + (' and new AR evidence' if any(str(code).startswith('iv:') for code in missing) else '')
            + ', composing one through the existing operation path if needed. ')
    content = ('The delivery gate still reports partial completion. Continue this same analysis within '
        'the ORIGINAL remaining command budget, plan, source, permissions and approval rules. '
        + action + scope + 'Do not select by significance, guess artifact IDs, '
        'refit merely to repair a reference, or weaken completion. Stop for approval, '
        'a scientific/method limitation, or an unresolved selection that needs the user; state the '
        'precise remaining gap instead of claiming completion.\nMissing: '
        + json.dumps(missing, ensure_ascii=False) + (f" and {more_missing} more" if more_missing else '')
        + _next_step(result))[:6000]
    return _send_back(core, entry, content, 'completion_recovery', {
        'attempt': attempts + 1, 'limit': ATTEMPT_LIMIT,
        'recovery_scope': result.get('recovery_scope'), 'question_sha256': source, 'missing_sha256': gap})


def prepare_numeric_hold_recovery(core, payload, entry):
    """A final reply held only by numbers no result supports is sent back once, naming those numbers.

    W0 dev18-ask missing_mar on 90fcbe68 (2026-12-13): every requirement was verified, the reply wrote a derived
    +15.6 that matched no result, the check marked it and the model repeated it through eight nudges.
    """
    result = payload.get('completion_check') or {}
    unverified = [item for item in (payload.get('numeric_check') or {}).get('unverified') or ()
                  if isinstance(item, Mapping) and item.get('text')]
    if (payload.get('stop_reason') != 'stop' or payload.get('tool_calls') or not unverified
            or result.get('status') != 'requirements_met' or result.get('missing')
            or getattr(core, '_proposals_closed', False) or not core._has_step_left()):
        return False
    sources = tuple(result.get('analysis_request_sha256') or ())
    if not same_analysis_request(getattr(core, '_user_text', None), sources):
        return False
    question = sha256_canonical(sorted(sources))
    numbers = sha256_canonical(sorted(str(item['text']) for item in unverified))
    if any(item.get('recovery_scope') == 'numeric_hold' and item.get('question_sha256') == question
           and item.get('numeric_sha256') == numbers for item in _recovery_receipts(core)):
        return False
    shown, more = head(unverified, 12)
    lines = '; '.join(str(item['text']) + (f" (closest computed: {', '.join(map(str, item['closest']))})"
                                            if item.get('closest') else '') for item in shown)
    content = ('Every delivery requirement is verified, but the final reply is held as unverified because these '
               f'numbers match no computed result: {lines}' + (f' and {more} more' if more else '') + '. '
               'Write the final answer again with each number exactly as a result gives it. A derived number, such '
               'as a difference, ratio or percent change, must come from calculate first; otherwise leave it out. '
               'Do not run new analyses for this.')
    return _send_back(core, entry, content, 'numeric_hold', {
        'recovery_scope': 'numeric_hold', 'question_sha256': question, 'numeric_sha256': numbers})


def prepare_plan_save_recovery(core, payload, entry):
    """A request for a saved plan answered without saving one is sent back once, whatever the reply says.

    Live acceptance C1 on 988735266 (2026-12-26): the model wrote the plan out in its reply, said it was saved and
    never called update_plan.
    """
    never_sent = any(item['tool_id'] == 'update_plan' and item['tool_call_id'] is None
                     for item in payload.get('undone_operations') or ())
    if (payload.get('stop_reason') != 'stop' or payload.get('tool_calls') or not never_sent
            or 'update_plan' not in core.tool_catalog.names
            or getattr(core, '_proposals_closed', False) or not core._has_step_left()):
        return False
    for receipt in _recovery_receipts(core):
        if receipt.get('command_id') == core._active_command_id and receipt.get('recovery_scope') == 'plan_save':
            return receipt.get('candidate_entry_id') == entry.entry_id
    content = ('The person asked for a saved plan and this reply saved none: a plan written out in the reply is not '
               'saved. Save it now with update_plan, using the facts already read, and run nothing they did not ask '
               'to run. If it cannot be saved, or a choice is theirs to make, say that no plan was saved and why.')
    return _send_back(core, entry, content, 'plan_save', {'recovery_scope': 'plan_save'})


def _send_back(core, entry, content, stage, facts):
    """Give the reply back to the model once. The model reads this as the latest message, so it names the reply's language.

    Live acceptance D1 on 21d3d62cd (2026-12-26): a Chinese conversation got its final reply in English.
    """
    language = ', which is Chinese' if detect_language(getattr(core, '_user_text', None)) == 'zh' else ''
    core.repository.append_once(core.session_id, 'custom_message', {
        'message_type': 'completion_recovery', 'audience': 'model', 'model_role': 'user',
        'name': 'workbench_completion_recovery',
        'content': f"{content}\nWrite the reply in the language of the person's own message{language}.",
        'command_id': core._active_command_id, 'candidate_entry_id': entry.entry_id, **facts,
    }, key=core._active_command_id, stage=f'{stage}:{entry.entry_id}')
    return True


def _recovery_receipts(core):
    """Use one branch snapshot for candidate replay and cross-command recovery limits."""
    for entry in core.repository.get_branch(core.session_id, payload_entry_types=frozenset({'custom_message'})):
        if entry.entry_type == 'custom_message' and entry.payload.get('message_type') == 'completion_recovery':
            yield entry.payload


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
    core._finish_request(turn_ended=True)
    if core.turn_journal:
        core.turn_journal.save(core, 'ready')
    return await core._run_turn(None, append_user=False, tool_context=tool_context)


def _object(value):
    if isinstance(value, str):
        try:
            value = load_request_json(value)
        except (ValueError, TypeError, RecursionError):
            return {}
    return value if isinstance(value, Mapping) else {}


def _failure_scope(arguments, call, previous):
    target = _object(arguments.get('target') or arguments.get('source') or arguments)
    steps = _object(arguments.get('changes')).get('steps')
    source = {k: target.get(k) for k in ('run_id', 'artifact_id', 'node_ref')}
    operations = sorted({s['operation_id'] for s in steps if isinstance(s, Mapping)
                         and isinstance(s.get('operation_id'), str)}) if isinstance(steps, list) else []
    scope = {'tool_id': call.get('tool_id'), 'operation_id': arguments.get('operation_id'),
             'source': source, 'operations': operations}
    if previous and 'scope_version' not in previous.payload:
        if isinstance(arguments.get('changes'), str):
            scope['operations'] = []
        if isinstance(arguments.get('target') or arguments.get('source'), str):
            scope['source'] = dict.fromkeys(source)
        return {'scope_sha256': sha256_canonical(scope)}, set()
    if scope['tool_id'] == 'run_operation':
        if 'node_ref' not in target:
            source['node_ref'] = target.get('node_id')
        if set(arguments) == {'source','intent'}:
            from ..contracts.common.errors import OperationValidationError
            from ..research_actions import intent_operations
            try:
                operations = sorted(set(intent_operations(_object(arguments['intent']))))
                if operations:
                    scope.update(operation_id='operation.multi_step', operations=operations)
            except (AttributeError, KeyError, TypeError, OperationValidationError):
                pass

    legacy = {sha256_canonical({**scope, 'source': old, 'operation_id': op, 'operations': names})
              for old in (source, {**source, 'node_ref': None})
              for op, names in ((scope['operation_id'], operations), (scope['operation_id'], []), (None, []))}
    return {'scope_sha256': sha256_canonical(scope), 'scope_version': 2}, legacy


def failure_reason(payload):
    """The words a receipt gives for a request that did not succeed."""
    output = payload.get('output')
    output = output if isinstance(output, Mapping) else {}
    operation = output.get('operation')
    operation = operation if isinstance(operation, Mapping) else {}
    details = payload.get('error_details') or []
    first = details[0] if details and isinstance(details[0], Mapping) else {}
    reason = (first.get('message') or operation.get('error') or output.get('error') or output.get('reason')
              or payload.get('error') or output.get('status') or output.get('guidance') or '')
    return str(isinstance(reason, Mapping) and reason.get('message') or reason)[:REASON_LIMIT]


def _attempt_identity(repository, session_id, call, plan, previous=None):
    """What a failed attempt was an attempt at. A replayed record keeps the shape it was written with."""
    arguments = _object(call.get('arguments'))
    step = None
    if call.get('tool_id') == 'run_operation':
        if set(arguments) == {'request_ref'}:
            from .operation_request_refs import RequestRefError, read
            try:
                # Scope an error by the immutable original request, not by its short
                # spelling. This read grants no execution authority and changes no call SHA.
                arguments = read(repository, session_id=session_id, request_ref=arguments['request_ref'])['arguments']
            except RequestRefError:
                pass  # Unverified refs retain the ordinary unknown-operation failure scope.
        elif 'plan_step_id' in arguments or 'proposal_ref' in arguments:
            step = named_step(plan, arguments)
            if previous is None or 'operations' in previous.payload:
                arguments = prepared_arguments(repository, session_id, arguments, step)
    identity, legacy = _failure_scope(arguments, call, previous)
    changes = _object(arguments.get('changes'))
    steps = changes.get('steps')
    operations = {item['operation_id'] for item in steps if isinstance(item, Mapping)
                  and isinstance(item.get('operation_id'), str)} if isinstance(steps, list) else set()
    named = {'operations': sorted(operations or {str(arguments.get('operation_id') or call.get('tool_id'))}),
             **({'plan_step': [plan.plan_id, step.step_id]} if step is not None else {}),
             **({'model_families': families} if (families := model_families(changes)) else {})}
    if previous is not None:
        named = {key: value for key, value in previous.payload.items() if key in ('operations', 'plan_step', 'model_families')}
    return {**identity, **named}, legacy


def _command_failures(repository, session_id, command_id):
    return [entry.payload for entry in repository.get_branch(
                session_id, payload_entry_types=frozenset({'analysis_step_failure'}))
            if entry.entry_type == 'analysis_step_failure' and entry.payload['command_id'] == command_id]


def _counted(records, identity, legacy):
    return attempts([item for item in records if item['scope_sha256'] == identity['scope_sha256']
                     or 'scope_version' not in item and item['scope_sha256'] in legacy], identity)


def closed_step_reason(repository, session_id, command_id, call):
    """The recorded failure that keeps this request from running, otherwise None.

    A request that repeats a closed step does not run. Once a step is closed, an operation outside the remaining
    approved steps does not run either: another method is not a substitute the person approved.
    """
    records = _command_failures(repository, session_id, command_id)
    if len(records) < ATTEMPT_LIMIT:
        return None
    plan = approved_plan(repository, session_id)
    identity, legacy = _attempt_identity(repository, session_id, call, plan)
    counted = _counted(records, identity, legacy)
    if len(counted) >= ATTEMPT_LIMIT:
        return counted[-1]['reason']
    closed = closed_attempts(records)
    if closed and call.get('tool_id') == 'run_operation' and not continues_plan(plan, records, identity):
        return closed[-1]['reason']
    return None


def record_failure(repository, session_id, command_id, provider_step, call, payload, *, ran_nothing=False):
    """Count one failed attempt of a logical step and say whether its two attempts are spent.

    Only attempts that ran something spend the budget: an executed operation that failed, a project denial, or a
    target decision. A refusal that ran nothing (malformed arguments, a refused read, an operation refused while its
    request was validated) produces no result to tune against, so it is answered with its reason and costs nothing,
    as Codex and Claude Code answer a failed tool call.
    """
    output = payload.get('output')
    output = output if isinstance(output, Mapping) else {}
    if ran_nothing and output.get('denied') is not True and output.get('status') != 'needs_target_decision':
        return None
    operation = output.get('operation')
    operation = operation if isinstance(operation, Mapping) else {}
    failed = (payload.get('ok') is False or operation.get('status') == 'failed'
              or output.get('status') in {'failed', 'needs_target_decision'}
              or output.get('executed') is False and (output.get('error') or output.get('denied')))
    if not failed or payload.get('error') in {'agent_aborted', 'agent_timeout', 'tool_runtime_error', 'analysis_recovery_limit',
                                              'invalid_tool_arguments'}:
        return None
    reason = failure_reason(payload)
    invocation = sha256_canonical([command_id, provider_step, call.get('tool_call_id')])
    previous = repository.branch_stage(session_id, invocation, 'analysis_step_failure')
    plan = approved_plan(repository, session_id)
    identity, legacy = _attempt_identity(repository, session_id, call, plan, previous)
    scope_hash = identity['scope_sha256']
    repository.append_once(session_id, 'analysis_step_failure', {
        'command_id': command_id, **identity, 'tool_id': call.get('tool_id'),
        'reason': reason, 'invocation_sha256': invocation,
    }, key=invocation, stage='analysis_step_failure')
    records = _command_failures(repository, session_id, command_id)
    count = len(_counted(records, identity, legacy))
    exhausted = count >= ATTEMPT_LIMIT
    independent = runnable_without(plan, records) if exhausted else []
    return {'attempts': count, 'limit': ATTEMPT_LIMIT, 'exhausted': exhausted,
        'reason': reason, 'scope_sha256': scope_hash,
        **({'independent_steps': independent} if independent else {}),
        'guidance': ('This step is closed for this request: do not retry it, change its method or relax its criteria. Continue '
                     'only with the independent approved steps in independent_steps under the existing permissions, then '
                     'state this step as unfinished with its actual failure.'
                     if independent else
                     'Stop automatic retries of this step. Report partial completion, the actual failure, and correction options; wait for the user.'
                     if exhausted else
                     'A project denial cannot be retried. Continue only with a separately permitted operation or report the blocked work.'
                     if output.get('denied') is True else
                     'Inspect the actual failure before one remaining corrective attempt. Preserve source and approval requirements; do not tune to obtain significance.')}

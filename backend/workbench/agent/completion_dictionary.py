"""A direct data-dictionary reply to a source-bound finite probability contrast."""
import re
from decimal import Decimal

from .completion_probability import _YUAN, contrast_clarification, yuan_scale
from .session import EntryRef


def possible_reply(text):
    return (isinstance(text, str) and 0 < len(text) <= 600
            and re.search(r'表示|单位|[=:：]|means|unit', text, re.I) is not None)


def one_sentence_request(text):
    return re.fullmatch(
        r'(?:请?(?:把|将)?(?:刚才(?:的|同一(?:个)?)?|上面的?|上述|这个|该|同一(?:个)?)结果'
        r'(?:整理|概括|总结|改写|做|写|改|压缩)成一句(?:话|报告)|'
        r'(?:please )?(?:summari[sz]e|rephrase|restate) (?:that|the same|this|the previous) result in (?:one|a single) sentence)'
        r'[。.!！]?', text.strip(), re.I) is not None


def prior_check(repository, session_id, ref, *, resume_command=None, allow_verified=False, allow_early=False):
    # The first dialogue message is the reply's addressee. A fork, another user
    # message, or an unrelated assistant answer breaks the exchange.
    for _ in range(40):
        if not ref or ref.session_id != session_id:
            break
        entry = repository.get_entry(ref)
        if entry.entry_type == 'message':
            if resume_command and entry.payload.get('role') == 'user' and entry.payload.get('command_id') == resume_command:
                ref = entry.parent_ref
                continue
            if entry.payload.get('role') == 'assistant' and entry.payload.get('stop_reason') == 'stop':
                check = entry.payload.get('completion_check') or {}
                if allow_early and entry.payload.get('early_probability_question'):
                    return {'early_probability_question': entry.payload['early_probability_question']}
                if (check.get('missing') == ['question:requested_probability_change'] or
                        allow_verified and check.get('status') == 'requirements_met' and check.get('user_probability_definition')):
                    return check
            break
        ref = entry.parent_ref
    return {}


def dictionary_fields(text, details):
    """Consume every clause; examples, conditions, changed questions and negation fail closed."""
    if not details or not possible_reply(text):
        return {}
    v, y, name, outcome = (re.escape(details[k]) for k in
                             ('variable', 'outcome', 'requested_variable', 'requested_outcome'))
    text = re.sub(r'^(?:确认|是的|yes|confirmed)\s*[,，;；]\s*', '', text.strip(), flags=re.I)
    text = re.sub(r'^(?:数据字典|data dictionary)\s*[:：]\s*', '', text.strip(), flags=re.I).rstrip('。.')
    equals = r'\s*(?:表示|是|为|means|denotes|=|:|：)\s*'
    money = r'(?:([1-9]\d{0,8})\s*)?(万元|千元|元|yuan)'
    assignments = {}
    def put(key, value):
        if key in assignments and assignments[key] != value:
            return False
        assignments[key] = value
        return True
    for clause in re.split(r'\s*[,，;；。\n]\s*', text):
        clause = clause.strip()
        label = re.fullmatch(rf'{v}{equals}{name}(?:\s*[(（]{money}[)）])?', clause)
        if label:
            if not put('variable', details['requested_variable']):
                return {}
            if label[2] and not put('unit', int(label[1] or 1) * _YUAN.get(label[2], 1)):
                return {}
            continue
        if re.fullmatch(rf'{y}\s*(?:=|取值为|取值|取)\s*1{equals}{outcome}', clause):
            if not put('outcome', details['requested_outcome']):
                return {}
            continue
        # A split English dictionary clause may qualify the unit with its column.
        english = re.fullmatch(rf'(?:one|1) (?:recorded )?unit of {v} (?:is|equals) {money}', clause)
        if english:
            if not put('unit', int(english[1] or 1) * _YUAN.get(english[2], 1)):
                return {}
            continue
        units = re.fullmatch(rf'(?:(?:{v})(?:\s*的)?\s*)?(?:以{money}为单位|(?:每(?:个|一)?(?:原始)?单位|(?:一个)?(?:原始)?单位)\s*(?:表示|等于|是|为|=|:|：)\s*{money})', clause)
        if not units:
            return {}
        number, denomination = (units[1], units[2]) if units[2] else (units[3], units[4])
        factor = int(number or 1) * _YUAN.get(denomination, 1)
        if factor <= 0 or not put('unit', factor):
            return {}
    return assignments


def apply_dictionary(check, plan, products, evidence, latest):
    if not latest:
        return
    source, entry, repository = latest
    if one_sentence_request(entry.payload['content']):
        # The previous assistant receipt selects the original person on this branch.
        # Reapply their actual disclosure against today's registered plan and result.
        from .delivery import verified_user_request
        prior = prior_check(repository, entry.session_id, entry.parent_ref, allow_verified=True)
        definition = prior.get('user_probability_definition') or {}
        if (prior.get('status') != 'requirements_met' or
                any(prior.get(k) != check[k] for k in ('verified_manifest_sha256', 'review_plan_basis_sha256')) or
                prior.get('criteria_verification', {}).get('plan_id') != plan.plan_id or
                definition.get('dataset_ref') != plan.completion['source'] or
                [definition.get('result_ref')] != evidence['results']):
            return
        original = verified_user_request(repository, entry.session_id, definition['source'])
        if not original:
            return
        source, entry, repository = original
    if not possible_reply(entry.payload['content']):
        return
    prior = prior_check(repository, entry.session_id, entry.parent_ref, allow_early=True)
    details = check['probability_change_clarification']
    if early := prior.get('early_probability_question'):
        # The question predates the fit. Verify the same dataset, the person's
        # original target, and the independently verified result's actual columns.
        registered = early['source']
        if (any(registered.get(k) != plan.completion['source'].get(k) for k in ('run_id', 'artifact_id', 'sha256'))
                or [early['request']] != plan.task_requirements.get('probability_changes')
                or any(details[k] not in early['columns'] for k in ('variable', 'outcome'))
                or any(s.get('kind') != 'user_message' for s in plan.task_requirements.get('sources', []))):
            return
    elif (not prior or any(prior.get(key) != check[key] for key in
                           ('verified_manifest_sha256', 'review_plan_basis_sha256'))
            or prior.get('criteria_verification', {}).get('plan_id') != plan.plan_id):
        return
    facts = dictionary_fields(entry.payload['content'], details)
    if not facts:
        return
    [ref] = evidence['results']
    result = products.load(ref).payload['result']  # already verified by missing_change
    previous = prior.get('user_probability_definition') or {}
    if previous and (previous['dataset_ref'] != plan.completion['source'] or previous['result_ref'] != ref):
        return
    if 'unit' in facts and 'unit' not in details['fields']:
        # A reply may restate known column meanings but cannot override registered units.
        from .completion_probability import _label
        _, unit = _label(result.get('variable_label'))
        if yuan_scale(unit) != facts['unit']:
            check['probability_dictionary_conflict'] = {'column': result['variable'], 'registered_unit': unit}
            check['next_step'] = 'The supplied unit conflicts with the registered column definition. Resolve its source first.'
            return
    values = {**previous.get('fields', {}), **{k: {'value': v, 'source': source} for k, v in facts.items()}}
    remaining = [k for k in details['fields'] if k not in values]
    [request] = plan.task_requirements['probability_changes']
    statement = {'fields': values, 'source': source, 'dataset_ref': plan.completion['source'],
                 'result_ref': ref, 'columns': {k: details[k] for k in ('variable', 'outcome', 'requested_variable', 'requested_outcome')},
                 'estimate': result['estimate'], 'std_error': result['std_error'], 'nobs': result['nobs'],
                 'delta': result['delta'], 'amount': request['amount'], 'unit': request['unit'], 'direction': request['direction']}
    check['user_probability_definition'] = statement
    if remaining:
        check['probability_change_clarification'] = {**details, 'fields': remaining}
        check['next_step'] = contrast_clarification(check['probability_change_clarification'], 'en')
        return
    del check['probability_change_clarification']
    if 'unit' in details['fields']:
        direction = -1 if request['direction'].lower() in ('decrease', '减少', '降低') else 1
        requested_yuan = Decimal(request['amount']) * (yuan_scale(request['unit']) or 0) * direction
        if Decimal(str(result['delta'])) * values['unit']['value'] != requested_yuan:
            check['next_step'] = 'The user-defined scale requires a different increment. Keep this contrast partial.'
            return
    check.update(status='requirements_met', playbook_status='requirements_met', missing=[],
                 next_step='Report the verified contrast with the column definitions attributed to this user.')


def local_answer(check, language, *, one_sentence=False):
    zh = language == 'zh'
    definition = check.get('user_probability_definition')
    conflict = check.get('probability_dictionary_conflict')
    if conflict:
        return (f"你说明的单位与 {conflict['column']} 登记的“{conflict['registered_unit']}”不一致。请核实数据字典。"
                if zh else f"The supplied unit conflicts with the registered {conflict['column']} unit "
                f"({conflict['registered_unit']}). Please verify the data dictionary.")
    if not definition:
        return ('当前来源与上次待确认的结果无法核对，请重新检查来源和结果。' if zh else
                'The current source and result could not be verified against the earlier clarification.')
    if remaining := check.get('probability_change_clarification'):
        return ('已记录你在本会话中的说明。' if zh else 'Your definitions were recorded for this conversation. ') + contrast_clarification(remaining, language)
    if check['status'] != 'requirements_met':
        return ('按你说明的单位，已计算的原始列增量与原问题不符。'
                '需要按正确增量重新提出计算，并沿用原审批流程。' if zh else
                'The scale you supplied requires a different increment. A new contrast needs its own proposal and approval.')
    d = definition
    if one_sentence:
        variable, outcome = d['columns']['requested_variable'], d['columns']['requested_outcome']
        if zh:
            return (f"按你在本会话中补充的数据定义，{variable}{d['direction']} {d['amount']} {d['unit']}时，"
                    f"“{outcome}”的平均预测概率变化为 {100*d['estimate']:+.3f} 个百分点"
                    f"（Logit，标准误 {100*d['std_error']:.3f} 个百分点，样本数 {d['nobs']}）。")
        return (f"Using the definitions you supplied, a {d['direction']} of {d['amount']} {d['unit']} in "
                f"{variable} changes the mean predicted probability of {outcome} by {100*d['estimate']:+.3f} "
                f"percentage points (Logit, SE {100*d['std_error']:.3f} percentage points, N = {d['nobs']}).")
    if not zh:
        return (f"| Predictor change | Mean probability change (percentage points) | Standard error (percentage points) | N |\n"
                f"|---|---:|---:|---:|\n| {d['direction']} {d['amount']} {d['unit']} | "
                f"{100*d['estimate']:+.3f} | {100*d['std_error']:.3f} | {d['nobs']} |\n\n"
                f"Using the data definitions you supplied, this is the mean difference in predicted probabilities "
                f"of {d['columns']['requested_outcome']} over the observed Logit sample after changing "
                f"{d['columns']['variable']} by {d['delta']:g} recorded units.")
    return (f"| 变化量 | 平均预测概率变化（百分点） | 标准误（百分点） | 样本数 |\n"
            f"|---|---:|---:|---:|\n| {d['direction']} {d['amount']} {d['unit']} | "
            f"{100*d['estimate']:+.3f} | {100*d['std_error']:.3f} | {d['nobs']} |\n\n"
            f"按你在本会话中补充的数据定义，上表给出{d['columns']['requested_variable']}变化时“{d['columns']['requested_outcome']}”的平均预测概率差。"
            f"在同一观测样本的 Logit 模型中，将 {d['columns']['variable']} 改变 {d['delta']:g} 个原始单位，"
            f"对每条观测的预测概率差取平均。")


def is_dictionary_turn(core, text):
    restatement = one_sentence_request(text) or re.fullmatch(r'(?:继续|接着|continue|resume)[。.!！]?', text.strip(), re.I)
    if not core.completion_check or not core.completion_reports_enabled or not (restatement or possible_reply(text)):
        return False
    leaf = core.repository.get_metadata(core.session_id).get('leaf_entry_id')
    if not leaf:
        return False
    prior = prior_check(core.repository, core.session_id, EntryRef(core.session_id, leaf), allow_verified=bool(restatement),
                        resume_command=core._active_command_id if getattr(core, '_resume_input', None) else None)
    pending = prior.get('probability_change_clarification') or (prior.get('user_probability_definition') or {}).get('columns')
    if restatement:
        if not prior:
            return False
        current = core.completion_check()
        return (current.get('status') == 'requirements_met' and bool(current.get('user_probability_definition'))
                and all(prior.get(k) == current.get(k) for k in ('verified_manifest_sha256', 'review_plan_basis_sha256')))
    if not pending or not dictionary_fields(text, pending):
        return False
    current = core.completion_check()
    return all(prior.get(key) == current.get(key) for key in ('verified_manifest_sha256', 'review_plan_basis_sha256'))


async def answer_dictionary_turn(core, text, tool_context, *, early=None):
    """Record this local person/assistant exchange through the ordinary durable command journal."""
    command = core._active_command_id
    core.events.emit(core.session_id, 'agent_start', {'phase': 'turn', 'command_id': command}, command_id=command)
    core.events.emit(core.session_id, 'turn_start', {'append_user': True}, command_id=command)
    core._active_turn_started = True
    if core.turn_journal:
        core.turn_journal.append_user(core, text)
    else:
        core.repository.append(core.session_id, 'message', {'role': 'user', 'content': text, 'command_id': command})
    check = core.completion_check()
    from .turn_messages import detect_language
    content = early['response'] if early else local_answer(check, detect_language(text), one_sentence=one_sentence_request(text))
    payload = {'role': 'assistant', 'content': content, 'stop_reason': 'stop', 'command_id': command,
               'completion_check': check}
    if early:
        payload['early_probability_question'] = {key: early[key] for key in ('request', 'source', 'columns')}
    core.events.emit(core.session_id, 'message_start', {'role': 'assistant', 'request_id': command}, command_id=command)
    core._prepare_completion_candidate(payload, model_text='')
    fingerprint = check.get('verified_manifest_sha256')
    if core.turn_journal:
        entry = core.turn_journal.assistant(core, payload, request_id=command, context_fingerprint=fingerprint)
    else:
        entry = core.repository.append(core.session_id, 'message', payload)
    return await core._finish_assistant(payload, entry, request_id=command, context_fingerprint=fingerprint,
                                        tool_context=tool_context, completion_checked=True)

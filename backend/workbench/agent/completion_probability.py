"""Explicit probability-scale questions and their registered post-estimation evidence."""
import math
import re
from decimal import Decimal


# Bind a stated quantity, not a model family inferred from the topic. Limit each
# clause so a quotation, discussion of a method, or unrelated sentence cannot
# turn into an execution requirement.
_INCREMENT = r'[0-9]+(?:\.[0-9]+)?'
_FINITE_ZH = re.compile(rf'每(?P<direction>增加|减少|提高|降低)\s*(?P<amount>{_INCREMENT})\s*(?P<unit>[^，,。！？；\s]{{1,16}})[，,\s]+[^。！？；\n]{{0,70}}?概率(?:会)?(?:变化|改变|增加|降低|提高|下降)(?:了)?多少')
# A standalone conditional must name both the intervention and the probability
# question. The direction belongs to the intervention, never the outcome verb.
_INTERVENTION_ZH = r'提高|降低|增加|减少|减去'
_CONDITIONAL_ZH = re.compile(
    rf'(?:如果|若)(?:将|把)?(?:每户|每人|所有人的)?\s*(?P<variable>\w{{1,100}}?)\s*(?:都)?'
    rf'(?P<direction>{_INTERVENTION_ZH})\s*(?P<amount>{_INCREMENT})\s*'
    r'(?P<unit>[^\W\d_]{1,16})\s*[，,]\s*(?:平均而言\s*[，,]\s*)?(?:平均(?:预测的?)?)?'
    r'(?P<outcome>\w{1,100}?)(?:的)?概率(?:会)?(?:变化|改变|增加|降低|提高|下降)多少(?:个百分点)?[？?。]?')
_FINITE_EN = re.compile(
    rf'\bhow much (?:does|would|will) (?:the )?probability\b[^.!?;\n]{{0,100}}?'
    rf'\bchange (?:for|with|after) (?:a |an )?(?P<amount>{_INCREMENT})[- ](?P<unit>\w{{1,24}}) (?P<direction>increase|decrease)\b', re.I)
_AVERAGE = re.compile(r'^(?:please\s+)?(?:report|estimate|compute|calculate)\s+(?:the\s+)?average marginal effect '
                      r'of `?([a-zA-Z_][a-zA-Z_0-9]{0,199})`? on the probability scale[.!]?$', re.I)


def requested_change(text, *, unquoted):
    question = text.strip()
    if match := _AVERAGE.fullmatch(question):
        return {'kind': 'average_derivative', 'variable': match[1]}
    conditional = _CONDITIONAL_ZH.fullmatch(unquoted.strip())
    if not conditional and not re.search(r'(?:不要|不用|无需|别|不必|不应)(?:再)?(?:计算|估计|回答)|只(?:需)?翻译', unquoted):
        # A direct question may be embedded in a longer report request. Require
        # a question boundary and explicit imperative, not a hypothetical example.
        clauses = re.findall(r'(?:回答|计算|估计|说明|分析)[：:]\s*((?:如果|若)[^。！？?；;\n]{1,350}[？?])', unquoted)
        if len(clauses) == 1 and len(re.findall(r'如果|若', unquoted)) == 1:
            conditional = _CONDITIONAL_ZH.fullmatch(clauses[0])
    if conditional and len(conditional['amount']) <= 24:
        fields = conditional.groupdict()
        fields['variable'] = re.sub(r'^每[份个笔条位家名项宗次][^的，。]{1,16}的', '', fields['variable'])
        subject = fields['variable']
        if (re.search(r'(?:不|勿|别|未|没|没有|无需|不用)(?:将|把|$)', subject)
                or re.search(rf'(?:{_INTERVENTION_ZH})\d', subject)):
            return None
        # Compound and referential phrases cannot establish a column name.
        for role in ('variable', 'outcome'):
            if re.search(r'[和与或及]', fields[role]) or fields[role] in {'它', '该变量', '这个变量', '该指标'}:
                fields[role] = None
        if fields['direction'] == '减去':
            fields['direction'] = '减少'
        return {'kind': 'finite_change', **fields}
    match = _FINITE_ZH.search(unquoted) or _FINITE_EN.search(unquoted)
    if match and len(match['amount']) <= 24:
        # Missing or ambiguous names leave the requirement open. Never infer
        # a variable from a sole model coefficient or a column-name suffix.
        before, after = unquoted[:match.start()], unquoted[match.end():]
        if match.re is _FINITE_EN:
            outcome = re.search(r'probability of (.+?) change ', match[0], re.I)
            variable = re.fullmatch(r' in ([A-Za-z_][A-Za-z_0-9 ]{0,99})[?.!]?', after.strip('\r\n'), re.I)
        else:
            subject = re.split(r'说明|估计|计算|请问|[。！？；，,]', before)[-1].strip()
            variable = re.fullmatch(r'([\w]{1,100})', subject)
            outcome = re.search(r'[，,]\s*([\w ]{1,100}?)的概率', match[0])
        if _FINITE_ZH.search(after) or _FINITE_EN.search(after):
            # More than one contrast in this clause has no unique binding.
            variable = None
        return {'kind': 'finite_change', **match.groupdict(),
                'variable': variable[1].strip() if variable else None,
                'outcome': outcome[1].strip() if outcome else None}
    return None


def valid_changes(changes):
    if not isinstance(changes, list):
        return False
    for item in changes:
        if not isinstance(item, dict):
            return False
        if item.get('kind') == 'average_derivative':
            fields = {'variable'}
        elif item.get('kind') == 'finite_change':
            fields = {'amount', 'unit', 'direction'}
            if (not isinstance(item.get('amount'), str) or len(item['amount']) > 24
                    or not re.fullmatch(_INCREMENT, item['amount'])
                    or not isinstance(item.get('direction'), str)
                    or item['direction'].lower() not in ('increase', 'decrease', '增加', '减少', '提高', '降低')):
                return False
            # Legacy user-bound records retained the increment alone. They
            # cannot certify a named variable/outcome without a new binding.
            if 'variable' in item or 'outcome' in item:
                if not all(name in item and (item[name] is None or isinstance(item[name], str)
                           and 0 < len(item[name]) <= 200) for name in ('variable', 'outcome')):
                    return False
                item = {key: value for key, value in item.items() if key not in {'variable', 'outcome'}}
        else:
            return False
        if item.keys() != fields | {'kind'} or any(
                not isinstance(item[key], str) or not 0 < len(item[key]) <= 200 for key in fields):
            return False
    return True


def draft_method_guidance(plan, known_operations):
    derivative, contrast = 'postestimation.margins', 'postestimation.discrete_change'
    requirements = plan.task_requirements or {}
    if (requirements.get('status') != 'verified' or contrast not in known_operations or
            any(contrast in step.operation_ids for step in plan.steps)):
        return None
    steps = [step.step_id for step in plan.steps if derivative in step.operation_ids]
    changes = [item for item in requirements.get('probability_changes', []) if item['kind'] == 'finite_change']
    if not steps or not changes:
        return None
    return {'step_ids': steps, 'requested_changes': changes, 'operation_id': contrast,
            'message': 'The person requested a finite change in predicted probability. Average marginal effects '
                       'give a local derivative and may be retained as supplementary evidence. For a supported '
                       'unweighted binary Logit fit, use postestimation.discrete_change inside operation.multi_step '
                       'on the fitted dataset, averaging paired predictions over the observed estimation sample. '
                       'Verify the predictor, outcome and recorded unit from the source before setting the signed '
                       'delta; ask the person if the conversion is undocumented. Keep the chosen model and approvals.'}


def missing_change(requirements, contract, evidence, products):
    changes = (requirements or {}).get('probability_changes')
    if not changes or not valid_changes(changes) or not contract:
        return None
    finite_changes = [item for item in changes if item['kind'] == 'finite_change']
    variables = {item['variable'] for item in changes if item['kind'] == 'average_derivative'}
    clarification = None
    source = contract['source']
    for ref in evidence.get('results', []):
        artifact = products.load(ref)
        if artifact is None or artifact.artifact_type != 'post_estimation':
            continue
        wrapper = artifact.payload or {}
        result = wrapper.get('result') or {}
        origin = wrapper.get('source') or {}
        if not isinstance(result, dict) or not isinstance(origin, dict):
            continue
        if (wrapper.get('schema_version') != 'workbench.workflow.post-estimation/v1'
                or result.get('schema_version') != 'workbench.postestimation.result/v1'
                or result.get('model_type') not in {'logit', 'probit'}
                or not isinstance(result.get('model_run_id'), str) or not isinstance(result.get('model_id'), str)
                or result.get('model_run_id') != origin.get('model_run_id')
                or result.get('model_id') != origin.get('model_artifact_id')
                or not any(a.sha256 == source['sha256'] for a in products.ancestors(ref))):
            continue
        model_ref = {'run_id': result['model_run_id'], 'artifact_id': result['model_id']}
        model = products.model(model_ref, products.load(model_ref))
        if not model or model.get('model_type') != result['model_type']:
            continue
        if not any(a.sha256 == source['sha256'] for a in products.ancestors(model_ref)):
            continue
        if result.get('operation') == 'discrete_change':
            primary = evidence.get('models') or []
            if primary and any(primary[0].get(key) != value for key, value in model_ref.items()):
                continue
            if finite_changes and _completed_contrast(products, ref, artifact, origin, result, source, model):
                unmatched = []
                for item in finite_changes:
                    unknown = _unverified_contrast_fields(item, _event_definition(products, source, result, item))
                    if unknown == []:
                        continue
                    unmatched.append(item)
                    if (unknown and len(changes) == 1 and len(evidence.get('results', [])) == 1
                            and type(result.get('nobs')) is int and result['nobs'] > 0):
                        clarification = {'fields': unknown, 'variable': result['variable'], 'outcome': result['outcome'],
                                         'requested_variable': item['variable'], 'requested_outcome': item['outcome']}
                finite_changes = unmatched
            continue
        if (result.get('operation') != 'margins' or result.get('at') != 'average'
                or result.get('scale') != 'response' or not isinstance(result.get('effects'), list)):
            continue
        variables.difference_update(row.get('variable') for row in result.get('effects', [])
                                    if isinstance(row, dict) and isinstance(row.get('variable'), str)
                                    and type(row.get('estimate')) in (int, float)
                                    and math.isfinite(row['estimate']))
    if finite_changes:
        item = finite_changes[0]
        return ('Bind a source-matched postestimation.discrete_change result for the requested finite probability '
                f"change ({item['direction']} {item['amount']} {item['unit']}). Verify the outcome, predictor "
                'and increment in the recorded column units. An average derivative is a local approximation. '
                'If the conversion is undocumented, report the unknown unit and the conditional estimate.'), clarification
    if variables:
        return ('Bind a source-matched average marginal effect on the probability scale for '
                + ', '.join(sorted(variables)) + '. Inspect postestimation.margins for the existing binary fit.'), None
    return None

def _completed_contrast(products, ref, artifact, origin, result, source, model, active_dependency=None):
    from .workflow import WorkflowStateStore

    estimate, error = result.get('estimate'), result.get('std_error')
    if (result.get('model_type') != 'logit' or result.get('scale') != 'response_probability'
            or result.get('at') != 'observed_average' or result.get('nobs') != model.get('nobs')
            or type(estimate) not in (int, float) or not -1 <= estimate <= 1
            or type(error) not in (int, float) or not math.isfinite(error) or error < 0
            or type(result.get('delta')) not in (int, float) or not math.isfinite(result['delta'])
            or result['delta'] != result.get('increment') or origin.get('run_id') != ref['run_id']
            or origin.get('sha256') != source['sha256']):
        return False
    try:
        state = WorkflowStateStore(products.runs.parent, origin['workflow_id'], create=False).current()
        step = state.steps[origin['workflow_step_id']] if state else None
        if active_dependency:
            admitted = state and state.status == "running" and active_dependency == (
                origin["workflow_id"], state.plan_fingerprint, origin["workflow_step_id"], artifact.sha256)
        else:
            admitted = state and state.status == "completed"
        return bool(step and admitted and step.status == 'completed'
                    and step.fingerprint == origin['workflow_step_fingerprint']
                    and step.result_fingerprint == artifact.sha256 and ref['artifact_id'] in step.artifact_ids)
    except (OSError, ValueError, KeyError, TypeError):
        return False


def _label(label):
    if not isinstance(label, str):
        return None, None
    match = re.fullmatch(r'([^()（）]{1,120}?)\s*[(（]([^()（）]{1,24})[)）]', label.strip())
    return (match[1].strip(), match[2].strip()) if match else (label.strip(), None)


_YUAN = {'元': 1, '千元': 1000, '万元': 10000}


def yuan_scale(unit):
    if not isinstance(unit, str):
        return None
    denominated = re.fullmatch(r'(?:人民币)?(元|千元|万元)(?:人民币)?', unit.strip())
    return _YUAN[denominated[1]] if denominated else None


def _event_definition(products, source, result, item):
    """An explicit positive value label identifies the event, even if its column label is a question."""
    requested, outcome = item.get('outcome'), result.get('outcome')
    if not requested or requested == outcome or not isinstance(outcome, str) or not outcome:
        return result
    artifact = products.load({'run_id': source['run_id'], 'artifact_id': 'diagnostic_summary'})
    if not artifact or artifact.artifact_type != 'metadata':
        return result
    summary = artifact.payload or {}
    if summary.get('run_id') != source['run_id'] or not isinstance(summary.get('labels'), dict):
        return result
    values = summary['labels'].get('value_labels')
    levels = values.get(outcome) if isinstance(values, dict) else None
    if not isinstance(levels, dict) or not levels:
        return result
    positive = [code for code, label in levels.items() if label == requested]
    if positive == ['1']:
        return {**result, 'outcome_label': requested}
    # A present map cannot be overridden by a coincidental column title.
    return {**result, 'outcome': None}


def _unverified_contrast_fields(item, result):
    """Empty means matched, None means incompatible; named fields need human interpretation."""
    variable_name, column_unit = _label(result.get('variable_label'))
    outcome_name, _ = _label(result.get('outcome_label'))
    unknown = []
    for role, label in (('variable', variable_name), ('outcome', outcome_name)):
        requested, actual = item.get(role), result.get(role)
        if not requested or not isinstance(actual, str) or not actual:
            return None
        if requested in (actual, label):
            continue
        # An explicit field name or conflicting label is a different target.
        # An untranslated description of an unlabelled identifier requires a dictionary.
        if (label or not actual.isascii() or not actual.isidentifier()
                or (requested.isascii() and requested.isidentifier())):
            return None
        unknown.append(role)

    amount = Decimal(item['amount'])
    if item['direction'].lower() in ('decrease', '减少', '降低'):
        amount = -amount
    delta = Decimal(str(result['delta']))
    unit = item['unit']
    if unit.lower() in ('unit', 'units') or unit == '单位' or unit == column_unit:
        return unknown if amount == delta else None
    if yuan_scale(unit) is None:
        return None
    yuan = amount * yuan_scale(unit)
    if column_unit is None:
        # Only request clarification if a supported denomination could reconcile
        # the signed registered increment. Never select that denomination here.
        if any(yuan == delta * scale for scale in _YUAN.values()):
            return [*unknown, 'unit']
        return None
    return unknown if yuan_scale(column_unit) and yuan == delta * yuan_scale(column_unit) else None


def contrast_clarification(details, language):
    variable, outcome = details['variable'], details['outcome']
    zh = language == 'zh'
    questions = []
    if 'variable' in details['fields']:
        name = details['requested_variable']
        questions.append(f'{variable} 是否表示“{name}”' if zh else f'whether {variable} represents “{name}”')
    if 'unit' in details['fields']:
        questions.append(f'{variable} 的一个原始单位表示多少元' if zh else f'how many yuan one recorded unit of {variable} represents')
    if 'outcome' in details['fields']:
        name = details['requested_outcome']
        questions.append(f'{outcome} 取 1 是否表示“{name}”' if zh else f'whether {outcome} = 1 represents “{name}”')
    if zh:
        return '请确认 ' + '、'.join(questions) + '。'
    return 'Please confirm ' + ' and '.join(questions) + '.'

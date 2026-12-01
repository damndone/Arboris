"""Clarify a particular probability contrast using the active chain's first-turn metadata."""
import json
import re
from decimal import Decimal

from .completion_probability import _CONDITIONAL_ZH, _FINITE_EN, _FINITE_ZH, _label, yuan_scale
from .task_requirements import probability_change
from .turn_messages import detect_language


def _only_contrast(text, request):
    """Only pause when the contrast is the whole analytical request."""
    text = text.strip()
    if _CONDITIONAL_ZH.fullmatch(text):
        return not any(re.search(r'并且|然后|另[外行]|同时|再|先|计算|汇总|检验', request[k])
                       for k in ('variable', 'outcome'))
    if match := _FINITE_EN.match(text):
        return bool(request['variable'] and text[match.end():].strip().rstrip('?.!') == 'in ' + request['variable']
                    and not re.search(r'\b(and|then|also|or)\b', text, re.I))
    match = _FINITE_ZH.search(text)
    if not match or not request['variable'] or not request['outcome']:
        return False
    # Optional formatting and delivery words may surround the one estimand.
    # Extra clauses or statistical requests must continue through the normal turn.
    name = re.escape(request['variable'])
    if re.search(r'和|与|并|再|先|比较|计算|汇总|检验', request['variable']):
        return False
    format_item = r'(?:一?[份个张段句]?(?:表格?|文字|话|图表|摘要))'
    formats = rf'{format_item}(?:(?:和|及|、){format_item})*'
    prefix = rf'(?:请问|请|我要|我想要|给我|请给我|请用|用)?(?:{formats})?(?:说明|估计|计算|报告)?'
    return bool(re.fullmatch(prefix + name, text[:match.start()].strip())
                and re.fullmatch(r'[？?。.!！\s]*(?:请完成[。.!！]?)?', text[match.end():].strip()))


def _choices(requested, columns, *, outcome=False, complete=True):
    if requested in columns:
        return [requested]
    if not complete:
        return []
    return [name for name, column in columns.items()
            if _label(column.get('variable_label'))[0] == requested
            or outcome and (column.get('value_labels') or {}).get('1') == requested]


def _delta(request, column_unit):
    unit = request['unit']
    amount = Decimal(request['amount'])
    if request['direction'].lower() in ('decrease', '降低', '减少'):
        amount = -amount
    if unit.lower() in ('unit', 'units') or unit == '单位' or unit == column_unit:
        return amount
    requested_scale, stored_scale = yuan_scale(unit), yuan_scale(column_unit)
    if requested_scale and stored_scale:
        return amount * requested_scale / stored_scale
    return None


def first_contrast(core, text, *, after_refit=False):
    """The only input here is the current command and a policy-scoped, registered chain packet."""
    read = getattr(core, 'refit_probability_prefetch' if after_refit else 'probability_prefetch', None)
    if (read is None or core._core_phase is not None or core._steps_used or not text or
            not {'inspect_data_schema', 'inspect_node_context'} <= {tool.get('tool_id') for tool in core.tools}):
        return None
    request = probability_change(text)
    if not request or request['kind'] != 'finite_change' or not request['variable'] or not request['outcome']:
        return None
    if after_refit:
        receipt = read()
        if not receipt or receipt[0] != text:
            return None
        content = receipt[1]
    else:
        content = read(text)
    if content is None:
        return None
    packet = json.loads(content)
    facts = packet['context']['observations']
    labels = facts.get('declared_labels', {})
    columns = {}
    for row in facts['dataset']['columns']:
        name = row['name']
        definition = labels.get(name)
        columns[name] = definition if isinstance(definition, dict) and definition.get('name') == name else {}
    if not columns:
        return None
    complete = not facts['dataset']['columns_omitted']
    variables = _choices(request['variable'], columns, complete=complete)
    outcomes = _choices(request['outcome'], columns, outcome=True, complete=complete)
    variable = variables[0] if len(variables) == 1 else None
    outcome = outcomes[0] if len(outcomes) == 1 else None
    unit = _label(columns[variable].get('variable_label'))[1] if variable else None
    delta = _delta(request, unit)
    levels = columns[outcome].get('value_labels', {}) if outcome else {}
    positive = [code for code, meaning in levels.items() if meaning == request['outcome']]
    coded = outcome and (positive == ['1'] or outcome == request['outcome'])
    # Raw label mappings are never copied into custom prose; the normal packet
    # projection rechecks metadata permissions on each outbound request.
    packet['guidance'] += (' For the finite probability difference in the originating request, use this metadata only while the target remains the same. '
                            'For a supported fitted Logit, propose postestimation.discrete_change using observed '
                            'paired predictions and the signed change in recorded units. Preserve approvals. '
                            'A derivative does not answer this contrast. Continue independent work while clarifying missing fields.')
    if variable and coded and variable != outcome and delta is not None:
        # Attribute the conversion to both columns; if either becomes protected,
        # the existing egress walker withholds the nested value on replay.
        facts['probability_change'] = {variable: {outcome: {'delta': str(delta)}}}
        model = facts.get("model", {})
        if (model.get("model_type") == "logit" and model.get("outcome") == outcome
                and variable in model.get("predictors", ())):
            packet["guidance"] += (" If you select this fitted Logit and need a report, run_operation "
                                   "operation.multi_step accepts changes.playbook with id logit_change_report, "
                                   "model_ref, variable and signed delta. Both steps appear for confirmation.")
        elif after_refit:
            return None
        return {'packet': json.dumps(packet, ensure_ascii=False, sort_keys=True, separators=(',', ':'))}
    if after_refit:
        return None
    # Do not expose raw labels or positive-level values in model guidance.
    if not _only_contrast(text, request):
        facts['probability_change_needs'] = [field for field, missing in (
            ('predictor_column', not variable or variable == outcome), ('recorded_unit', delta is None),
            ('positive_outcome_code', not coded or variable == outcome)) if missing]
        packet['guidance'] += (' Ask the person for the listed missing column definitions at the first reply. '
                               'Do not repeat schema reads or wait to perform independent requested work.')
        return {'packet': json.dumps(packet, ensure_ascii=False, sort_keys=True, separators=(',', ':'))}
    zh = detect_language(text) == 'zh'
    options = ('、' if zh else ', ').join(columns)
    questions = []
    if not variable or variable == outcome:
        questions.append(f'哪一列表示“{request["variable"]}”' if zh else f'which column represents “{request["variable"]}”')
    if delta is None:
        subject = variable or request['variable']
        questions.append(f'“{subject}”列的一个原始单位相当于多少{request["unit"]}' if zh else
                         f'how many {request["unit"]} one recorded unit of {subject} represents')
    if not coded or variable == outcome:
        questions.append(f'哪一列取 1 表示“{request["outcome"]}”' if zh else f'which column equals 1 for “{request["outcome"]}”')
    response = (f'当前数据列包括 {options}。请确认' + '、'.join(questions) + '。' if zh else
                f'The recorded columns include {options}. Please confirm ' + ', and '.join(questions) + '.')
    return {'response': response, 'request': request, 'source': facts['source'], 'columns': list(columns)}

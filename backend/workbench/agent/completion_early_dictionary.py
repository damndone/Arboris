"""Clarify a particular probability contrast using the active chain's first-turn metadata."""
import json
from decimal import Decimal

from .completion_probability import _label, yuan_scale
from ..services.research_requirements import probability_change, standalone_contrast
from .turn_messages import detect_language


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
    from .tools import tool_catalog

    read = getattr(core, 'refit_probability_prefetch' if after_refit else 'probability_prefetch', None)
    if (read is None or core._core_phase is not None or core._steps_used or not text or
            not {'inspect_data_schema', 'inspect_node_context'} <= tool_catalog(core).names):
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
    packet['guidance'] += (' For the finite probability difference in the originating request, use this metadata only while the target remains the same. '
                            'For a supported fitted Logit, propose postestimation.discrete_change using observed '
                            'paired predictions and the signed change in recorded units. Preserve approvals. '
                            'A derivative does not answer this contrast. Continue independent work while clarifying missing fields.')
    if variable and coded and variable != outcome and delta is not None:
        facts['probability_change'] = {variable: {outcome: {'delta': str(delta)}}}
        model = facts.get("model", {})
        if (model.get("model_type") == "logit" and model.get("outcome") == outcome
                and variable in model.get("predictors", ())):
            packet["guidance"] += (" If you select this fitted Logit and need a report, send operation.multi_step "
                                   "changes.steps with postestimation.discrete_change (model_ref, variable, signed "
                                   "delta, at observed_average) and a report.compose step that requires it.")
        elif after_refit:
            return None
        return {'packet': json.dumps(packet, ensure_ascii=False, sort_keys=True, separators=(',', ':'))}
    if after_refit:
        return None
    if not standalone_contrast(text, request):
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

"""Explicit probability-scale questions and their registered post-estimation evidence."""
import math
import re
from decimal import Decimal

from ..services.research_requirements import requested_change, valid_changes

__all__ = [
    "requested_change", "valid_changes", "draft_method_guidance", "missing_change", "yuan_scale", "contrast_clarification",
]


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
    from ..postestimation.workflow_steps import completed_contrast, completed_effect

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
            if finite_changes and completed_contrast(products, ref, artifact, origin, result, source, model):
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
                or not completed_effect(products, ref, artifact, source['sha256'], model)):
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

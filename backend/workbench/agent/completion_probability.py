"""Explicit probability-scale questions and their registered post-estimation evidence."""
import math
import re


# Bind a stated quantity, not a model family inferred from the topic. Limit each
# clause so a quotation, discussion of a method, or unrelated sentence cannot
# turn into an execution requirement.
_INCREMENT = r'[0-9]+(?:\.[0-9]+)?'
_FINITE_ZH = re.compile(rf'每(?P<direction>增加|减少|提高|降低)\s*(?P<amount>{_INCREMENT})\s*(?P<unit>[^，,。！？；\s]{{1,16}})[，,\s]+[^。！？；\n]{{0,70}}?概率(?:会)?(?:变化|改变|增加|降低|提高|下降)(?:了)?多少')
_FINITE_EN = re.compile(
    rf'\bhow much (?:does|would|will) (?:the )?probability\b[^.!?;\n]{{0,100}}?'
    rf'\bchange (?:for|with|after) (?:a |an )?(?P<amount>{_INCREMENT})[- ](?P<unit>\w{{1,24}}) (?P<direction>increase|decrease)\b', re.I)
_AVERAGE = re.compile(r'^(?:please\s+)?(?:report|estimate|compute|calculate)\s+(?:the\s+)?average marginal effect '
                      r'of `?([a-zA-Z_][a-zA-Z_0-9]{0,199})`? on the probability scale[.!]?$', re.I)


def requested_change(text, *, unquoted):
    question = text.strip()
    if match := _AVERAGE.fullmatch(question):
        return {'kind': 'average_derivative', 'variable': match[1]}
    match = _FINITE_ZH.search(unquoted) or _FINITE_EN.search(unquoted)
    if match and len(match['amount']) <= 24:
        return {'kind': 'finite_change', **match.groupdict()}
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
        else:
            return False
        if item.keys() != fields | {'kind'} or any(
                not isinstance(item[key], str) or not 0 < len(item[key]) <= 200 for key in fields):
            return False
    return True


def missing_change(requirements, contract, evidence, products):
    changes = (requirements or {}).get('probability_changes')
    if not changes or not valid_changes(changes) or not contract:
        return None
    if finite := next((item for item in changes if item['kind'] == 'finite_change'), None):
        # The registered margins operation produces a derivative. It has no
        # scenario increment or pair of response predictions to verify.
        return ('The requested finite change in probability is still unverified. Keep the stated increment '
                f"({finite['direction']} {finite['amount']} {finite['unit']}). Report an available local marginal "
                'effect only as an approximation, and disclose '
                'the missing finite contrast. Do not repeatedly refit to obtain it.')
    variables = {item['variable'] for item in changes}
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
                or result.get('operation') != 'margins' or result.get('at') != 'average'
                or result.get('scale') != 'response' or result.get('model_type') not in {'logit', 'probit'}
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
        if not isinstance(result.get('effects'), list):
            continue
        variables.difference_update(row.get('variable') for row in result.get('effects', [])
                                    if isinstance(row, dict) and isinstance(row.get('variable'), str)
                                    and type(row.get('estimate')) in (int, float)
                                    and math.isfinite(row['estimate']))
    if variables:
        return ('Bind a source-matched average marginal effect on the probability scale for '
                + ', '.join(sorted(variables)) + '. Inspect postestimation.margins for the existing binary fit.')
    return None

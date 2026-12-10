"""Versioned, source-bound delivery requirements, not a statistical oracle.

Only registered products count. Step labels, model prose and a tool's success
receipt cannot replace a fitted model, diagnostics or an actual comparison.
"""
from __future__ import annotations

import math
import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ..canonical import sha256_canonical
from .bounds import head, listed
from .context_compiler import read_completion_artifact, read_completion_dataset_source, read_arima_completion_product, read_garch_completion_product, completion_candidate_refs, registered_model_completion_ref
from .completion_sensitivity import INFLUENCE_DISCLOSURE, INFLUENCE_NEXT_STEP, LEAVE_OUT_KEEPS_FLAGGED_STEP, leave_out_keeps_flagged, MAX_OPTIONS, SENSITIVITY_NEXT_STEP, influence_option, specification_options
from .completion_profiles import NATIVE_COMPANIONS, companion_model, iv_ar_wrapper, native_diagnostics, native_findings, verified_iv_ar, with_iv_ar
from .completion_targets import (TARGET_SCHEMA, TARGETS_SCHEMA, computed_result, contract_targets, matches_target,
                                 requested_outcomes, requested_targets, requested_targets_unbound)
from .completion_outcome import NOT_SERVED, OUTCOME_FAMILY, checks_hold, checks_ref, comparison_step, not_served_step, outcome_family_types, same_outcome_families, unserved
from .plan_criteria import REQUIREMENTS_SCHEMA, PROOFS_SCHEMA

VERSION = 'analysis-completion/v1'
PLAYBOOKS = {
    'ols': ('ols', 'ols_robust', 'ols_clustered', 'ols_hac', 'wls'),
    'survival': ('survival_cox',),
    'panel': ('panel_ols',),
    'did': ('did', 'did_twfe', 'twfe_did'),
    'iv': ('iv_2sls',),
    'time_series': ('time_series', 'arima', 'sarima', 'var', 'vecm'),
    'lmm': ('linear_mixed_effects',),
    'garch': ('time_series.arma_garch',),
}
_DATA_TYPES = frozenset({'processed_data', 'raw_data', 'derived_data'})
MODEL_NAMES = {key: names[0] for key, names in PLAYBOOKS.items()}
MODEL_NAMES.update(panel='panel', garch='arma_garch', **{OUTCOME_FAMILY: 'served_family'})


#: (English, Chinese) name of each playbook in the person's partial-completion notes.
PLAYBOOK_LABELS = {'ols': ('OLS', 'OLS'), 'survival': ('Cox survival', 'Cox 生存分析'), 'panel': ('Panel', '面板分析'),
                   'did': ('DID', 'DID'), 'iv': ('IV', 'IV'), 'time_series': ('Time series', '时间序列'),
                   'lmm': ('LMM', 'LMM'), 'garch': ('GARCH', 'GARCH'),
                   OUTCOME_FAMILY: ('Outcome-family model', '结局适用模型')}


def playbook_types(family):
    """Model types a playbook binds; outcome_family reads the registry's declarations."""
    if family == OUTCOME_FAMILY:
        return outcome_family_types(name for names in PLAYBOOKS.values() for name in names)
    return PLAYBOOKS[family]
_REF = {'type': 'object', 'required': ['run_id', 'artifact_id'], 'properties': {
    'run_id': {'type': 'string', 'minLength': 1, 'maxLength': 200},
    'artifact_id': {'type': 'string', 'minLength': 1, 'maxLength': 200}}, 'additionalProperties': False}
CONTRACT_SCHEMA = {'type': 'object', 'required': ['playbooks', 'source'], 'properties': {
    'scope': {'type': 'string', 'enum': ['analysis', 'question']},
    'requirements': REQUIREMENTS_SCHEMA,
    'target': TARGET_SCHEMA,
    'targets': TARGETS_SCHEMA,
    'playbooks': {'type': 'array', 'maxItems': 8, 'uniqueItems': True,
                 'items': {'type': 'string', 'enum': [*PLAYBOOKS, OUTCOME_FAMILY]}},
    'source': {**_REF, 'required': ['run_id', 'artifact_id', 'sha256'], 'properties': {
        **_REF['properties'], 'sha256': {'type': 'string', 'pattern': '^[a-f0-9]{64}$'}}}}, 'additionalProperties': False,
    'not': {'required': ['target', 'targets']},
    'if': {'required': ['scope'], 'properties': {'scope': {'const': 'question'}}},
    'then': {'properties': {'playbooks': {'maxItems': 0}}},
    'else': {'properties': {'playbooks': {'minItems': 1}}}}
#: The Agent names the source; the Workbench binds its sha256 from the registered artifact
#: (a weaker model miscopied one hex digit and retried a refused plan to the end of its
#: nudges, free-route no-thinking round, panel_fe, 2026-10-22).
AGENT_CONTRACT_SCHEMA = {**CONTRACT_SCHEMA, 'properties': {**CONTRACT_SCHEMA['properties'], 'source': {
    **CONTRACT_SCHEMA['properties']['source'], 'required': ['run_id', 'artifact_id'],
    'description': 'run_id and artifact_id of the registered dataset; the Workbench binds its sha256.'}}}
# A source may carry the sha256 the Agent read before; the Workbench returns the verified one.
INSPECT_SCHEMA = {"type": "object", "properties": {"source": {**_REF, "properties": {
    **_REF["properties"], "sha256": {"type": "string", "maxLength": 128}}}}, "additionalProperties": False}
EVIDENCE_SCHEMA = {'type': 'object', 'properties': {
    'requirements': PROOFS_SCHEMA,
    **{key: {'type': 'array', 'maxItems': 24, 'items': _REF} for key in ('models', 'diagnostics', 'sensitivity', 'results')},
    'report': _REF}, 'additionalProperties': False}


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _test(value):
    """A computed diagnostic, rather than an unavailable/empty placeholder."""
    return (isinstance(value, dict) and not value.get('error')
            and value.get('status') not in {'failed', 'unavailable', 'not_applicable'}
            and ('p_value' not in value or (_number(value['p_value']) and 0 <= value['p_value'] <= 1))
            and any(_number(value.get(key)) for key in ('p_value', 'statistic', 'max', 'first_stage_f')))


def _model(artifact):
    if artifact is None or artifact.artifact_type not in {'model_result', 'workflow_result', 'model_result_packet'}:
        return None
    value = artifact.payload or {}
    # These are the persisted workflow/envelope owners, not arbitrary recursive
    # searches for a model_type string somewhere in a document.
    for _ in range(3):
        if isinstance(value.get('result'), dict):
            value = value['result']
        elif isinstance(value.get('payload'), dict):
            value = value['payload']
        else:
            break
    if value.get('model_type') == 'linear_mixed_effects' and artifact.artifact_type != 'model_result_packet':
        return None
    if value.get('status') in {'failed', 'unavailable', 'not_applicable'} or value.get('converged') is False:
        return None
    if value.get('fit_scope') == 'training_only':
        return None
    coefficients = value.get('coefficients')
    if not isinstance(value.get('model_id'), str) or not value['model_id']:
        return None
    if (not _number(value.get('nobs')) or value['nobs'] <= 0 or not isinstance(coefficients, dict)
            or not any(isinstance(row, dict) and _number(row.get('estimate'))
                       and _number(row.get('std_error')) and row['std_error'] >= 0 for row in coefficients.values())):
        return None
    if value.get('point_estimation_fingerprint') is None:
        # Logit, probit and the other registry fits declare no fingerprint; their point
        # estimates are the fit's own record of what it estimated (binary_logit.open.r1, 501cdda6).
        value = {**value, 'point_estimation_fingerprint': sha256_canonical({'point_estimates': {
            name: row['estimate'] for name, row in coefficients.items() if isinstance(row, dict) and _number(row.get('estimate'))}})}
    return value


def _unserved_fit(products, bound):
    """The newest source-bound fit whose family does not serve its outcome, with its check evidence.

    binary_logit.open.r3 (7821c4c7): no outcome fit existed, the repair asked to "bind an eligible
    primary" with no candidates, and the imported OLS that model.rerun could refit with Logit went unnamed."""
    runs, _ = _recent_runs(products)
    for run in runs:
        for ref in completion_candidate_refs(products.runs / run):
            artifact = products.load(ref)
            model = products.model(ref, artifact) if artifact is not None else None
            if model is not None and bound(ref) and (evidence := unserved(products, ref, model)) is not None:
                return ref, model, evidence
    return None


def _listed_terms(model):
    """Up to eight of a candidate's coefficient names, and how many more it has."""
    terms, more = head(model.get('coefficients') or {}, 8)
    return {'terms': terms, **({'terms_omitted': more} if more else {})}


def _recent_runs(products):
    """The newest DERIVE_RUN_LIMIT run names, newest first, and how many older runs are not searched."""
    return head(sorted((path.name for path in products.runs.iterdir()
                        if path.is_dir() and not path.name.startswith(('_', '.'))), reverse=True), DERIVE_RUN_LIMIT)


def _different_estimation(main, alternate):
    left, right = main.get('point_estimation_fingerprint'), alternate.get('point_estimation_fingerprint')
    # Changed uncertainty alone is not a change to the fitted specification.
    return isinstance(left, str) and isinstance(right, str) and len(left) == len(right) == 64 and left != right


def _same_specification(main, alternate):
    """The primary's own terms at another sample, so a leave-out refit and not a different model.

    leverage.open.2 (2026-12-07): a quadratic on the cleaned sample satisfied the influence
    requirement, so the linear fit without the flagged rows was never estimated and the reported
    slope stayed the one the flagged rows flatten.
    """
    left, right = _terms(main), _terms(alternate)
    return bool(left) and left == right


def _terms(model):
    coefficients = model.get('coefficients')
    rows = coefficients.values() if isinstance(coefficients, Mapping) else coefficients or ()
    return tuple(sorted(str(row.get('coefficient_term') or row.get('term') or row.get('name') or '')
                        for row in rows if isinstance(row, dict)))


def _diagnostics(family, values):
    if family == 'ols':
        return any(_test(v.get('breusch_pagan')) and _test(v.get('cooks_distance')) for v in values)
    if family == 'lmm':
        return any(v.get('status') == 'complete' and v.get('summary') and v.get('residual_definitions') for v in values)
    if family == OUTCOME_FAMILY:
        return checks_hold(values)
    if native_diagnostics(family, values):
        return True
    # Native time-series packets use distinct contracts, not these
    # legacy OLS diagnostic dictionaries. Keep their positive path closed
    # until calibrated against actual producer fixtures, rather than treating
    # generic p-value-shaped JSON as family-specific evidence.
    return False



class _Products:
    """One bounded verification pass, shared by source and dependency checks."""
    def __init__(self, project_root):
        self.runs = (Path(project_root) / 'runs').resolve()
        self.cache = {}
        self.lineage_cache = {}
        self.verified_lineage = {}
        self.native_models = {}
        self.native_diagnostics = {}

    def load(self, ref):
        if not isinstance(ref, dict):
            return None
        run_id, artifact_id = ref.get('run_id'), ref.get('artifact_id')
        if not isinstance(run_id, str) or not isinstance(artifact_id, str):
            return None
        root = (self.runs / run_id).resolve()
        if root.parent != self.runs:
            return None
        key = (run_id, artifact_id)
        if key not in self.cache:
            if len(self.cache) >= 256:
                return None
            self.cache[key] = read_completion_artifact(root, artifact_id)
        return self.cache[key]

    def model(self, ref, artifact):
        if artifact is not None and (artifact.artifact_type in {'p7_analysis', 'workflow_capability_result'}
                or (artifact.payload or {}).get('model_type') == 'time_series.arma_garch'):
            key = (ref['run_id'], ref['artifact_id'])
            if key not in self.native_models:
                reader = read_arima_completion_product if artifact.artifact_type == 'p7_analysis' else read_garch_completion_product
                projected = reader(self.runs / ref['run_id'], artifact)
                self.native_models[key] = projected[0] if projected else None
                if projected:
                    self.native_diagnostics[key] = projected[1]
            return self.native_models[key]
        model = _model(artifact)
        return companion_model(self, ref, artifact, model) if model is not None else None

    def diagnostic(self, ref, artifact):
        return self.native_diagnostics.get((ref['run_id'], ref['artifact_id']), artifact.payload if artifact else None)

    def ancestors(self, ref, *, matching_source=None):
        seen, pending, found = set(), [ref], []
        while pending and len(seen) < 256:
            current = pending.pop()
            key = (current['run_id'], current['artifact_id'])
            if key in seen:
                continue
            seen.add(key)
            value = self.load(current)
            if value is None:
                continue
            if value.artifact_type == 'report_collection' and value.payload and 'result_sources' in value.payload:
                pins = value.payload['result_sources']
                if (not isinstance(pins, list) or len(pins) > 24
                        or any(not isinstance(pin, dict) or not isinstance(pin.get('sha256'), str)
                            or (owned := self.load(pin)) is None or owned.sha256 != pin['sha256'] for pin in pins)):
                    continue
            if (matching_source is None or (current['run_id'] == matching_source['run_id']
                    and current['artifact_id'] == matching_source['artifact_id'] and value.sha256 == matching_source['sha256'])):
                found.append(value)
            pending.extend({'run_id': current['run_id'], 'artifact_id': item} for item in value.inputs)
            if value.artifact_type == 'report_collection' and value.payload:
                collection = value.payload
                if (collection.get('schema_version') == 'workflow-report-collection.v1'
                        and collection.get('status') == 'completed' and isinstance(collection.get('steps'), dict)):
                    for step in collection['steps'].values():
                        if not isinstance(step, dict) or step.get('status') != 'completed':
                            continue
                        references = step.get('artifact_ids')
                        if not isinstance(references, list):
                            continue
                        for item in references:
                            if not isinstance(item, str):
                                continue
                            # Native workflow model outputs are run-qualified;
                            # statistical products in the target run are local.
                            run_id, artifact_id = item.split(':', 1) if ':' in item else (current['run_id'], item)
                            pending.append({'run_id': run_id, 'artifact_id': artifact_id})
                    review = collection.get('research_review')
                    if isinstance(review, dict):
                        pending.extend(ref for ref in review.get('result_refs', [])
                            if isinstance(ref, dict) and all(isinstance(ref.get(key), str)
                                for key in ['run_id', 'artifact_id']))
                    pending.extend({'run_id': pin['run_id'], 'artifact_id': pin['artifact_id']}
                                   for pin in collection.get('result_sources', []))
            if value.artifact_type == 'raw_data':
                run_id = current['run_id']
                if run_id not in self.lineage_cache:
                    self.lineage_cache[run_id] = read_completion_dataset_source(self.runs / run_id)
                lineage = self.lineage_cache[run_id]
                if lineage is not None and value.sha256 == lineage['upload_sha256']:
                    parent = self.load(lineage['source'])
                    if (parent is not None and parent.artifact_type in _DATA_TYPES
                            and parent.sha256 == lineage['source']['sha256']):
                        self.verified_lineage[run_id] = {'run_id': run_id, 'sha256': lineage['sha256']}
                        pending.append(lineage['source'])
        return found


class CompletionEvidenceError(ValueError):
    def __init__(self, message, *, corrections=()):
        super().__init__(message)
        self.code = 'COMPLETION_EVIDENCE_UNRESOLVED'
        self.corrections = list(corrections)


def _source_bound(products, source, ref):
    return source is not None and any(item.sha256 == source.sha256 for item in products.ancestors(ref))


def report_missing_sources(products, report_ref, selected_refs):
    """Shared provenance coverage for playbooks and approved report requirements."""
    ancestors = products.ancestors(report_ref)
    return [ref for ref in selected_refs if (value := products.load(ref)) is None
            or not any(item.sha256 == value.sha256 for item in ancestors)]


def _registered_alias_replacement(products, source, ref):
    """Suggest a unique verified model identity; never rewrite submitted refs."""
    if not isinstance(ref, dict) or not isinstance(ref.get('run_id'), str):
        return None
    alias = ref.get('artifact_id')
    if not isinstance(alias, str) or not alias.startswith('model_results:'):
        return None
    root = (products.runs / ref['run_id']).resolve()
    if root.parent != products.runs:
        return None
    model_id = alias[len('model_results:'):]
    registered = registered_model_completion_ref(root, {'model_id': model_id})
    if registered is None:
        return None
    candidate = {'run_id': registered['run_id'], 'artifact_id': registered['artifact_id']}
    artifact = products.load(candidate)
    model = products.model(candidate, artifact)
    return (candidate if model is not None and model.get('model_id') == model_id
            and _source_bound(products, source, candidate) else None)


def _evidence_binding_errors(products, source, evidence):
    errors, corrections = [], []
    for slot in ('models', 'diagnostics', 'sensitivity', 'results', 'report'):
        values = evidence.get(slot, [])
        values = [values] if slot == 'report' and values else values
        if not isinstance(values, list):
            errors.append(f'{slot}: references must be a list')
            continue
        for index, ref in enumerate(values):
            numeric_alias = (isinstance(ref, dict) and isinstance(ref.get('artifact_id'), str)
                             and ref['artifact_id'].startswith('model_results:'))
            # A plan can record pending delivery work. Diagnostics, comparisons
            # and report collections keep their existing family-specific gate;
            # a uniform ancestry rule here must not block a verified primary's
            # progress because its report has not been composed yet.
            if slot not in ('models', 'results') and not numeric_alias:
                continue
            artifact = products.load(ref)
            valid = not numeric_alias and artifact is not None and _source_bound(products, source, ref)
            if valid and slot == 'results':
                valid = computed_result(products, ref, artifact)
            if valid and slot == 'models':
                valid = products.model(ref, artifact) is not None
            if valid:
                continue
            field = f'{slot}[{index}]'
            errors.append(field + ': no verified source-bound registered artifact')
            if (slot == 'results' and iv_ar_wrapper(artifact) is not None
                    and _source_bound(products, source, ref)):
                errors.append('This iv.ar_confidence artifact belongs in completion_evidence.diagnostics: '
                    + json.dumps(ref, ensure_ascii=False)
                    + '. Nothing was saved or moved; this role hint does not certify its model, source or AR proof')
            replacement = (_registered_alias_replacement(products, source, ref)
                           if slot in ('models', 'results') else None)
            if replacement is not None:
                corrections.append({'field': field, 'rejected_ref': dict(ref),
                                    'replacement_ref': replacement})
    return errors, corrections


def validate_completion_evidence(project_root, contract, evidence):
    """Check concrete answer bindings; pending delivery refs stay gate-owned."""
    products = _Products(project_root)
    source = products.load(contract.get('source')) if isinstance(contract, dict) else None
    if (source is None or source.artifact_type not in _DATA_TYPES
            or source.sha256 != contract.get('source', {}).get('sha256')):
        raise CompletionEvidenceError('Completion evidence needs a verified completion source first.')
    if not isinstance(evidence, dict):
        raise CompletionEvidenceError('Completion evidence must be an object of registered references.')
    errors, corrections = _evidence_binding_errors(products, source, evidence)
    if errors:
        shown_corrections, more_corrections = head(corrections, 8)
        raise CompletionEvidenceError(listed(errors, 4, separator='; ') +
            '. Numeric result_ref aliases are not artifact_id values. Inspect existing registered receipts; '
            'use the explicit replacement refs when provided, without rerunning or weakening completion.'
            + (f' {more_corrections} further corrections are not listed; fix these and check again.'
               if more_corrections else ''),
            corrections=shown_corrections)
    return evidence


def source_receipt(project_root, ref):
    """Discover a registered dataset identity without exposing rows or paths."""
    value = _Products(project_root).load(ref)
    if value is None or value.artifact_type not in _DATA_TYPES:
        return None
    return {'run_id': ref['run_id'], 'artifact_id': ref['artifact_id'], 'sha256': value.sha256}


def evaluate(project_root, contract, evidence, *, suggest=False, options=False, _products=None, _selected_primaries=None,
             target_source=None):
    """Recheck actual products on every final answer, including after restart.

    Missing or unsupported evidence stays partial. There is no model-call path,
    no result creation, and no permission decision inside this read-only gate.
    """
    missing = []
    products = _products if _products is not None else _Products(project_root)
    evidence = evidence or {}
    if not contract:
        return _result(['completion_contract:select_playbooks_and_source'], products)
    else:
        families = contract['playbooks']
        source = products.load(contract['source'])
        if (source is None or source.sha256 != contract['source']['sha256']
                or source.artifact_type not in _DATA_TYPES):
            source = None
            missing.append('source:changed_or_unavailable')
    groups = {key: [(ref, products.load(ref)) for ref in evidence.get(key, [])]
              for key in ('models', 'diagnostics', 'sensitivity', 'results')}
    repairs = []
    sensitivity_options = []
    disclosures = []
    not_served = {}

    def bound(ref):
        return source is not None and any(a.sha256 == source.sha256 for a in products.ancestors(ref))

    def target_bound(ref):
        if target_source is None:
            return bound(ref)
        return (source is not None and contract['source'] == target_source
                and bool(products.ancestors(ref, matching_source=target_source)))

    targets = contract_targets(contract)
    unbound = [target for target in targets
               if not any(target_bound(ref) and matches_target(target, products.load(ref), contract['source']['sha256'])
                          for ref in evidence.get('results', []))]
    if unbound:
        missing.append('target:computed_estimand_not_bound')
    if contract.get('scope') == 'question':
        results = [(ref, products.load(ref)) for ref in evidence.get('results', [])]
        if not results or any(not bound(ref) or not computed_result(products, ref, artifact) for ref, artifact in results):
            missing.append('question:computed_source_bound_result')
        refused = [found for ref, artifact in results
                   if (model := products.model(ref, artifact)) is not None and (found := unserved(products, ref, model))]
        if refused:
            missing.append(NOT_SERVED)
        result = {**_result(missing, products, targets=targets, unbound=unbound), 'scope': 'question',
                  **({'outcome_not_served': refused[0]} if refused else {})}
        if missing and (suggest or options):
            errors, corrections = _evidence_binding_errors(products, source, evidence)
            if errors:
                result['repair_steps'] = corrections or [{'reason': 'unverified_result_binding'}]
                shown_corrections, more_corrections = head(corrections, 4)
                refs = [item['replacement_ref'] for item in shown_corrections]
                result['next_step'] = (
                    'Call update_plan with completion_evidence.results using these verified registered references: '
                    + json.dumps(refs, ensure_ascii=False)
                    + (f' and the {more_corrections} more in repair_steps' if more_corrections else '')
                    + '. This repairs identity only; the gate must recheck the source and result. Keep existing computed results; do not refit just to repair a reference.'
                    if refs else 'Inspect completed operation receipts and copy their canonical completion_ref into '
                    'update_plan completion_evidence.results. The submitted result is unverified; do not invent IDs, '
                    'claim completion, or rerun merely to create plan history.')
                # The repair catalog has verified real products too. Expose
                # their exact references while retaining the original missing
                # state; discovering a replacement never accepts the alias.
                result.update(_result(missing, products, targets=targets, unbound=unbound))
        return result

    for family in families:
        names = playbook_types(family)
        candidates = [(ref, model) for ref, artifact in groups['models']
                      if (model := products.model(ref, artifact)) is not None and model.get('model_type') in names and bound(ref)]
        matches = [(ref, model) for ref, model in candidates if unserved(products, ref, model) is None]
        if len(matches) < len(candidates) and NOT_SERVED not in missing:
            missing.append(NOT_SERVED)
            refused = next(unserved(products, ref, model) for ref, model in candidates if (ref, model) not in matches)
            not_served.update(refused)
        if len(matches) != 1:
            missing.append(f'{family}:model:{MODEL_NAMES[family]}')
            if suggest:
                refit = _unserved_fit(products, bound) if family == OUTCOME_FAMILY and not matches else None
                unsearched = _recent_runs(products)[1] if family == OUTCOME_FAMILY and not matches and not refit else 0
                repairs.append({'family': family, 'reason': 'ambiguous_primary' if matches else 'no_eligible_primary',
                    'candidates': [ref for ref, _ in matches],
                    **({'older_runs_not_searched': unsearched} if unsearched else {}),
                    **({'refit': {'operation_id': 'model.rerun', 'owner_run_id': refit[0]['run_id'],
                                  'op_node_id': f"model:{refit[1]['model_id']}"}} if refit else {}),
                    'action': not_served_step(refit[2]) if refit else 'Bind exactly one eligible source-bound primary model. Use the fixed specification and research question, never significance, to choose; put other fitted specifications in sensitivity. Summary artifacts are not model results.'})
        main_ref, main = matches[0] if len(matches) == 1 else (None, None)
        if main_ref is not None and _selected_primaries is not None and main_ref not in _selected_primaries:
            _selected_primaries.append(main_ref)
        diagnostic_values = [value for ref, artifact in groups['diagnostics']
                             if artifact is not None and artifact.artifact_type in {'model_diagnostic', 'lmm_analysis_evidence', 'analysis_completion_evidence', 'p7_analysis', 'workflow_capability_result', 'model_result',
                                                                                     *(('model_checks',) if family == OUTCOME_FAMILY else ())}
                             and bound(ref) and main_ref and ref['run_id'] == main_ref['run_id']
                             and (value := products.diagnostic(ref, artifact)) and value.get('model_id') == main.get('model_id')
                             and (family != 'lmm' or artifact.artifact_type == 'lmm_analysis_evidence')
                             and (main.get('model_type') not in NATIVE_COMPANIONS
                                  or ref['artifact_id'] == main['model_id'] + '.completion')]
        if family == 'iv' and main_ref:
            diagnostic_values = with_iv_ar(products, main_ref, main, diagnostic_values,
                [(ref, artifact) for ref, artifact in groups['diagnostics'] if artifact and bound(ref)])
            if (suggest or options) and any(((v.get('diagnostics') or {}).get('iv', {}).get('weak_instruments') or {}).get('anderson_rubin_95', {}).get('kind') == 'not_computed' for v in diagnostic_values):
                repairs.append({'family': 'iv', 'reason': 'ar_not_requested',
                    'operation': {'operation_id': 'iv.ar_confidence',
                                  'spec': {'model_run_id': main_ref['run_id'], 'model_ref': main['model_id']}},
                    'action': 'Explicitly propose this fixed-model AR operation under the original permissions; do not change its specification or covariance. Include the resulting evidence in diagnostics and in a newly composed report.'})
        if not _diagnostics(family, diagnostic_values):
            reason = 'computed_and_model_bound' if family in {'ols', 'lmm', 'survival', 'iv', 'panel', 'did', OUTCOME_FAMILY} else 'native_profile_unverified'
            missing.append(f'{family}:diagnostics:{reason}')
            if suggest and family == OUTCOME_FAMILY and main_ref:
                record = checks_ref(main_ref, main)
                named = any({'run_id': r['run_id'], 'artifact_id': r['artifact_id']} == record for r, _ in groups['diagnostics'])
                if products.load(record) is None or named:
                    repairs.append({'family': family, 'reason': 'fit_checks_do_not_hold', 'diagnostics': [record],
                        'action': f"The primary fit's check record {record['artifact_id']} is absent or reports a failing "
                                  "check. Report that limitation to the user; do not refit or drop the check."})
                else:
                    repairs.append({'family': family, 'reason': 'fit_checks_not_bound', 'diagnostics': [record],
                        'action': f"Bind {record['artifact_id']} of run {record['run_id']}, the primary fit's own check "
                                  "record, in diagnostics: it is what this requirement reads."})
        missing.extend(native_findings(family, diagnostic_values))
        compared = (set(names) | set(same_outcome_families(main.get('model_type')))
                    if family == OUTCOME_FAMILY and main else names)
        alternate_refs = [(ref, model) for ref, artifact in groups['sensitivity']
                          if (model := products.model(ref, artifact)) is not None and model.get('model_type') in compared and bound(ref)]
        alternates = [model for _, model in alternate_refs]
        comparisons = [alternate for alternate in alternates if main and _different_estimation(main, alternate)]
        if not comparisons:
            missing.append(f'{family}:sensitivity:distinct_point_estimation')
        influential = [v['cooks_distance'] for v in diagnostic_values if (v.get('cooks_distance') or {}).get('n_high', 0) > 0]
        influence_missing = False
        offered = []
        if family == 'ols' and influential:
            sample = main.get('analysis_sample_fingerprint')
            threshold = influential[0].get('threshold')
            leave_outs = [(ref, alternate) for ref, alternate in alternate_refs
                          if _different_estimation(main, alternate) and _same_specification(main, alternate)
                          and alternate.get('analysis_sample_fingerprint')
                          and alternate['analysis_sample_fingerprint'] != sample]
            partial = [ref for ref, alternate in leave_outs
                       if main_ref and leave_out_keeps_flagged(project_root, main_ref, main, threshold, ref, alternate)]
            if partial and suggest:
                repairs.append({'family': family, 'reason': 'leave_out_keeps_flagged_rows', 'sensitivity': partial[:4],
                                'action': LEAVE_OUT_KEEPS_FLAGGED_STEP})
            if not sample or len(partial) == len(leave_outs):
                option = influence_option(project_root, main_ref, main, threshold) if main_ref else None
                if option and 'unavailable' in option:
                    # The data rules the refit out: the report states why instead of the gate looping.
                    disclosures.append({'requirement': 'ols:sensitivity:influence_sample_comparison',
                                        'reason': option['unavailable'], 'action': INFLUENCE_DISCLOSURE})
                else:
                    missing.append('ols:sensitivity:influence_sample_comparison')
                    influence_missing = True
                    offered = [option]
        if (suggest or options) and main_ref and (influence_missing or not comparisons):
            if not comparisons:
                offered += specification_options(project_root, main_ref, main)
            sensitivity_options.extend(option for option in offered if option)
            if suggest:
                action = (INFLUENCE_NEXT_STEP if influence_missing else comparison_step(main.get('model_type'))
                          if family == OUTCOME_FAMILY else SENSITIVITY_NEXT_STEP)
                repairs.append({'family': family, 'reason': 'no_distinct_sensitivity_fit', 'action': action})
    report_ref = evidence.get('report')
    assembled_report = None
    report = products.load(report_ref)
    json_report = report is not None and report.payload and report.payload.get('sections')
    native_report = report is not None and report.suffix in {'.html', '.pdf', '.md'} and report.size_bytes > 0
    if report is None or report.artifact_type != 'report' or not (json_report or native_report):
        missing.append('report:registered_nonempty')
        if suggest:
            repairs.append({'reason': 'unregistered_or_empty_report',
                'action': 'Use an exact registered report reference from the catalog or completed-operation receipt, including its actual format suffix. Never invent or append an ID. Compose a report if no verified report covers the required results.'})
    elif not bound(report_ref) or report_missing_sources(products, report_ref,
            [ref for ref, _ in groups['models'] + groups['diagnostics'] + groups['sensitivity'] + groups['results']]):
        missing.append('report:result_sources')
        if suggest:
            repairs.append({'reason': 'report_does_not_cover_selected_evidence',
                'action': 'Compose a report using the exact selected primary, diagnostics, sensitivity and AR references. An earlier report cannot cover evidence produced after it; do not relabel or reuse it as complete.'})
    else:
        assembled_report = {'run_id': report_ref['run_id'], 'artifact_id': report_ref['artifact_id'],
                            'sha256': report.sha256}
    catalog = _evidence_catalog(products, source, contract, evidence, bound, groups) if suggest else None
    result = _result(missing, products, targets=targets, unbound=unbound)
    if assembled_report is not None:
        result['assembled_report'] = assembled_report
    if suggest:
        result['evidence_catalog'] = catalog
    if suggest or repairs:
        result['repair_steps'] = repairs
    if sensitivity_options:
        result['sensitivity_options'], options_omitted = head(sensitivity_options, MAX_OPTIONS)
        if options_omitted:
            result['sensitivity_options_omitted'] = options_omitted
    if disclosures:
        result['disclosures'] = disclosures
    if not_served:
        result['outcome_not_served'] = not_served
    return result


def _evidence_catalog(products, source, contract, evidence, bound, groups):
    """Explicit inspection only: exact verified references, no automatic selection."""
    catalog = {'models': [], 'reports': [], 'run_limit': 4, 'references_per_run_limit': 48,
               'model_limit': 8, 'report_limit': 4, 'omitted_model_count': 0, 'omitted_report_count': 0}
    if source is None:
        return catalog
    refs = [contract['source'], *evidence.get('models', []), *evidence.get('diagnostics', []),
            *evidence.get('sensitivity', []), *([evidence['report']] if evidence.get('report') else [])]
    runs = list(dict.fromkeys(ref['run_id'] for ref in refs))
    catalog['omitted_run_count'] = max(0, len(runs) - 4)
    candidates = []
    for run in runs[:4]:
        root = (products.runs / run).resolve()
        if root.parent == products.runs:
            candidates.extend((ref, products.load(ref)) for ref in completion_candidate_refs(root))
    candidates = [(ref, artifact) for ref, artifact in candidates if artifact is not None and bound(ref)]
    for ref, artifact in candidates:
        model = products.model(ref, artifact)
        if model is not None:
            for family in contract['playbooks']:
                if model.get('model_type') not in playbook_types(family) or unserved(products, ref, model) is not None:
                    continue
                diagnostics = [(dref, products.diagnostic(dref, diagnostic)) for dref, diagnostic in candidates
                    if dref['run_id'] == ref['run_id']
                    and (diagnostic.artifact_type in {'model_diagnostic', 'lmm_analysis_evidence', 'analysis_completion_evidence'}
                         or (family in {'time_series', 'garch'} and dref == ref))
                    and (model.get('model_type') not in NATIVE_COMPANIONS
                         or dref['artifact_id'] == model['model_id'] + '.completion')
                    and (value := products.diagnostic(dref, diagnostic)) and value.get('model_id') == model['model_id']
                    and (family != 'lmm' or diagnostic.artifact_type == 'lmm_analysis_evidence')]
                if len(catalog['models']) < 8:
                    if family == OUTCOME_FAMILY:
                        # The record the family's requirement reads, listed first within the two shown.
                        record = checks_ref(ref, model)
                        if (checks := products.load(record)) is not None and bound(record) and (
                                value := products.diagnostic(record, checks)) and value.get('model_id') == model['model_id']:
                            diagnostics.insert(0, (record, value))
                    eligible = [dref for dref, _ in diagnostics]
                    values = [value for _, value in diagnostics]
                    if family == 'iv':
                        supplements = [(dref, d) for dref, d in candidates
                            if verified_iv_ar(products, ref, model, dref, d) is not None]
                        eligible.extend(dref for dref, _ in supplements)
                        values = with_iv_ar(products, ref, model, values, supplements)
                    catalog['models'].append({'family': family, 'ref': ref, 'model_id': model['model_id'],
                        'diagnostics': eligible[:2], 'omitted_diagnostic_count': max(0, len(eligible)-2),
                        'diagnostics_meet_requirements': _diagnostics(family, values) and not native_findings(family, values),
                        'diagnostic_findings': native_findings(family, values)})
                else:
                    catalog['omitted_model_count'] += 1
        elif artifact.artifact_type == 'report' and (
                (artifact.payload and artifact.payload.get('sections'))
                or (artifact.suffix in {'.html', '.pdf', '.md'} and artifact.size_bytes > 0)):
            ancestors = products.ancestors(ref)
            covers = all(value and any(a.sha256 == value.sha256 for a in ancestors)
                         for _, value in groups['models'] + groups['diagnostics'] + groups['sensitivity'])
            if len(catalog['reports']) < 4:
                catalog['reports'].append({'ref': ref, 'covers_submitted_evidence': bool(covers)})
            else:
                catalog['omitted_report_count'] += 1
    return catalog


def _result(missing, products, *, targets=(), unbound=()):
    verified = [{'run_id': run, 'artifact_id': key, 'sha256': value.sha256}
                for (run, key), value in products.cache.items() if value is not None]
    lineage = list(products.verified_lineage.values())
    named = ({'target': targets[0]} if len(targets) == 1 else {'targets': list(targets)} if targets else {})
    if unbound and len(targets) > 1:
        named['unbound_targets'] = list(unbound)
    return {**named, 'version': VERSION, 'status': 'partial' if missing else 'requirements_met',
            'missing': missing, 'scientific_validity': 'not_certified', 'verified_artifacts': verified[:8],
            'verified_artifact_count': len(verified), 'omitted_verified_artifacts': max(0, len(verified) - 8),
            'verified_lineage': lineage[:8], 'verified_lineage_count': len(lineage),
            'verified_manifest_sha256': sha256_canonical({'artifacts': verified, 'lineage': products.verified_lineage}),
            'limitations': ['Delivery requirements do not certify method choice, identification, inference validity, report fidelity or export rendering quality.']}


_CLAIM = re.compile(
    r'分析(?:已|已经|全部|现已|已全部|现已全部)?完成|(?:已|已经)完成(?:全部|所有)?(?:分析|研究)'
    r'|(?:analysis|analyses|research)\s+(?:(?:is|are|has been|have been)\s+)?(?:now\s+)?(?:complete[d]?|finished)'
    r'|(?:finished|completed)\s+(?:the\s+)?(?:analysis|analyses|research)'
    r'|(?:本|当前|这项|该)?问题(?:导向)?(?:已|已经|现已)?完成(?=$|[\s。！？.!?（(，,；;])'
    r'|(?:本|当前|该)?问题(?:的)?(?:全部|所有)(?:要求)?(?:已|均已)?满足(?=$|[\s。！？.!?（(，,；;])'
    r'|(?:^|\n)[ \t✅✓*#-]*(?:判断标准)?全部满足(?=$|[\s。！？.!?（(，,；;：:])'
    r'|(?:focused\s+)?question\s+(?:(?:is|has been)\s+)?complete[d]?\b'
    r'|(?:focused\s+)?question\s+requirements\s+(?:are\s+)?satisfied\b(?!\s+(?:(?:only\s+)?partially|in\s+part)\b)'
    r'|(?:交付|分析|统计|工作流)?报告(?:文件)?(?:已|已经|现已)(?:生成|保存|导出|写出|输出|完成)'
    r'|(?:report|deliverable)(?:\s+file)?\s+(?:has\s+been|was)\s+(?:successfully\s+)?'
    r'(?:generated|saved|exported|written|created|produced)(?=\s*[(\[]|\s*(?:[.,;:!?]|$))', re.I)
_GENERIC_CLAIM = re.compile(r'全部完成|everything\s+is\s+(?:done|complete)', re.I)
_FULL_REQUEST = re.compile(r'完整分析|全部分析|全面分析|(?:full|complete|entire|end.to.end)\s+analysis', re.I)


def enforce_request_scope(result, request_text):
    if requested_targets_unbound(result, requested_targets(request_text), requested_outcomes(request_text)):
        result = {**result, 'status': 'partial',
                  'missing': list(dict.fromkeys([*result['missing'], 'target:requested_estimand_unbound']))}
    if result.get('scope') == 'question' and _FULL_REQUEST.search(request_text or ''):
        return {**result, 'status': 'partial',
                'missing': list(dict.fromkeys([*result['missing'], 'task_scope:full_analysis_required']))}
    return result


_QUOTED = re.compile(r'```[\s\S]*?```|`[^`\n]*`|"[^"\n]*"|“[^”\n]*”|‘[^’\n]*’|「[^」\n]*」|『[^』\n]*』'
                     r"|(?<!\w)'[^'\n]+'(?!\w)")
_MENTION_PREFIX = re.compile(
    r'(?:\b(?:not|never)(?:\s+(?:yet|call|consider|declare|mark|the|this|it|an))*'
    r'|\b(?:label|field|column|phrase|term|named|called|says|means)|并非|不是|并不表示|不能说|字段(?:名)?|术语)\s*$', re.I)
_MENTION_SUFFIX = re.compile(r'^\s*(?:\?|？|率|度|前|后|时|的含义|是什么意思|\b(?:means?|denotes?|would mean)\b)', re.I)


def _claim_spans(content, *, generic, request_text=None):
    """Find assertions about delivery, leaving quotations, data labels and negations intact."""
    matches = [match for pattern in ((_CLAIM, _GENERIC_CLAIM) if generic else (_CLAIM,))
               for match in pattern.finditer(content)]
    if not matches:
        return []
    full_request = bool(_FULL_REQUEST.search(request_text or ''))
    quotes = [m.span() for m in _QUOTED.finditer(content)]
    spans = []
    for match in matches:
        start = match.start() + len(match.group()) - len(match.group().lstrip())
        end = match.end()
        quote = next(((left, right) for left, right in quotes if left <= start and end <= right), None)
        if quote:
            left, right = quote
            heading = (full_request and not str(content)[:left].strip(' \t\n#*') and start == left + 1 and end == right - 1
                       and re.match(r'[ \t]*(?:[—–:：-]|\n)', content[right:]))
            if not heading:
                continue
        if (_MENTION_PREFIX.search(content[max(0, start - 100):start])
                or _MENTION_SUFFIX.match(content[end:end + 25])):
            continue
        spans.append((start, end))
    return sorted(set(spans))


def qualify_completion_claims(content, replacement):
    for start, end in reversed(_claim_spans(content, generic=True)):
        content = str(content)[:start] + replacement + content[end:]
    return content


def claims_completion(content, request_text=None):
    return bool(_claim_spans(content, generic=request_text is None or bool(_FULL_REQUEST.search(request_text)),
                             request_text=request_text))


def _missing_label(code, language):
    family, _, requirement = code.partition(':')
    special = {
        'plan:approved_criteria_unverified': (
            'The plan you approved is not fully covered by verified results yet.',
            '批准的计划里还有内容没有对应到已核验的结果。'),
        'task_requirements:unverified': (
            'The original user task requirements are unverified. Restore the user-message evidence or explicitly revise the plan as a person before certifying completion.',
            '原始用户任务要求尚未核验。需恢复真实用户消息证据，或由用户明确修订计划后才能确认完成。'),
        'target:requested_estimand_unbound': (
            'The causal quantity you asked for is not tied to a verified estimate; a regression coefficient does not stand in for it.',
            '你要求的因果目标量还没有对应到已核验的估计；普通回归系数不能代替它。'),
        'target:requested_source_unbound': (
            'The current source does not match the dataset you selected for these causal targets.',
            '当前数据来源与您为这些因果目标指定的数据集不一致。'),
        'target:computed_estimand_not_bound': (
            'No result estimates the causal quantity you asked for with its variables.',
            '还没有结果估计出你要求的因果目标量。'),
        'question:requested_probability_change': (
            'The probability change you requested has no matching verified result.',
            '你要求的概率变化尚无相符的已核验结果。'),
        'question:computed_source_bound_result': (
            'This answer is not yet tied to a result computed from this dataset.',
            '这个回答还没有对应到一个从这份数据算出来的结果。'),
        NOT_SERVED: (
            'The answer rests on a model family that is not declared for this outcome type; refit with one that is.',
            '回答依据的模型族不适用于这种结局类型，需要换用适用的模型族重新拟合。'),
        'task_scope:full_analysis_required': (
            'The request requires a full analysis; a focused-question contract cannot satisfy it.',
            '用户要求完整分析，单项问题合同不能替代完整分析验收。'),
        'garch:diagnostics:invalid_variance_parameters': (
            'Production variance parameters fail their native constraints.',
            '生产方差参数未通过原生约束，需修正模型。'),
        'garch:diagnostics:inadmissible_mean_roots': (
            'Production mean roots are inadmissible; revise the specification.',
            '生产均值模型的根不满足平稳或可逆条件，需修正设定。'),
        'garch:diagnostics:calendar_gaps_unverified': (
            'Regular-calendar gaps remain; revise the time interpretation.',
            '规则日历存在间隙，需修正时间解释，不能自动填补。'),
        'garch:diagnostics:stationarity_unresolved': (
            'Stationarity remains unresolved for the transformed GARCH input.',
            'GARCH 实际转换序列的平稳性仍未解决。'),
        'garch:diagnostics:mean_correlation_requires_revision': (
            'Production standardized innovations retain mean correlation.',
            '生产标准化创新仍有均值自相关，需修正均值设定。'),
        'garch:diagnostics:remaining_arch_requires_revision': (
            'Production standardized innovations retain ARCH.',
            '生产标准化创新仍有 ARCH，需修正方差设定。'),
        'time_series:diagnostics:irregular_sampling_unverified': (
            'Observed times are irregular; an equal-spacing interpretation needs revision.',
            '观测时间不规则；需修正等间距解释，不能自动填补。'),
        'time_series:diagnostics:inadmissible_arima_roots': (
            'ARIMA roots are inadmissible; revise the frozen model specification.',
            'ARIMA 根不满足平稳或可逆条件，需修正模型设定。'),
        'time_series:diagnostics:stationarity_unresolved': (
            'Stationarity remains unresolved by the fixed ADF/KPSS diagnostics; revise or explain the transformation.',
            '固定 ADF／KPSS 诊断尚未解决平稳性问题；需修正或解释转换设定。'),
        'time_series:diagnostics:residual_correlation_requires_revision': (
            'Residual autocorrelation remains; revise the mean specification.',
            '残差仍有自相关，需修正均值设定。'),
        'time_series:diagnostics:conditional_variance_requires_revision': (
            'Residual ARCH remains; assess an applicable variance model.',
            '残差仍有 ARCH，需评估适用的条件方差模型。'),
        'survival:diagnostics:ph_rejected_requires_model_revision': (
            'Cox PH was rejected; the time-varying effect requires an explicit model revision.',
            'Cox 比例风险检验拒绝：时变效应尚未用适用模型处理，需明确修订方案。'),
        'panel:diagnostics:within_dependence_inference_unverified': (
            'Inference allowing within-unit dependence has not been validated for this panel fit.',
            '该面板拟合的组内相关推断尚未核验；不能用逐行 HC 当作固定 T 的聚类推断。'),
        'did:diagnostics:within_dependence_inference_unverified': (
            'Inference allowing within-unit dependence has not been validated for this DID fit.',
            '该 DID 拟合的组内相关推断尚未核验。'),
        'panel:diagnostics:few_clusters_inference_unverified': (
            'There are fewer than 10 clusters; small-cluster inference remains unverified.',
            '聚类少于 10 个，少聚类推断仍未验证，不能声称分析完成。'),
        'did:diagnostics:few_clusters_inference_unverified': (
            'There are fewer than 10 clusters; DID inference remains unverified.',
            '聚类少于 10 个，DID 的少聚类推断仍未验证。'),
        'did:diagnostics:pretrends_unavailable': (
            'There are no estimable pre-period leads to test; the design needs additional evidence.',
            '没有可估计的前导项，无法检验预趋势；需补充识别证据或明确修订方案。'),
        'did:diagnostics:pretrends_partly_unidentified': (
            'Some declared pre-period leads are unidentified; a test of the remainder is insufficient.',
            '部分前导项未识别，仅检验其余项不足以完成预趋势诊断。'),
        'did:diagnostics:pretrends_rejected_requires_revision': (
            'Zero pre-period coefficients were rejected; review and revise the identifying design.',
            '前导项为零的检验被拒绝，需复核并明确修订识别方案。'),
        'did:diagnostics:staggered_interpretation_requires_revision': (
            'Staggered TWFE is not a generic ATT; an appropriate estimator/estimand revision is required.',
            '交错实施 TWFE 不能直接解释为一般 ATT；需采用适用估计器并明确目标量。'),
        'iv:diagnostics:ar_unavailable': (
            'The global AR confidence set is unavailable or uncertified; weak-instrument inference remains incomplete.',
            'AR 全局置信集合不可用或未认证，弱工具推断仍未完成；需按不可用原因修订方案。'),
        'iv:diagnostics:ar_empty_requires_model_revision': (
            'The AR set is empty: the joint model restrictions require review, not a precise effect claim.',
            'AR 集合为空：需复核联合模型限制，不能据此声称效应已精确估计。'),
        'iv:diagnostics:overidentification_rejected_requires_model_revision': (
            'The joint over-identifying restrictions were rejected; revise and justify the model.',
            '过度识别联合限制被拒绝，需明确修订模型并给出理由。'),
        'method_choice:override_reason': (
            'The primary fit departed from the suggested methods without a verified pre-fit reason.',
            '主模型采用了建议之外的方法，缺少拟合前记录的选择理由。'),
        'survival:diagnostics:delayed_entry_not_validated': (
            'The Cox PH test with delayed entry has not been validated.',
            '延迟入组情形的 Cox 比例风险检验尚未验证。')}
    if code.startswith('plan:step:'):
        step_id = code.removeprefix('plan:step:')
        return (f'尚未核验计划步骤 {step_id}。' if language == 'zh' else
                f'Approved plan step {step_id} still needs verification.')
    if code in special:
        return special[code][1 if language == 'zh' else 0]

    if language != 'zh':
        labels = {'completion_contract': 'No analysis plan is saved, so results are not yet tied to a dataset source.',
                  'source': 'The dataset source changed or is unavailable.',
                  'report': 'A report with verified result sources is missing.'}
        if family in labels:
            return labels[family]
        label = PLAYBOOK_LABELS.get(family, (family, family))[0]
        return label + ': ' + ('native diagnostic evidence has not been validated.' if 'native_profile' in requirement
                               else 'a source-bound primary fit is missing.' if requirement.startswith('model:')
                               else 'computed, model-bound diagnostics are missing.' if requirement.startswith('diagnostics:')
                               else 'a fitted sensitivity comparison is missing.')
    labels = {'completion_contract': '还没有保存分析计划，结果也还没有对应到数据来源。',
              'source': '数据来源已改变或当前不可用。',
              'report': '缺少引用已核验结果的报告。'}
    if family in labels:
        return labels[family]
    label = PLAYBOOK_LABELS.get(family, (family, family))[1]
    if 'native_profile' in requirement:
        return label + '：原生诊断证据的完成规则尚未校准。'
    if requirement.startswith('model:'):
        return label + ' 主模型：缺少与数据来源一致的拟合结果。'
    if requirement.startswith('diagnostics:'):
        return label + '：缺少已计算且绑定主模型的诊断。'
    if 'influence_sample' in requirement:
        return label + '：缺少针对高影响观测、改变分析样本的敏感性对照。'
    return label + '：缺少真实拟合、改变点估计设定的敏感性对照。'


PROTOCOL_MARKERS = ("ANALYSIS COMPLETE", "分析完成")
_BOOKKEEPING = ("completion_contract:",)


def qualify_protocol_markers(content, replacement, request_text=None):
    """Replace only literal completion markers used as claims; quoted or mentioned markers and other prose stay."""
    for start, end in reversed(_claim_spans(content, generic=False, request_text=request_text)):
        claim = content[start:end]
        for marker in PROTOCOL_MARKERS:
            claim = claim.replace(marker, replacement)
        content = str(content)[:start] + claim + content[end:]
    return content


def _plan_step_titles(check):
    return {'plan:step:' + step['step_id']: step['title']
            for step in (check.get('criteria_verification') or {}).get('missing_plan_steps', [])
            if step['reason'] == 'approved_output_definition_missing'}


def verification_view(check, *, claimed=False, evidence_changed=False):
    """What the person reads beneath a reply: the delivery check, kept apart from the reply itself.

    Internal bookkeeping (a plan or source contract the Workbench could not bind) is not shown as work the
    person still owes, unless the reply claims completion: an unverified claim always carries its reasons.
    """
    if not isinstance(check, dict) or check.get("status") not in {"requirements_met", "partial"}:
        return None
    missing = [code for code in check.get("missing") or ()
               if claimed or not str(code).startswith(_BOOKKEEPING)]
    if check["status"] == "partial" and not missing:
        return None
    view = {"status": "verified" if check["status"] == "requirements_met" else "unverified",
            "unverified": list(dict.fromkeys(_plan_step_titles(check).get(code) or _missing_label(code, "en")
                                            for code in missing)),
            "verified_results": int(check.get("verified_artifact_count") or 0)}
    if check.get("criteria_not_machine_checked"):
        view["criteria_not_checked"] = True
    if evidence_changed:
        view["evidence_changed"] = True
    return view


_BOUND_NAMES = {'primary': ('primary model', '主模型'), 'diagnostics': ('diagnostics', '诊断'),
                'sensitivity': ('sensitivity fits', '敏感性拟合'), 'report': ('report', '报告')}
_NEXT_STEPS = (
    ('method_choice:', 'Disclose the missing prior justification when interpreting the primary result.',
     '解释主结果时说明缺少事先记录的方法选择理由。'),
    ('completion_contract:', 'Save the analysis plan and bind its dataset source; existing results stay and nothing is refitted.',
     '保存分析计划并绑定数据来源；已有结果保留，不需要重算。'),
    (':model:', 'Fit the primary model, or choose among the fits already run.', '拟合主模型，或从已有拟合里选定一个。'),
    (':diagnostics:', 'Run the missing diagnostics on the primary model.', '对主模型补上缺少的诊断。'),
    (':sensitivity:', 'Fit a sensitivity specification that changes the point estimate.', '补一个会改变点估计的敏感性拟合。'),
    ('question:', 'Tie the answer to a result computed from this dataset.', '把回答对应到一个从这份数据算出来的结果。'),
    ('report:', 'Compose the report from the verified results.', '用已核验的结果生成报告。'),
    ('target:', 'Estimate the quantity you asked for with a method that identifies it, or tell me to report without it.',
     '用能识别该目标量的方法估计，或者告诉我不做这一项、直接汇报。'),
)


def partial_notice(result, language):
    """What is still missing and what happens next, in the reader's terms, after the answer itself.

    Internal instructions (next_step, sensitivity_options) reach the Agent through the
    completion tool and the recovery message; ids reach the reader as message sources.
    """
    zh = language == 'zh'
    if result.get('recovery_scope') == 'focused_evidence':
        if any(code.startswith('field_measurement_level:') for code in result['missing']):
            return ('字段证据还不足以判定所问变量的类型。' if zh else
                    'The available field evidence does not establish the requested variable type.')
        return ('尚未核实所问模型的数据来源、规格和拟合执行回执。' if zh else
                'The requested model lacks a verified match between its data source, specification and fit receipt.')
    if result['missing'] == ['question:requested_probability_change'] and result.get('probability_dictionary_conflict'):
        from .completion_dictionary import local_answer
        return local_answer(result, language)
    if (result['missing'] == ['question:requested_probability_change']
            and result.get('probability_change_clarification')):
        from .completion_probability import contrast_clarification
        intro = '**部分完成，还缺：**' if zh else '**Partially complete, still missing:**'
        return intro + '\n\n' + contrast_clarification(result['probability_change_clarification'], language)
    if result['missing'] == ['question:requested_probability_change'] and result.get('user_probability_definition'):
        from .completion_dictionary import local_answer
        return local_answer(result, language)
    definition_gaps = _plan_step_titles(result)
    missing = list(dict.fromkeys(definition_gaps.get(item) or _missing_label(item, language) for item in result['missing']))
    lines = ['**部分完成，还缺：**' if zh else '**Partially complete, still missing:**']
    lines += ['- ' + item for item in missing[:8]]
    if len(missing) > 8:
        lines.append(f'- 另有 {len(missing) - 8} 项' if zh else f'- {len(missing) - 8} more')
    have = [(zh and _BOUND_NAMES[key][1]) or _BOUND_NAMES[key][0] for key in _BOUND_NAMES
            if any(str(item).split(':')[-1] == key for item in result.get('bound_by_workbench') or ())]
    if have:
        lines += ['', ('已有：' + '、'.join(have) + '。') if zh else ('Already in place: ' + ', '.join(have) + '.')]
    if definition_gaps:
        lines += ['', ('请确认上述产物的计算规格（如比较哪些列和组）。确认后可核对已有结果。' if zh else
                       'Confirm the calculation for the listed output, including the columns or groups to compare. '
                       'Workbench can then check the existing result.')]
        return '\n'.join(lines)
    steps, later = head([(zh and text[2]) or text[1] for text in _NEXT_STEPS
                         if any(text[0] in code for code in result['missing'])], 2)
    steps = (steps + ([('然后补齐上面其余各项。' if zh else ' Then the rest above.')] if later else [])
             or ['补齐上面这些。' if zh else 'Fill the gaps above.'])
    close = '回复「继续」我就接着做；不需要的项告诉我，我按现有范围收尾。' if zh else (
        'Say "continue" and I will carry on; tell me if any of this is not needed and I will finish with what exists.')
    lines += ['', ('**下一步：**' if zh else '**Next:** ') + ''.join(steps) + (' ' if not zh else '') + close]
    return '\n'.join(lines)


_DIAGNOSTIC_TYPES = frozenset({'model_diagnostic', 'lmm_analysis_evidence', 'analysis_completion_evidence'})
#: Newest runs scanned for a source's products; each run lists at most 48.
DERIVE_RUN_LIMIT = 12


def _session_result_refs(project_root, session_id, *, command_ids=None):
    """What this conversation's completed operations produced, newest first; every ref is still verified."""
    from .operation_records import OperationRecordStore
    store = OperationRecordStore(Path(project_root) / 'workbench', create=False)
    rows = []
    for path in store.records_dir.glob('oprec_*.jsonl'):
        try:
            record = store.get(path.stem)
        except (OSError, ValueError, KeyError, TypeError):  # An unreadable record proves nothing.
            continue
        if (record.agent_session_id == session_id and record.status == 'completed'
                and (command_ids is None or record.command_id in command_ids)):
            rows.append(record)
    refs = {}
    for record in sorted(rows, key=lambda item: item.created_at, reverse=True):
        for item in record.outputs.get('post_estimation_results') or ():
            if isinstance(item, dict) and item.get('run_id') and item.get('artifact_id'):
                refs[(item['run_id'], item['artifact_id'])] = None
        for item in record.outputs.get('artifact_ids') or ():
            run, _, name = str(item).rpartition(':')
            run = run or record.target.get('run_id')
            if run and name:
                refs[(run, name)] = None
    return [{'run_id': run, 'artifact_id': name} for run, name in refs]


def _bind_question_results(project_root, contract, given, notes, products, session_id):
    """A focused question names no primary fit, so nothing here is a scientific choice.

    A result the Agent named stays the Agent's and is judged as it stands. With none named, what
    this conversation computed from this source answers "is this tied to a computed result"; it
    says nothing about the method or the number, which numeric grounding checks separately.
    """
    if not session_id or given.get('results'):
        return
    source = products.load(contract['source'])
    if source is None or source.sha256 != contract['source'].get('sha256'):
        return
    bound = []
    for ref in _session_result_refs(project_root, session_id):
        artifact = products.load(ref)
        if (computed_result(products, ref, artifact)
                and any(item.sha256 == source.sha256 for item in products.ancestors(ref))):
            bound.append(ref)
    if bound:
        given['results'], omitted = head(bound, 24)
        notes['bound_by_workbench'].append('results')
        if omitted:
            notes.setdefault('not_bound', {})['results'] = omitted


def derive_evidence(project_root, contract, evidence, *, _products=None, session_id=None):
    """Normalize the Agent's evidence and bind, from this source's own products, what it left out.

    In the paid v1.9.1 round (candidate-small-20261021) every Ask task stalled
    here although the fits and their diagnostics existed (panel estimate 0.514
    for a true 0.5): the gate needed exact run/artifact ids for one primary,
    its companion diagnostics, the alternative fits and a report composed after
    them, and the Agent wrote ids that did not exist, listed workflow artifacts
    and several fits as "models", or named a report collection as the report.

    The Agent keeps the scientific choices: the analysis families (the
    contract) and which eligible fit is primary. Of the eligible fits it names,
    the first is primary and the others are alternatives; with none named, a
    family with a single distinct specification binds it, while several stay
    the Agent's choice and are listed. Everything else follows from verified,
    source-bound products: references that do not resolve to the right kind
    are dropped (and named), the primary's own diagnostics are added, the other
    fits become alternatives when the Agent named none, and the newest report
    whose ancestry covers them is used, or a ready ``report.compose`` is given.
    ``evaluate`` then applies every check unchanged.
    """
    given = dict(evidence or {})
    notes = {'bound_by_workbench': [], 'dropped': [], 'primary_candidates': {}}
    if not contract:
        return given, notes
    products = _products if _products is not None else _Products(project_root)
    if contract.get('scope') == 'question':
        _bind_question_results(project_root, contract, given, notes, products, session_id)
        return given, notes
    source = products.load(contract['source'])
    if source is None or source.sha256 != contract['source'].get('sha256'):
        return given, notes

    def bound(ref):
        return any(a.sha256 == source.sha256 for a in products.ancestors(ref))

    def plain(ref):
        return {'run_id': ref['run_id'], 'artifact_id': ref['artifact_id']}

    def fitted_on_source(ref):
        artifact = products.load(ref)
        return artifact is not None and any(
            (data := products.load({'run_id': ref['run_id'], 'artifact_id': item})) is not None
            and data.artifact_type in _DATA_TYPES and data.sha256 == source.sha256 for item in artifact.inputs)

    runs, unsearched = _recent_runs(products)
    if unsearched:
        notes['older_runs_not_searched'] = unsearched
    models, diagnostics, reports, post_estimation = [], [], [], []
    for run in runs:
        for ref in completion_candidate_refs(products.runs / run):
            artifact = products.load(ref)
            if artifact is None:
                continue
            if artifact.artifact_type in _DIAGNOSTIC_TYPES:
                diagnostics.append(ref)
            elif artifact.artifact_type == 'post_estimation':
                post_estimation.append((ref, artifact))
            elif artifact.artifact_type == 'report':
                reports.append((ref, artifact))
            elif (model := products.model(ref, artifact)) is not None and bound(ref):
                models.append((ref, model))
    if contract['source']['run_id'] not in runs and (products.runs / contract['source']['run_id']).is_dir():
        reports += [(ref, artifact) for ref in completion_candidate_refs(products.runs / contract['source']['run_id'])
                    if (artifact := products.load(ref)) is not None and artifact.artifact_type == 'report']

    def usable_report(ref):
        artifact = products.load(ref)
        return (artifact is not None and artifact.artifact_type == 'report'
                and ((artifact.payload and artifact.payload.get('sections'))
                     or (artifact.suffix in {'.html', '.pdf', '.md'} and artifact.size_bytes > 0)))

    named = [plain(ref) for ref in given.get('models') or [] if isinstance(ref, dict)]
    eligible = {(ref['run_id'], ref['artifact_id']) for ref, _ in models}
    notes['dropped'] += [{'models': ref} for ref in named if (ref['run_id'], ref['artifact_id']) not in eligible]
    primaries, alternates = [], []
    for family in contract['playbooks']:
        family_models = [(ref, model) for ref, model in models if model.get('model_type') in playbook_types(family)
                         and unserved(products, ref, model) is None]
        family_keys = {(ref['run_id'], ref['artifact_id']) for ref, _ in family_models}
        chosen = [ref for ref in named if (ref['run_id'], ref['artifact_id']) in family_keys]
        if chosen:
            primaries.append(chosen[0])
            alternates += chosen[1:]
            continue
        # Re-running one specification gives the same point estimates: not a choice.
        distinct = {}
        for ref, model in family_models:
            distinct.setdefault(model.get('point_estimation_fingerprint') or (ref['run_id'], ref['artifact_id']), (ref, model))
        # A fit on data derived from the source (a refit without influential rows) is a
        # variant of the fit on the source itself, not a rival primary (offline replay of off3 leverage).
        on_source = [entry for entry in distinct.values() if fitted_on_source(entry[0])]
        if len(distinct) == 1 or len(on_source) == 1:
            primaries.append(plain((on_source if len(distinct) > 1 else list(distinct.values()))[0][0]))
            notes['bound_by_workbench'].append(f'{family}:primary')
        elif distinct:
            shown, unlisted = head(distinct.values(), 6)
            notes['primary_candidates'][family] = [
                {'run_id': ref['run_id'], 'artifact_id': ref['artifact_id'], 'model_type': model.get('model_type'),
                 'nobs': model.get('nobs'), **_listed_terms(model)}
                for ref, model in shown]
            if unlisted:
                notes.setdefault('primary_candidates_omitted', {})[family] = unlisted
    if not primaries:
        return {**given, 'models': named}, notes
    result = {'models': primaries, **({'results': given['results']} if 'results' in given else {})}
    primary_keys = {(ref['run_id'], ref['artifact_id']) for ref in primaries}
    given_alternates = [plain(ref) for ref in given.get('sensitivity') or [] if isinstance(ref, dict)
                        and (ref['run_id'], ref['artifact_id']) in eligible - primary_keys]
    notes['dropped'] += [{'sensitivity': ref} for ref in given.get('sensitivity') or []
                         if isinstance(ref, dict) and plain(ref) not in given_alternates]
    alternates += given_alternates
    if not alternates:
        alternates = [plain(ref) for ref, model in models if (ref['run_id'], ref['artifact_id']) not in primary_keys
                      and any(model.get('model_type') in playbook_types(f) for f in contract['playbooks'])]
        if alternates:
            notes['bound_by_workbench'].append('sensitivity')
    result['sensitivity'], omitted = head({(r['run_id'], r['artifact_id']): r for r in alternates}.values(), 24)
    if omitted:
        notes.setdefault('not_bound', {})['sensitivity'] = omitted
    if given_alternates:
        named_keys = primary_keys | {(r['run_id'], r['artifact_id']) for r in result['sensitivity']}
        main_models = [model for ref, model in models if plain(ref) in primaries]
        notes['unnamed_sample_fits'], unlisted = head([
            plain(ref) for ref, model in models if (ref['run_id'], ref['artifact_id']) not in named_keys
            and any(_same_specification(main, model) and model.get('analysis_sample_fingerprint')
                    and model['analysis_sample_fingerprint'] != main.get('analysis_sample_fingerprint')
                    for main in main_models)], 6)
        if unlisted:
            notes['unnamed_sample_fits_omitted'] = unlisted
    given_diagnostics = [plain(ref) for ref in given.get('diagnostics') or []
                         if isinstance(ref, dict) and products.load(ref) is not None]
    notes['dropped'] += [{'diagnostics': ref} for ref in given.get('diagnostics') or []
                         if isinstance(ref, dict) and plain(ref) not in given_diagnostics]
    # Native models require their exact companion. Another same-run result
    # cannot replace it; other models retain the existing diagnostic selection.
    own = []
    for primary in primaries:
        model = next(model for ref, model in models if plain(ref) == primary)
        companion = {'run_id': primary['run_id'], 'artifact_id': model['model_id'] + '.completion'}
        # outcome_family reads the fit's own check record; naming another diagnostic must not displace it
        # (428ee909 round, binary_logit.open.r1: diagnostics_logit_1 named, checks_logit_1 never bound).
        if OUTCOME_FAMILY in contract['playbooks'] and model.get('model_type') in playbook_types(OUTCOME_FAMILY):
            own += [checks_ref(primary, model)] if products.load(checks_ref(primary, model)) is not None else []
        if (companion in given_diagnostics if model.get('model_type') in NATIVE_COMPANIONS
                else any(ref['run_id'] == primary['run_id'] for ref in given_diagnostics)):
            continue
        if companion in [plain(ref) for ref in diagnostics]:
            own.append(companion)
        else:
            own += [plain(ref) for ref in diagnostics if ref['run_id'] == primary['run_id']
                    and (products.diagnostic(ref, products.load(ref)) or {}).get('model_id') == model['model_id']]
    # An IV primary's AR set: the gate accepts exactly one verified result for the
    # model, and re-running the same request is not a choice, so the newest is
    # used and any others are left out (paid fix3 round: two identical AR runs,
    # stored as post_estimation, were never bound and the task could not finish).
    ar_refs = set()
    for primary in primaries:
        model = next(model for ref, model in models if plain(ref) == primary)
        if model.get('model_type') not in PLAYBOOKS['iv']:
            continue
        matches = [plain(ref) for ref, artifact in post_estimation
                   if verified_iv_ar(products, primary, model, ref, artifact) is not None]
        if matches:
            newest_run = matches[0]['run_id']  # runs are scanned newest first
            chosen = [ref for ref in matches if ref['run_id'] == newest_run][-1]
            ar_refs.update((ref['run_id'], ref['artifact_id']) for ref in matches)
            own.append(chosen)
            ar_refs.discard((chosen['run_id'], chosen['artifact_id']))
    given_diagnostics = [ref for ref in given_diagnostics if (ref['run_id'], ref['artifact_id']) not in ar_refs]
    result['diagnostics'], omitted = head(
        {(r['run_id'], r['artifact_id']): r for r in given_diagnostics + own}.values(), 24)
    if omitted:
        notes.setdefault('not_bound', {})['diagnostics'] = omitted
    if own:
        notes['bound_by_workbench'].append('diagnostics')
    report = given.get('report')
    selected_refs = [ref for key in ('models', 'diagnostics', 'sensitivity', 'results') for ref in result.get(key, [])]
    selected = [products.load(ref) for ref in selected_refs]

    def uncovered(ref):
        return report_missing_sources(products, ref, selected_refs)

    # A named report counts only if it covers the selected results; otherwise it is returned
    # with what it lacks and the ready-made compose_report below. Accepting any usable report
    # left a weaker model with 'report:result_sources' and no way to learn which results were
    # missing (free-route no-thinking round, iv_weak, 2026-10-22: 8 nudges).
    lacking = uncovered(report) if isinstance(report, dict) and usable_report(report) else None
    if lacking == []:
        result['report'] = plain(report)
    else:
        if report is not None:
            shown, unlisted = head(lacking or [], 12)
            notes['dropped'].append({'report': report, **({'does_not_cover': shown} if shown else {}),
                                     **({'does_not_cover_omitted': unlisted} if unlisted else {})})
        for ref, artifact in reports:
            if usable_report(ref) and bound(ref) and not uncovered(ref):
                result['report'] = plain(ref)
                notes['bound_by_workbench'].append('report')
                break
        else:
            result_refs, omitted = head(
                [{**ref, 'role': 'primary'} for ref in result['models']]
                + [{**ref, 'role': 'diagnostic'} for ref in result['diagnostics']]
                + [{**ref, 'role': 'sensitivity'} for ref in result['sensitivity']]
                + [{**ref, 'role': 'diagnostic'} for ref in result.get('results', [])], 24)
            notes['compose_report'] = {'operation_id': 'report.compose', 'spec': {'result_refs': result_refs},
                                       **({'result_refs_omitted': omitted} if omitted else {})}
    return result, notes

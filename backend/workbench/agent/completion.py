"""Versioned, source-bound delivery requirements, not a statistical oracle.

Only registered products count. Step labels, model prose and a tool's success
receipt cannot replace a fitted model, diagnostics or an actual comparison.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from collections.abc import Mapping
from functools import partial
from pathlib import Path

from ..canonical import sha256_canonical
from .bounds import head, listed
from ..services import research_history
from ..services.calculation_outcome import WITHOUT_ESTIMATE, result_calculation
from ..services.server_run_artifacts import VerifiedCompletionArtifact
from ..services.workflow import recorded_step_spec
from ..services.model_evidence import ModelEvidence, NATIVE_COMPANIONS, finite_number as _number
from ..services import model_evidence
from .completion_sensitivity import INFLUENCE_DISCLOSURE, INFLUENCE_NEXT_STEP, LEAVE_OUT_KEEPS_FLAGGED_STEP, MAX_OPTIONS, SENSITIVITY_NEXT_STEP, influence_comparison, specification_options
from .completion_profiles import iv_ar_wrapper, native_diagnostics, native_findings, verified_iv_ar, with_iv_ar
from .completion_targets import (TARGET_SCHEMA, TARGETS_SCHEMA, computed_result, contract_targets, matches_target,
                                 requested_outcomes, requested_targets, requested_targets_unbound)
from .completion_outcome import NOT_SERVED, OUTCOME_FAMILY, checks_hold, checks_ref, comparison_step, not_served_step, outcome_family_types, same_outcome_families, unserved
from .completion_present import DIAGNOSTIC_CONTENT, REPORT_COVERAGE_STEP, closest_report, composed, present_label, report_lacks, same_estimation
from ..contracts.common import artifact_ref_schema
from .plan_criteria import REQUIREMENTS_SCHEMA, PROOFS_SCHEMA

source_receipt = research_history.source_receipt
_DATA_TYPES = research_history.DATASET_ARTIFACT_TYPES

VERSION = 'analysis-completion/v1'
PLAYBOOKS = {
    'ols': ('ols', 'ols_robust', 'ols_clustered', 'ols_hac', 'wls'),
    'survival': ('survival_cox',),
    'panel': ('panel_ols',),
    'did': ('did', 'did_twfe', 'twfe_did', 'cs_did', 'sa_did'),
    'iv': ('iv_2sls',),
    'time_series': ('time_series', 'arima', 'sarima', 'var', 'vecm'),
    'lmm': ('linear_mixed_effects',),
    'garch': ('time_series.arma_garch',),
}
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


_REF = artifact_ref_schema()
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
AGENT_CONTRACT_SCHEMA = {**CONTRACT_SCHEMA, 'properties': {**CONTRACT_SCHEMA['properties'], 'source': {
    **CONTRACT_SCHEMA['properties']['source'], 'required': ['run_id', 'artifact_id'],
    'description': 'run_id and artifact_id of the registered dataset, or its dataset node_id as artifact_id; '
                   'the Workbench binds its sha256.'}}}
# A source may carry the sha256 the Agent read before; the Workbench returns the verified one.
INSPECT_SCHEMA = {"type": "object", "properties": {"source": {**_REF, "properties": {
    **_REF["properties"], "sha256": {"type": "string", "maxLength": 128}}}}, "additionalProperties": False}
EVIDENCE_SCHEMA = {'type': 'object', 'properties': {
    'requirements': PROOFS_SCHEMA,
    **{key: {'type': 'array', 'maxItems': 24, 'items': _REF} for key in ('models', 'diagnostics', 'sensitivity', 'results')},
    'report': _REF}, 'additionalProperties': False}
AGENT_EVIDENCE_SCHEMA = {**EVIDENCE_SCHEMA, 'properties': {**EVIDENCE_SCHEMA['properties'], 'report': {'oneOf': [
    _REF, {'type': 'array', 'minItems': 1, 'maxItems': 1, 'items': _REF}]}}}


def single_report(evidence):
    """Evidence with a report written as a list of one, as the object the plan keeps."""
    report = evidence.get('report') if isinstance(evidence, dict) else None
    if isinstance(report, list) and len(report) == 1:
        return {**evidence, 'report': report[0]}
    return evidence


def _test(value):
    """A computed diagnostic, rather than an unavailable/empty placeholder."""
    return (isinstance(value, dict) and not value.get('error')
            and value.get('status') not in {'failed', 'unavailable', 'not_applicable'}
            and ('p_value' not in value or (_number(value['p_value']) and 0 <= value['p_value'] <= 1))
            and any(_number(value.get(key)) for key in ('p_value', 'statistic', 'max', 'first_stage_f')))


def _unserved_fit(products, bound):
    """The newest source-bound fit whose family does not serve its outcome, with its check evidence.

    binary_logit.open.r3 (7821c4c7): no outcome fit existed, the repair asked to "bind an eligible
    primary" with no candidates, and the imported OLS that model.rerun could refit with Logit went unnamed."""
    runs, unsearched = _recent_runs(products)
    for run in runs:
        for ref in products.candidate_refs(run):
            artifact = products.load(ref)
            model = products.model(ref, artifact) if artifact is not None else None
            if model is not None and bound(ref) and (evidence := unserved(products, ref, model)) is not None:
                return (ref, model, evidence), 0
    return None, unsearched


def _listed_terms(model):
    """Up to eight of a candidate's coefficient names, and how many more it has."""
    terms, more = head(model.get('coefficients') or {}, 8)
    return {'terms': terms, **({'terms_omitted': more} if more else {})}


def _recent_runs(products):
    """The newest DERIVE_RUN_LIMIT run names, newest first, and how many older runs are not searched."""
    return products.recent_runs(DERIVE_RUN_LIMIT)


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



class CompletionReview(ModelEvidence):
    """One bounded verification pass, shared by source and dependency checks."""

    def __init__(self, project_root):
        super().__init__(project_root)
        self._bindings = {}

    def verified_source(self, contract):
        ref = contract.get('source') if isinstance(contract, dict) else None
        value = self.load(ref)
        if value is not None and value.artifact_type in _DATA_TYPES and value.sha256 == ref.get('sha256'):
            return value

    def bound(self, source, ref, *, exact=None):
        """Share source membership within this review. Every decision still rechecks file generations."""
        if source is None or not isinstance(ref, dict):
            return False
        key = ref.get('run_id'), ref.get('artifact_id')
        if not all(isinstance(item, str) for item in key) or self.cache.get(key) is None:
            return False
        proof = key, source.sha256
        if proof not in self._bindings:
            self._bindings[proof] = {owner for owner, value in self.ancestor_entries(ref).items()
                                     if value.sha256 == source.sha256}
        owners = self._bindings[proof]
        return bool(owners) and not self.changed_runs and (exact is None or (
            exact['sha256'] == source.sha256 and (exact['run_id'], exact['artifact_id']) in owners))

    def validate_evidence(self, contract, evidence):
        """Check concrete answer bindings; pending delivery refs stay gate-owned."""
        source = self.verified_source(contract)
        if source is None:
            raise CompletionEvidenceError('Completion evidence needs a verified completion source first.')
        if not isinstance(evidence, dict):
            raise CompletionEvidenceError('Completion evidence must be an object of registered references.')
        errors, corrections = _evidence_binding_errors(self, source, evidence)
        if not self.recheck_products():
            raise CompletionEvidenceError("The evidence changed during review. Inspect the registered source again.")
        if errors:
            shown_corrections, more_corrections = head(corrections, 8)
            aliases = any(isinstance(ref, dict) and str(ref.get('artifact_id', '')).startswith('model_results:')
                          for slot in ('models', 'diagnostics', 'sensitivity', 'results')
                          for ref in (evidence.get(slot) if isinstance(evidence.get(slot), list) else ()))
            raise CompletionEvidenceError(listed(errors, 4, separator='; ') + '.'
                + (' Numeric result_ref aliases are not artifact_id values.' if aliases else '')
                + (' Send each replacement_ref in evidence_corrections in place of its rejected_ref,'
                   ' without rerunning or weakening completion.' if shown_corrections else
                   ' Copy the {run_id, artifact_id} pairs inspect_completed_operations lists as completion_refs,'
                   ' without rerunning or weakening completion.')
                + (f' {more_corrections} further corrections are not listed; fix these and check again.'
                   if more_corrections else ''),
                corrections=shown_corrections)
        return evidence


_model = model_evidence.fitted_model
_Products = CompletionReview


class CompletionEvidenceError(ValueError):
    def __init__(self, message, *, corrections=()):
        super().__init__(message)
        self.code = 'COMPLETION_EVIDENCE_UNRESOLVED'
        self.corrections = list(corrections)


def _verified_binding(products, source, slot, ref, artifact):
    if source is None or artifact is None:
        return False
    if slot == 'results':
        return computed_result(products, ref, artifact) and products.bound(source, ref)
    return slot == 'models' and products.bound(source, ref) and products.model(ref, artifact) is not None


def report_missing_sources(products, report_ref, selected_refs):
    """Shared provenance coverage for playbooks and approved report requirements."""
    digests = {item.sha256 for item in products.ancestors(report_ref)}
    return [ref for ref in selected_refs if (value := products.load(ref)) is None or value.sha256 not in digests]


def _usable_report(artifact):
    return (artifact is not None and artifact.artifact_type == 'report'
            and ((artifact.payload and artifact.payload.get('sections'))
                 or (artifact.suffix in {'.html', '.pdf', '.md'} and artifact.size_bytes > 0)))


def _registered_alias_replacement(products, source, ref):
    """Suggest a unique verified model identity; never rewrite submitted refs."""
    if not isinstance(ref, dict) or not isinstance(ref.get('run_id'), str):
        return None
    alias = ref.get('artifact_id')
    if not isinstance(alias, str) or not alias.startswith('model_results:'):
        return None
    model_id = alias[len('model_results:'):]
    registered = products.model_registration(ref['run_id'], model_id)
    if registered is None:
        return None
    candidate = {'run_id': registered['run_id'], 'artifact_id': registered['artifact_id']}
    artifact = products.load(candidate)
    model = products.model(candidate, artifact)
    return (candidate if model is not None and model.get('model_id') == model_id
            and products.bound(source, candidate) else None)


_RUN_SCAN = 64


def _registered_run_replacement(products, source, slot, ref, search):
    owner = search.owners.get(ref['artifact_id']) if search else None
    if not owner or owner == ref['run_id']:
        return None
    candidate = {'run_id': owner, 'artifact_id': ref['artifact_id']}
    return candidate if _verified_binding(products, source, slot, candidate, products.load(candidate)) else None


def _evidence_binding_errors(products, source, evidence):
    errors, missing = [], []
    for slot in ('models', 'diagnostics', 'sensitivity', 'results', 'report'):
        values = evidence.get(slot, [])
        values = [values] if slot == 'report' and values else values
        if not isinstance(values, list):
            errors.append(f'{slot}: references must be a list')
            continue
        for index, ref in enumerate(values):
            numeric_alias = (isinstance(ref, dict) and isinstance(ref.get('artifact_id'), str)
                             and ref['artifact_id'].startswith('model_results:'))
            if slot not in ('models', 'results') and not numeric_alias:
                continue
            artifact = products.load(ref)
            if not numeric_alias and _verified_binding(products, source, slot, ref, artifact):
                continue
            field = f'{slot}[{index}]'
            errors.append(field + ': no verified source-bound registered artifact')
            if (slot == 'results' and iv_ar_wrapper(artifact) is not None
                    and products.bound(source, ref)):
                errors.append('This iv.ar_confidence artifact belongs in completion_evidence.diagnostics: '
                    + json.dumps(ref, ensure_ascii=False)
                    + '. Nothing was saved or moved; this role hint does not certify its model, source or AR proof')
            if (slot in ('models', 'results') and isinstance(ref, dict) and (numeric_alias or artifact is None)
                    and isinstance(ref.get('run_id'), str) and ref['run_id'] and Path(ref['run_id']).name == ref['run_id']
                    and not ref['run_id'].startswith('.') and isinstance(ref.get('artifact_id'), str)):
                missing.append((field, slot, ref, numeric_alias))
    if not missing:
        return errors, []
    keys = {ref['artifact_id'] for _, _, ref, alias in missing if not alias}
    search = products.unique_json_owners(keys, limit=_RUN_SCAN)
    corrections = []
    for field, slot, ref, alias in missing:
        replacement = (_registered_alias_replacement(products, source, ref) if alias else
                       _registered_run_replacement(products, source, slot, ref, search))
        if replacement is not None:
            corrections.append({'field': field, 'rejected_ref': dict(ref), 'replacement_ref': replacement})
    if (search and not search.current()) or products.changed_runs:
        corrections.clear()
    return errors, corrections


def validate_completion_evidence(project_root, contract, evidence):
    return CompletionReview(project_root).validate_evidence(contract, evidence)


@dataclass(slots=True)
class _PlaybookReview:
    products: _Products
    source: VerifiedCompletionArtifact | None
    project_root: Path
    groups: dict
    missing: list
    suggest: bool
    options: bool
    repairs: list = field(default_factory=list)
    sensitivity_options: list = field(default_factory=list)
    disclosures: list = field(default_factory=list)
    not_served: dict = field(default_factory=dict)
    present: dict = field(default_factory=dict)

    def bound(self, ref):
        return self.products.bound(self.source, ref)

    def models(self, group, names):
        for ref, artifact in self.groups[group]:
            model = self.products.model(ref, artifact)
            if model is not None and model.get('model_type') in names and self.bound(ref):
                yield ref, model

    def primary(self, family, names):
        products = self.products
        matches = []
        for ref, model in self.models('models', names):
            reason = unserved(products, ref, model)
            if reason is None:
                matches.append((ref, model))
            elif NOT_SERVED not in self.missing:
                self.missing.append(NOT_SERVED)
                self.not_served.update(reason)
        if len(matches) != 1:
            self.missing.append(f'{family}:model:{MODEL_NAMES[family]}')
            if self.suggest:
                refit, unsearched = (_unserved_fit(products, self.bound)
                                     if family == OUTCOME_FAMILY and not matches else (None, 0))
                self.repairs.append({'family': family, 'reason': 'ambiguous_primary' if matches else 'no_eligible_primary',
                    'candidates': [ref for ref, _ in matches],
                    **({'older_runs_not_searched': unsearched} if unsearched else {}),
                    **({'refit': {'operation_id': 'model.rerun', 'owner_run_id': refit[0]['run_id'],
                                  'op_node_id': f"model:{refit[1]['model_id']}"}} if refit else {}),
                    'action': not_served_step(refit[2]) if refit else 'Bind exactly one eligible source-bound primary model. Use the fixed specification and research question, never significance, to choose; put other fitted specifications in sensitivity. Summary artifacts are not model results.'})
            return None, None
        return matches[0]

    def diagnostics(self, family, main_ref, main):
        products = self.products
        bound = [(ref, item) for ref, item in self.groups['diagnostics'] if main_ref and item and self.bound(ref)]
        if main_ref:
            bound.extend((ref, original) for ref, item in self.groups["diagnostics"]
                         if item is None and (original := products.original_diagnostic(ref, self.source)) is not None)
        diagnostic_values = [value for ref, artifact in bound
                             if artifact.artifact_type in {'model_diagnostic', 'lmm_analysis_evidence', 'analysis_completion_evidence', 'p7_analysis', 'workflow_capability_result', 'model_result',
                                                                                     *(('model_checks',) if family == OUTCOME_FAMILY else ())}
                             and ref['run_id'] == main_ref['run_id']
                             and (value := products.diagnostic(ref, artifact)) and value.get('model_id') == main.get('model_id')
                             and (family != 'lmm' or artifact.artifact_type == 'lmm_analysis_evidence')
                             and (main.get('model_type') not in NATIVE_COMPANIONS
                                  or ref['artifact_id'] == main['model_id'] + '.completion')]
        if family == 'iv' and main_ref:
            diagnostic_values = with_iv_ar(products, main_ref, main, diagnostic_values, bound)
            if (self.suggest or self.options) and any(((v.get('diagnostics') or {}).get('iv', {}).get('weak_instruments') or {}).get('anderson_rubin_95', {}).get('kind') == 'not_computed' for v in diagnostic_values):
                self.repairs.append({'family': 'iv', 'reason': 'ar_not_requested',
                    'operation': {'operation_id': 'iv.ar_confidence',
                                  'spec': {'model_run_id': main_ref['run_id'], 'model_ref': main['model_id']}},
                    'action': 'Explicitly propose this fixed-model AR operation under the original permissions; do not change its specification or covariance. Include the resulting evidence in diagnostics and in a newly composed report.'})
        if not _diagnostics(family, diagnostic_values):
            reason = 'computed_and_model_bound' if family in {'ols', 'lmm', 'survival', 'iv', 'panel', 'did', OUTCOME_FAMILY} else 'native_profile_unverified'
            self.missing.append(f'{family}:diagnostics:{reason}')
            if diagnostic_values:
                self.present[self.missing[-1]] = {'state': 'record_incomplete'}
            if family != OUTCOME_FAMILY and main_ref:
                named = [ref['artifact_id'] for ref, _ in bound]
                self.repairs.append({'family': family, 'reason': 'diagnostics_not_computed_on_primary',
                    'action': f"No bound diagnostic holds {DIAGNOSTIC_CONTENT[family][0]} "
                              f"computed on the primary model {main.get('model_id')} of run {main_ref['run_id']}"
                              + (f" (bound: {', '.join(named)})" if named else '') + ". Propose them on that model, "
                              "bind their artifacts in completion_evidence.diagnostics, then compose the report."})
            elif self.suggest and family == OUTCOME_FAMILY and main_ref:
                record = checks_ref(main_ref, main)
                named = any({'run_id': r['run_id'], 'artifact_id': r['artifact_id']} == record for r, _ in self.groups['diagnostics'])
                if products.load(record) is None or named:
                    self.repairs.append({'family': family, 'reason': 'fit_checks_do_not_hold', 'diagnostics': [record],
                        'action': f"The primary fit's check record {record['artifact_id']} is absent or reports a failing "
                                  "check. Report that limitation to the user; do not refit or drop the check."})
                else:
                    self.repairs.append({'family': family, 'reason': 'fit_checks_not_bound', 'diagnostics': [record],
                        'action': f"Bind {record['artifact_id']} of run {record['run_id']}, the primary fit's own check "
                                  "record, in diagnostics: it is what this requirement reads."})
        self.missing.extend(native_findings(family, diagnostic_values))
        return diagnostic_values

    def sensitivity(self, family, names, main_ref, main, diagnostic_values):
        compared = (set(names) | set(same_outcome_families(main.get('model_type')))
                    if family == OUTCOME_FAMILY and main else names)
        fits = list(self.models('sensitivity', compared)) if main else []
        comparisons = [(ref, other) for ref, other in fits if _different_estimation(main, other)]
        if not comparisons:
            self.missing.append(f'{family}:sensitivity:distinct_point_estimation')
            if repeated := same_estimation(main or {}, [other for _, other in fits]):
                self.present[self.missing[-1]] = repeated
        influential = [v['cooks_distance'] for v in diagnostic_values if (v.get('cooks_distance') or {}).get('n_high', 0) > 0]
        influence_missing = False
        offered = []
        if family == 'ols' and influential:
            sample = main.get('analysis_sample_fingerprint')
            threshold = influential[0].get('threshold')
            leave_outs = [(ref, alternate) for ref, alternate in comparisons
                          if _same_specification(main, alternate)
                          and alternate.get('analysis_sample_fingerprint')
                          and alternate['analysis_sample_fingerprint'] != sample]
            partial, needs_refit, option = influence_comparison(self.project_root, main_ref, main, threshold, leave_outs)
            if partial and self.suggest:
                self.repairs.append({'family': family, 'reason': 'leave_out_keeps_flagged_rows', 'sensitivity': partial[:4],
                                **({'sensitivity_omitted': len(partial) - 4} if len(partial) > 4 else {}),
                                'action': LEAVE_OUT_KEEPS_FLAGGED_STEP})
            if needs_refit:
                if option and 'unavailable' in option:
                    # The data rules the refit out: the report states why instead of the gate looping.
                    self.disclosures.append({'requirement': 'ols:sensitivity:influence_sample_comparison',
                                        'reason': option['unavailable'], 'action': INFLUENCE_DISCLOSURE})
                else:
                    self.missing.append('ols:sensitivity:influence_sample_comparison')
                    if partial:
                        self.present[self.missing[-1]] = {'state': 'keeps_flagged'}
                    influence_missing = True
                    offered = [option]
        if (self.suggest or self.options) and main_ref and (influence_missing or not comparisons):
            if not comparisons:
                offered += specification_options(self.project_root, main_ref, main)
            self.sensitivity_options.extend(option for option in offered if option)
            if self.suggest:
                action = (INFLUENCE_NEXT_STEP if influence_missing else comparison_step(main.get('model_type'))
                          if family == OUTCOME_FAMILY else SENSITIVITY_NEXT_STEP)
                self.repairs.append({'family': family, 'reason': 'no_distinct_sensitivity_fit', 'action': action})


def method_refusal_step(refusal):
    """What remains when the selected result is a method's own refusal: no repair of the reference can change it."""
    offered = ', '.join(refusal.get('alternatives') or ())
    return (f"The selected result is a refusal, not an estimate: {refusal.get('reason', '')} "
            + (f'Methods that take these inputs: {offered}. Run one if it answers the question; otherwise say '
               if offered else 'Say ')
            + 'that this method gave no result and why. Do not run the same request again.')


def _question_result(products, source, evidence, results, missing, targets, unbound, advise):
    if not results or any(not _verified_binding(products, source, 'results', ref, artifact) for ref, artifact in results):
        missing.append('question:computed_source_bound_result')
    refused = [found for ref, artifact in results
               if (model := products.model(ref, artifact)) is not None and (found := unserved(products, ref, model))]
    result = {'scope': 'question'}
    if refused:
        missing.append(NOT_SERVED)
        result['outcome_not_served'] = refused[0]
    without = [found for _, artifact in results if artifact is not None and artifact.payload
               and (found := result_calculation(artifact.payload.get('result')))['state'] in WITHOUT_ESTIMATE]
    if without and advise:
        result['next_step'] = method_refusal_step(without[0])
    elif missing and advise:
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
                if refs else 'Copy the completion_refs inspect_completed_operations lists into '
                'update_plan completion_evidence.results. The submitted result is unverified; do not invent IDs, '
                'claim completion, or rerun merely to create plan history.')
    return {**_result(missing, products, targets=targets, unbound=unbound), **result}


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
    source = products.verified_source(contract)
    if source is None:
        missing.append('source:changed_or_unavailable')
    groups = {key: [(ref, products.load(ref)) for ref in evidence.get(key, [])]
              for key in ('models', 'diagnostics', 'sensitivity', 'results')}
    results = groups['results']

    targets = contract_targets(contract)
    unbound = targets
    if source is not None and (target_source is None or contract['source'] == target_source):
        for ref, value in results:
            if not unbound:
                break
            if value is not None and products.bound(source, ref, exact=target_source):
                request = partial(recorded_step_spec, products.runs.parent, ref, value)
                unbound = [target for target in unbound
                           if not matches_target(target, value, source.sha256, request=request)]
    if unbound:
        missing.append('target:computed_estimand_not_bound')
    if contract.get('scope') == 'question':
        return _question_result(products, source, evidence, results, missing, targets, unbound, suggest or options)
    review = _PlaybookReview(products, source, project_root, groups, missing, suggest, options)
    for family in contract['playbooks']:
        names = playbook_types(family)
        main_ref, main = review.primary(family, names)
        if main_ref is not None and _selected_primaries is not None and main_ref not in _selected_primaries:
            _selected_primaries.append(main_ref)
        diagnostics = review.diagnostics(family, main_ref, main)
        review.sensitivity(family, names, main_ref, main, diagnostics)
    report_ref = evidence.get('report')
    assembled_report = None
    report = products.load(report_ref)
    required = [contract['source'], *(ref for rows in groups.values() for ref, _ in rows)]
    if not _usable_report(report):
        missing.append('report:registered_nonempty')
        if suggest:
            review.repairs.append({'reason': 'unregistered_or_empty_report',
                'action': 'Use an exact registered report reference from the catalog or completed-operation receipt, including its actual format suffix. Never invent or append an ID. Compose a report if no verified report covers the required results.'})
    elif source is None or (lacking := report_missing_sources(products, report_ref, required)):
        missing.append('report:result_sources')
        if source is not None:
            review.present[missing[-1]] = report_lacks(contract, evidence, lacking)
        if suggest:
            review.repairs.append({'reason': 'report_does_not_cover_selected_evidence',
                'action': REPORT_COVERAGE_STEP})
    else:
        assembled_report = {'run_id': report_ref['run_id'], 'artifact_id': report_ref['artifact_id'],
                            'sha256': report.sha256}
    catalog = _evidence_catalog(products, source, contract, evidence, review.bound, required) if suggest else None
    result = _result(missing, products, targets=targets, unbound=unbound)
    if assembled_report is not None:
        result['assembled_report'] = assembled_report
    if suggest:
        result['evidence_catalog'] = catalog
    if suggest or review.repairs:
        result['repair_steps'] = review.repairs
    if review.sensitivity_options:
        result['sensitivity_options'], options_omitted = head(review.sensitivity_options, MAX_OPTIONS)
        if options_omitted:
            result['sensitivity_options_omitted'] = options_omitted
    if review.disclosures:
        result['disclosures'] = review.disclosures
    if review.not_served:
        result['outcome_not_served'] = review.not_served
    if review.present:
        result['present'] = review.present
    return result


def _evidence_catalog(products, source, contract, evidence, bound, required):
    """Explicit inspection only: exact verified references, no automatic selection."""
    catalog = {'models': [], 'reports': [], 'run_limit': 4, 'references_per_run_limit': 48,
               'model_limit': 8, 'report_limit': 4, 'omitted_model_count': 0, 'omitted_report_count': 0}
    if source is None:
        return catalog
    refs = [*required, *([evidence['report']] if evidence.get('report') else [])]
    runs = list(dict.fromkeys(ref['run_id'] for ref in refs))
    catalog['omitted_run_count'] = max(0, len(runs) - 4)
    candidates = [(ref, products.load(ref)) for run in runs[:4] for ref in products.candidate_refs(run)]
    candidates = [(ref, a) for ref, a in candidates if a is not None and (a.artifact_type == 'report' or bound(ref))]
    for ref, artifact in candidates:
        model = products.model(ref, artifact)
        if model is not None:
            for family in contract['playbooks']:
                if model.get('model_type') not in playbook_types(family) or unserved(products, ref, model) is not None:
                    continue
                diagnostics = [(dref, value) for dref, diagnostic in candidates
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
        elif _usable_report(artifact):
            missing = report_missing_sources(products, ref, required)
            if contract['source'] in missing:
                continue
            if len(catalog['reports']) < 4:
                catalog['reports'].append({'ref': ref, 'covers_submitted_evidence': not missing})
            else:
                catalog['omitted_report_count'] += 1
    return catalog


def _result(missing, products, *, targets=(), unbound=()):
    products.recheck_products()
    verified = [{'run_id': run, 'artifact_id': key, 'sha256': value.sha256}
                for (run, key), value in products.cache.items() if value is not None]
    if products.changed_runs and 'source:changed_or_unavailable' not in missing:
        missing = [*missing, 'source:changed_or_unavailable']
    live = {run: value for run, value in products.verified_lineage.items() if run not in products.changed_runs}
    lineage = list(live.values())
    named = ({'target': targets[0]} if len(targets) == 1 else {'targets': list(targets)} if targets else {})
    if unbound and len(targets) > 1:
        named['unbound_targets'] = list(unbound)
    return {**named, 'version': VERSION, 'status': 'partial' if missing else 'requirements_met',
            'missing': missing, 'scientific_validity': 'not_certified', 'verified_artifacts': verified[:8],
            'verified_artifact_count': len(verified), 'omitted_verified_artifacts': max(0, len(verified) - 8),
            'verified_lineage': lineage[:8], 'verified_lineage_count': len(lineage),
            'verified_manifest_sha256': sha256_canonical({'artifacts': verified, 'lineage': live}),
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


_CLAUSE_END = r'(?=\s*(?:[，,。.；;：:！!？?、]|$))'
_HELD = re.compile(
    r'(?:不要|别|勿|暂不|暂时不|先不|不必|无需|不用|不)(?:急着|马上|立即|立刻|现在|先)?(?:执行|运行|跑)'
    r'(?:它|任何|这个|该)?(?:计划|模型|分析|操作|步骤)?' + _CLAUSE_END
    + r"|\b(?:do\s+not|don['’]t|without)\s+(?:actually\s+)?(?:run(?:ning)?|execut(?:e|ing))"
    r'(?:\s+(?:it|them|anything|the\s+(?:plan|model|analysis|steps?)))?(?:\s+(?:yet|now))?' + _CLAUSE_END, re.I)
_PLAN_ONLY = re.compile(
    r'\b(?:only|just)\s+(?:save|write|draft|make|create|prepare)\b[^.;,!?]{0,60}\bplan' + _CLAUSE_END
    + r'|(?:只|仅)(?:需要?|要)?(?:帮我|给我)?(?:保?存|写|做|列|拟|制定|生成)[成为出好]?(?:一?[个份])?(?:分析)?计划' + _CLAUSE_END, re.I)
_PLAN_FIRST = re.compile(r'先(?:帮我|给我)?(?:保?存|写|做|列|拟|制定|生成)[成为出好]?(?:一?[个份])?(?:分析)?计划' + _CLAUSE_END)
_AS_PLAN = re.compile(r'(?:存|写|做|列)[成为](?:一?[个份])?(?:分析)?计划' + _CLAUSE_END
                      + r'|\bsave\b[^.;,!?]{0,60}\bas\s+an?\s+(?:analysis\s+)?plan\b', re.I)
_NOT_WANTED = re.compile(r"(?:不要|不用|不必|无需|(?:^|[\s，,。；;请先你])(?:别|勿)|\b(?:do\s+not|don['’]t|never)\b)"
                         r"[^，,。.；;！!？?]{0,40}$", re.I)
_THEN_RUN = re.compile(r'执行|运行|跑|完成|做完|拟合|估计|报告|\b(?:run|execute|fit|estimate|complete|finish|report)\b', re.I)


def holds_execution(request_text):
    """The person asked for a plan and for nothing to be run."""
    text = _QUOTED.sub('', request_text or '')
    first = _PLAN_FIRST.search(text)
    return bool(_HELD.search(text) or _PLAN_ONLY.search(text) or first and not _THEN_RUN.search(text, first.end())
                or _AS_PLAN.search(text) and not _THEN_RUN.search(text))


_KEEP = r'(?:保?存|写|记|做|列|拟|起草|制定|生成|形成|归|放|加|添|留|整理|准备)'
_PLAN_NAMED = r'(?:计划|方案)(?:草稿|草案)?(?:里|中)?(?=\s*(?:保存|存|留|记|给我|[，,。.；;：:！!？?、]|$))'
_INTO_PLAN = re.compile(
    _KEEP + r'[^，,。.；;！!？?的]{0,8}[成为进入到][^，,。.；;！!？?的]{0,6}' + _PLAN_NAMED
    + r'|\b(?:save|store|keep|record|write|put|turn|add|draft|file)\b[^.;,!?]{0,60}\b(?:as|into|in|to)\s+'
    r'(?:(?:an?|the|my|our|one)\s+)?(?:\w+\s+){0,2}plan(?![\w-])', re.I)
_PLAN_MADE = re.compile(
    r'(?:' + _KEEP + r'|只要)[^，,。.；;！!？?的]{0,8}' + _PLAN_NAMED
    + r'|\b(?:save|write|draft|make|create|prepare|sketch|outline)\b[^.;,!?]{0,40}\bplan(?![\w-])', re.I)
_WAITS = re.compile(
    r'(?:不|别|勿)(?:要|用|必|急着|着急)?(?:先|现在|马上|立即)?(?:执行|运行|跑|估计|拟合|动)|等我|待我|过目'
    r'|我(?:明天|之后|稍后|晚点|回头)?(?:再)?(?:看|确认|批准|审)'
    r"|\b(?:do\s+not|don['’]t|without|before|until)\b[^.;!?]{0,30}\b(?:run|execut|fit|estimat|approv|review)\w*"
    r"|\bstop\s+there\b|\bwait\b|\b(?:I|we)(?:['’]ll|\s+(?:will|can|want\s+to))\s+(?:approve|review|check|look)|\bnot\s+yet\b", re.I)
_PLAN_QUESTION = re.compile(
    r'吗|哪|什么|要不要|该不该|几步|^\s*(?:did|do|does|is|was|were|has|have|what|where|when|which|why|how|who|should)\b', re.I)


def asks_for_saved_plan(request_text):
    """The person asked for a plan to be saved, whether or not it is to be run afterwards.

    Putting the work into a plan is such a request; making one is, when the running waits. A refusal, or a
    question about a plan, is not.
    """
    text = _QUOTED.sub('', request_text or '')

    def wanted(pattern):
        for match in pattern.finditer(text):
            opening = max(text.rfind(mark, 0, match.start()) for mark in '。.；;！!？?\n') + 1
            closing = min([place for mark in '。；;！!？?\n' if (place := text.find(mark, match.end())) >= 0] or [len(text)])
            if not _NOT_WANTED.search(text, 0, match.start()) and not _PLAN_QUESTION.search(text[opening:closing]):
                return True
        return False

    if wanted(_INTO_PLAN):
        return True
    return wanted(_PLAN_MADE) and bool(_WAITS.search(text) or holds_execution(request_text))


def _without_further_work(result):
    kept = {key: value for key, value in result.items() if key not in {
        'recovery_action', 'recovery_scope', 'recovery_question_sha256', 'repair_steps', 'compose_report',
        'sensitivity_options', 'primary_candidates'}}
    return {**kept, 'execution_held': True,
            'next_step': 'The person asked for a plan and for nothing to be run. Save it with update_plan if '
                         'this request has not saved it yet, then stop.'}


def enforce_request_scope(result, request_text):
    if result.get('status') == 'partial' and holds_execution(request_text):
        return _without_further_work(result)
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


def _missing_label(code, language, present=None):
    family, _, requirement = code.partition(':')
    if found := (present or {}).get(code):
        return present_label(PLAYBOOK_LABELS.get(family, (family, family))[language == 'zh'], family, found, language)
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
        'question:answer_numbers_unverified': (
            'Some numbers in the answer do not match a verified result.',
            '回答里有数字对不上已核验的结果。'),
        'question:fit_source_and_design': (
            'The model you asked for is not yet tied to its data source and specification.',
            '你要的模型还没有对应到数据来源和设定。'),
        'question:fit_completed_operation': (
            'The model proposed for your question has no verified completed run.',
            '为你的问题提出的模型还没有已核验的完成记录。'),
        'question:fit_step_receipt': (
            'The run of the model you asked for has no verified receipt for its fitting step.',
            '你要的模型已有运行记录，但拟合步骤缺少已核验的回执。'),
        'question:fit_registered_result': (
            'A model ran, but it is not verified to use the data and specification you asked for.',
            '模型已运行，但还没有核实它用的是你要求的数据和设定。'),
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
    if family == 'field_measurement_level':
        return (f'现有数据还不足以判定 {requirement} 的变量类型。' if language == 'zh' else
                f'The data does not yet establish the variable type of {requirement}.')
    if family not in PLAYBOOK_LABELS and family not in {'completion_contract', 'source', 'report'}:
        return '有一项要求还没有核验。' if language == 'zh' else 'One requirement is not verified.'

    if language != 'zh':
        labels = {'completion_contract': 'No analysis plan is saved, so completeness was not checked.',
                  'source': 'The dataset source changed or is unavailable.',
                  'report': 'A report with verified result sources is missing.'}
        if family in labels:
            return labels[family]
        label = PLAYBOOK_LABELS[family][0]
        return label + ': ' + ('several fits exist and none is chosen as the main model.' if requirement == 'primary:undecided'
                               else 'native diagnostic evidence has not been validated.' if 'native_profile' in requirement
                               else 'a source-bound primary fit is missing.' if requirement.startswith('model:')
                               else 'computed, model-bound diagnostics are missing.' if requirement.startswith('diagnostics:')
                               else 'a comparison without the high-influence observations is missing.' if 'influence_sample' in requirement
                               else 'a fitted sensitivity comparison is missing.')
    labels = {'completion_contract': '没有保存分析计划，因此未核对分析是否完整。',
              'source': '数据来源已改变或当前不可用。',
              'report': '缺少引用已核验结果的报告。'}
    if family in labels:
        return labels[family]
    label = PLAYBOOK_LABELS[family][1]
    if requirement == 'primary:undecided':
        return label + '：已有多个拟合，还没有选定主模型。'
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


def _open_requirements(check):
    """The missing codes, with one line for a family whose fits exist but whose main fit nobody has chosen.

    Its diagnostics and comparison are read from the main fit, so they are undecided too, not absent.
    """
    undecided = check.get('primary_candidates') or {}
    return list(dict.fromkeys(
        f'{family}:primary:undecided' if (family := str(code).partition(':')[0]) in undecided
        and str(code).startswith((f'{family}:model:', f'{family}:diagnostics:', f'{family}:sensitivity:')) else code
        for code in check.get('missing') or ()))


def _unmatched_outputs(step, language):
    outputs = listed(step['expected_outputs'], 6, separator='、' if language == 'zh' else ', ')
    if language == 'zh':
        return f"{step['title']}{'已运行' if step['operation_ids'] else ''}，以下产出还没有对应到结果：{outputs}"
    return f"{step['title']}{' ran' if step['operation_ids'] else ''}; no result is matched to: {outputs}"


def _plan_step_gaps(check, language):
    return {'plan:step:' + step['step_id']: _unmatched_outputs(step, language)
            for step in (check.get('criteria_verification') or {}).get('missing_plan_steps', [])
            if step['reason'] == 'approved_output_definition_missing'}


def verification_view(check, *, claimed=False, evidence_changed=False):
    """What the person reads beneath a reply: the delivery check, kept apart from the reply itself.

    Internal bookkeeping (a plan or source contract the Workbench could not bind) is not shown as work the
    person still owes, unless the reply claims completion: an unverified claim always carries its reasons.
    """
    if not isinstance(check, dict) or check.get("status") not in {"requirements_met", "partial"}:
        return None
    if check.get("execution_held") and not claimed:
        return None
    missing = [code for code in _open_requirements(check)
               if claimed or not str(code).startswith(_BOOKKEEPING)]
    if check["status"] == "partial" and not missing:
        return None
    view = {"status": "verified" if check["status"] == "requirements_met" else "unverified",
            "unverified": list(dict.fromkeys(_plan_step_gaps(check, 'en').get(code) or _missing_label(code, "en", check.get('present'))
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
    definition_gaps = _plan_step_gaps(result, language)
    missing = list(dict.fromkeys(definition_gaps.get(item) or _missing_label(item, language, result.get('present')) for item in _open_requirements(result)))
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


def _bind_question_results(project_root, source, given, notes, products, session_id):
    """Bind only unnamed results from this session. Numeric grounding remains independent."""
    if not session_id or given.get('results'):
        return
    bound = [ref for ref in _session_result_refs(project_root, session_id)
             if _verified_binding(products, source, 'results', ref, products.load(ref))]
    if bound:
        given['results'], omitted = head(bound, 24)
        notes['bound_by_workbench'].append('results')
        if omitted:
            notes.setdefault('not_bound', {})['results'] = omitted


def derive_evidence(project_root, contract, evidence, *, _products=None, session_id=None, planned=()):
    """Normalize the Agent's evidence and bind, from this source's own products, what it left out.

    Keep explicit scientific choices. Bind a primary only when unambiguous, or when it is the one fit
    the plan defined before running it (``planned``), attach its
    diagnostics and verify the report covers the selected results. Record unresolved choices
    and dropped refs for review. Final acceptance belongs to evaluate.
    """
    given = dict(evidence or {})
    notes = {'bound_by_workbench': [], 'dropped': [], 'primary_candidates': {}}
    if not contract:
        return given, notes
    products = _products if _products is not None else _Products(project_root)
    source = products.verified_source(contract)
    if source is None:
        return given, notes
    if contract.get('scope') == 'question':
        _bind_question_results(project_root, source, given, notes, products, session_id)
        return given, notes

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
        for ref in products.candidate_refs(run):
            artifact = products.load(ref)
            if artifact is None:
                continue
            if artifact.artifact_type in _DIAGNOSTIC_TYPES:
                diagnostics.append(ref)
            elif artifact.artifact_type == 'post_estimation':
                post_estimation.append((ref, artifact))
            elif artifact.artifact_type == 'report':
                reports.append((ref, artifact))
            elif (model := products.model(ref, artifact)) is not None and products.bound(source, ref):
                models.append((ref, model))
    if contract['source']['run_id'] not in runs and (products.runs / contract['source']['run_id']).is_dir():
        reports += [(ref, artifact) for ref in products.candidate_refs(contract['source']['run_id'])
                    if (artifact := products.load(ref)) is not None and artifact.artifact_type == 'report']

    named = [plain(ref) for ref in given.get('models') or [] if isinstance(ref, dict)]
    eligible = {(ref['run_id'], ref['artifact_id']): model for ref, model in models}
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
        distinct = {}
        for ref, model in family_models:
            distinct.setdefault(model.get('point_estimation_fingerprint') or (ref['run_id'], ref['artifact_id']), (ref, model))
        candidates = list(distinct.values())
        if len(candidates) > 1:
            candidates = [entry for entry in candidates if fitted_on_source(entry[0])]
        if len(candidates) != 1 and len(defined := [entry for entry in family_models if plain(entry[0]) in planned]) == 1:
            candidates = defined
        if len(candidates) == 1:
            primaries.append(plain(candidates[0][0]))
            notes['bound_by_workbench'].append(f'{family}:primary')
        elif distinct:
            shown, unlisted = head(distinct.values(), 6)
            notes['primary_candidates'][family] = [
                {'run_id': ref['run_id'], 'artifact_id': ref['artifact_id'], 'model_type': model.get('model_type'),
                 'nobs': model.get('nobs'), **_listed_terms(model)}
                for ref, model in shown]
            if unlisted:
                notes.setdefault('primary_candidates_omitted', {})[family] = unlisted
    assembled = [ref for ref, artifact in reports if _usable_report(artifact) and composed(products, ref, artifact)]
    if not primaries:
        if assembled:
            notes['report_present'] = {'state': 'report_unjudged'}
        return {**given, 'models': named}, notes
    result = {'models': primaries, **({'results': given['results']} if 'results' in given else {})}
    primary_keys = {(ref['run_id'], ref['artifact_id']) for ref in primaries}
    secondary_keys = eligible.keys() - primary_keys
    given_alternates = [plain(ref) for ref in given.get('sensitivity') or [] if isinstance(ref, dict)
                        and (ref['run_id'], ref['artifact_id']) in secondary_keys]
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
    selected = [(ref, eligible[ref['run_id'], ref['artifact_id']]) for ref in primaries]
    if given_alternates:
        named_keys = primary_keys | {(r['run_id'], r['artifact_id']) for r in result['sensitivity']}
        notes['unnamed_sample_fits'], unlisted = head([
            plain(ref) for ref, model in models if (ref['run_id'], ref['artifact_id']) not in named_keys
            and any(_same_specification(main, model) and model.get('analysis_sample_fingerprint')
                    and model['analysis_sample_fingerprint'] != main.get('analysis_sample_fingerprint')
                    for _, main in selected)], 6)
        if unlisted:
            notes['unnamed_sample_fits_omitted'] = unlisted
    given_diagnostics = [plain(ref) for ref in given.get('diagnostics') or []
                         if isinstance(ref, dict) and products.load(ref) is not None]
    notes['dropped'] += [{'diagnostics': ref} for ref in given.get('diagnostics') or []
                         if isinstance(ref, dict) and plain(ref) not in given_diagnostics]
    # Native models require their exact companion. Another same-run result
    # cannot replace it; other models retain the existing diagnostic selection.
    own = []
    for primary, model in selected:
        companion = {'run_id': primary['run_id'], 'artifact_id': model['model_id'] + '.completion'}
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
    ar_refs = set()
    for primary, model in selected:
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
    selected_refs = [contract['source'], *(ref for key in ('models', 'diagnostics', 'sensitivity', 'results')
                                           for ref in result.get(key, []))]

    def uncovered(ref):
        return report_missing_sources(products, ref, selected_refs)

    lacking = uncovered(report) if isinstance(report, dict) and _usable_report(products.load(report)) else None
    if lacking == []:
        result['report'] = plain(report)
    else:
        if report is not None:
            shown, unlisted = head(lacking or [], 12)
            notes['dropped'].append({'report': report, **({'does_not_cover': shown} if shown else {}),
                                     **({'does_not_cover_omitted': unlisted} if unlisted else {})})
        for ref, artifact in reports:
            if _usable_report(artifact) and not uncovered(ref):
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
            if found := closest_report(contract, result, assembled, uncovered):
                notes['report_present'] = found
    return result, notes

"""The delivery check: what the plan's completion contract still lacks, and the next step.

One function for every place that reports it: the inspect_analysis_completion
tool, the final-answer gate, and (v1.9.1) the result of each operation, so the
Agent learns where it stands without asking. In the free-route DeepSeek rounds
18 of 40 completion checks came straight after an operation result.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property
from itertools import islice
from pathlib import Path
from typing import Any

from ..canonical import sha256_canonical
from ..services.report_reviews import review_plan_basis_sha256
from .bounds import head, listed
from .plan_criteria import ASKED_RESULT_MISSING
from .completion_outcome import NOT_SERVED, not_served_step
from .completion_present import REPORT_COVERAGE_STEP

DIGEST_FIELDS = ("status", "missing", "next_step", "repair_steps", "compose_report", "sensitivity_options", "primary_candidates",
                 "dropped_references", "disclosures", "verified_artifacts", "scientific_validity",
                 "playbook_status", "criteria_verification", "outcome_not_served")
OMISSION_FIELDS = ("dropped_references_omitted", "sensitivity_options_omitted", "omitted_verified_artifacts")


def delivery_check(project_root, plan, *, suggest=False, session_id=None, requirements=None, answer_question=None):
    return delivery_state(project_root, plan, suggest=suggest, session_id=session_id, requirements=requirements,
                          answer_question=answer_question)[0]


def delivery_state(project_root, plan, *, suggest=False, session_id=None, requirements=None, answer_question=None):
    """The check and its selected references share one bounded product cache.

    ``requirements`` are the server-bound task requirements when no plan is saved yet; a
    saved plan carries its own.
    """
    from .completion import _Products, derive_evidence, evaluate
    from .task_requirements import enforce
    from .plan_criteria import planned_fits, recorded_proofs, verify

    products = _Products(project_root)
    records = {}
    recorded = recorded_proofs(Path(project_root), plan, products, records)
    evidence, bound = derive_evidence(project_root, plan.completion if plan else None,
                                      plan.completion_evidence if plan else None, _products=products,
                                      session_id=session_id,
                                      planned=planned_fits(Path(project_root), plan, recorded, records))
    bound_requirements = plan.task_requirements if plan is not None else requirements
    request = DeliveryRequest(project_root, session_id, bound_requirements)
    selected_primaries = []
    target_source = (plan.task_requirements or {}).get('target_source') if plan else None
    result = evaluate(project_root, plan.completion if plan else None, evidence, suggest=suggest, options=True,
                      _products=products, _selected_primaries=selected_primaries, target_source=target_source)
    if result.get('sensitivity_options') and request.selected_run:
        result['sensitivity_options'] = [_on_selected_run(option, request) for option in result['sensitivity_options']]
    focused = None
    if ((plan is None or (plan.status == 'completed' and not plan.criteria
                          and all(step.status == 'done' for step in plan.steps)))
            and result['missing'] == ['completion_contract:select_playbooks_and_source']):
        focused = _focused_question_result(request, products)
        if focused is not None:
            result = focused if plan else enforce(focused, requirements)
    probability_gap = None
    if plan is not None:
        from .completion_probability import missing_change
        probability_gap = missing_change(plan.task_requirements, plan.completion, evidence, products)
        if probability_gap:
            result['status'] = 'partial'
            result['missing'].append('question:requested_probability_change')
        result = enforce(result, plan.task_requirements, source=(plan.completion or {}).get('source'))
        if plan.completion and plan.completion.get('scope', 'analysis') == 'analysis' and plan.delivery_request_sha256:
            result['analysis_request_sha256'] = [plan.delivery_request_sha256]
    analysis_missing = tuple(result['missing'])
    result['playbook_status'] = result['status']
    answer_steps = None
    if (answer_question and plan and plan.approved_version and plan.question == answer_question
            and result.get('scope') == 'question' and result['status'] == 'requirements_met'
            and sha256_canonical(answer_question) == plan.delivery_request_sha256):
        latest = request.latest
        if latest and latest[0]['sha256'] == plan.delivery_request_sha256:
            answer_steps = []
    checked = verify(project_root, plan, products, evidence, answer_steps=answer_steps, recorded=recorded)
    result['criteria_verification'] = checked
    missing_steps = checked.get('missing_plan_steps') or []
    if checked['status'] == 'partial':
        result['status'] = 'partial'
        codes = [f"plan:step:{step['step_id']}" for step in missing_steps]
        if not missing_steps or checked.get('unbound_slots') or any(
                requirement['status'] == 'unverified' for requirement in checked['requirements']):
            codes.append('plan:approved_criteria_unverified')
        result['missing'] = list(dict.fromkeys([*result['missing'], *codes]))
    elif checked['status'] == 'not_machine_checked':
        result['criteria_not_machine_checked'] = True
    result['verified_manifest_sha256'] = sha256_canonical({
        'products': result['verified_manifest_sha256'],
        'criteria': {key: value for key, value in checked.items() if key != 'plan_version'}})
    result['review_plan_basis_sha256'] = review_plan_basis_sha256(
        question=plan.question if plan else '', criteria=plan.criteria if plan else (),
        completion=plan.completion if plan else None)
    _next_step(result, bound, products, analysis_missing, probability_gap, focused, request, suggest)
    _recovery(result, plan, request, products, evidence, checked, missing_steps, bound)
    if session_id and selected_primaries:
        _check_choices(result, plan, products, request, selected_primaries)
    if (result.get('probability_change_clarification') and session_id
            and result['missing'] == ['question:requested_probability_change']):
        from .completion_dictionary import apply_dictionary
        latest = request.latest
        apply_dictionary(result, plan, products, evidence, latest)
    if session_id and plan and result.get('scope') == 'question' and result['status'] == 'requirements_met':
        from .completion_saved_report import question_report
        if report := question_report(project_root, session_id, plan, evidence, products, request=request):
            result['saved_question_report'] = report
    elif session_id and plan and result['status'] == 'partial':
        from .completion_saved_report import interim_report
        if report := interim_report(project_root, session_id, plan, products, request=request):
            result['interim_report'] = report
    if answer_steps and result['status'] == 'requirements_met' and not result.get('missing'):
        from .completion_approved_answers import render
        if answer := render(project_root, plan, answer_steps, products, checked):
            result['approved_result_answer'] = answer
    return result, evidence


def _next_step(result, bound, products, analysis_missing, probability_gap, focused, request, suggest):
    bound_requirements = request.requirements
    result['bound_by_workbench'] = bound['bound_by_workbench']
    if bound.get('unnamed_sample_fits') and 'ols:sensitivity:influence_sample_comparison' in result['missing']:
        result.setdefault('repair_steps', []).insert(0, {
            'reason': 'sample_fit_exists_not_named', 'sensitivity': bound['unnamed_sample_fits'],
            'action': UNNAMED_SAMPLE_FIT_STEP})
        result.setdefault('present', {})['ols:sensitivity:influence_sample_comparison'] = {'state': 'not_named'}
    if bound.get('report_present') and 'report:registered_nonempty' in result['missing']:
        result.setdefault('present', {})['report:registered_nonempty'] = bound['report_present']
        for step in result.get('repair_steps', []):
            if step.get('reason') == 'unregistered_or_empty_report' and bound['report_present']['state'] == 'report_lacks':
                step.update(reason='report_does_not_cover_selected_evidence', action=REPORT_COVERAGE_STEP)
    unfitted, unsearched = _unfitted_playbooks(products, result)
    for step in result.get('repair_steps', []):
        if step.get('family') in unfitted and step.get('reason') == 'no_eligible_primary':
            step.update(reason='declared_playbook_unfitted', action=unfitted[step['family']],
                        **({'older_runs_not_searched': unsearched} if unsearched else {}))
    if bound['dropped']:
        result['dropped_references'], omitted = head(bound['dropped'], 12)
        if omitted:
            result['dropped_references_omitted'] = omitted
    ar_repair = next((step for step in result.get('repair_steps', [])
                      if step.get('reason') == 'ar_not_requested'), None)
    if 'completion_contract:select_playbooks_and_source' in result['missing']:
        result['next_step'] = _NO_CONTRACT_STEP
    elif NOT_SERVED in result['missing'] and result.get('outcome_not_served'):
        result['next_step'] = not_served_step(result['outcome_not_served'])
    elif unfitted:
        result['next_step'] = ' '.join(unfitted.values())
    elif probability_gap:
        result['next_step'], clarification = probability_gap
        if (clarification and result.get('scope') == 'question' and not bound['dropped']
                and result['missing'] == ['question:requested_probability_change']):
            from .completion_probability import contrast_clarification
            result['probability_change_clarification'] = clarification
            result['next_step'] = ('The verified contrast is in recorded units. Report it conditionally. '
                                   + contrast_clarification(clarification, 'en'))
    elif focused is not None and result['missing']:
        if result['missing'] == focused['missing']:
            result.update(recovery_action='inspect_and_repair', recovery_scope='focused_evidence')
            result['recovery_question_sha256'] = bound_requirements['latest_request']['sha256']
    elif result['status'] == 'requirements_met':
        result['next_step'] = ('Delivery requirements are met: answer the focused question and state its limitations.'
                              if result.get('scope') == 'question' else
                              'Delivery requirements are met: report this analysis as complete and state its '
                               'scientific limitations. A finding that the data cannot support the requested '
                               'claim is a complete answer, not a missing step.')
    elif bound['primary_candidates']:
        result['primary_candidates'] = bound['primary_candidates']
        result['next_step'] = ('Several fits are eligible as the primary model. Choose one by the fixed '
                               'specification and question, never by significance, and call update_plan with '
                               'completion_evidence {"models": [its run_id and artifact_id]}; the Workbench binds '
                               'its diagnostics, the other fits and the report.')
    elif ar_repair and result['status'] == 'partial':
        import json
        result['next_step'] = (ar_repair['action'] + ' Operation: '
                               + json.dumps(ar_repair['operation'], ensure_ascii=False))
    elif any(step.get('reason') == 'sample_fit_exists_not_named' for step in result.get('repair_steps', [])):
        result['next_step'] = UNNAMED_SAMPLE_FIT_STEP + ' References: ' + ', '.join(
            f"{ref['run_id']}:{ref['artifact_id']}" for ref in bound['unnamed_sample_fits'])
    elif result.get('sensitivity_options') and result['status'] == 'partial':
        from .completion_sensitivity import SENSITIVITY_NEXT_STEP
        result['next_step'] = SENSITIVITY_NEXT_STEP
    elif any(code.endswith(':sensitivity:distinct_point_estimation') for code in analysis_missing):
        result['next_step'] = ('Propose a source-bound sensitivity fit with a distinct point-estimation '
                               'specification before composing the report. Follow the current approval requirements.')
    elif 'compose_report' in bound and result['status'] == 'partial':
        if analysis_missing and all(code.startswith('report:') for code in analysis_missing):
            result['compose_report'] = bound['compose_report']
            reference_step = ('Pass the report request_ref to run_operation when offered.' if suggest else
                              'Call inspect_analysis_completion for the report request_ref and pass it to run_operation.')
            result['next_step'] = (reference_step + ' If no reference is offered, use the exact compose_report '
                                   'specification with run_operation as operation.multi_step.')
        elif analysis_missing:
            result['next_step'] = _outstanding_step(result, analysis_missing)


def _recovery(result, plan, request, products, evidence, checked, missing_steps, bound):
    bound_requirements = request.requirements
    if result['status'] == 'partial' and plan and ((evidence or {}).get('models') or NOT_SERVED in result['missing']
                                                   or bound['primary_candidates']):
        def repairable(code):
            return (code.startswith('report:') or ':model:' in code or ':sensitivity:' in code or code == NOT_SERVED
                or code.endswith(':diagnostics:computed_and_model_bound')
                or code == 'iv:diagnostics:ar_unavailable')
        if all(repairable(code) for code in result['missing']):
            result['recovery_action'] = 'inspect_and_repair'
            result['recovery_question_sha256'] = sha256_canonical(plan.question)
    if _full_analysis_without_contract(result, bound_requirements):
        result['recovery_action'] = 'inspect_and_repair'
        result['recovery_question_sha256'] = (sha256_canonical(plan.question) if plan is not None
                                              else bound_requirements['sources'][-1]['sha256'])
        if plan is None and (latest := request.latest):
            from .task_requirements import FULL_ANALYSIS

            if FULL_ANALYSIS.search(latest[1].payload['content']):
                result['recovery_question_sha256'] = latest[0]['sha256']
    elif question := _computed_question_request(result, request, products):
        result['recovery_action'] = 'inspect_and_repair'
        result['recovery_scope'] = 'question'
        result['recovery_question_sha256'] = question['sha256']
        result['next_step'] = (_NO_CONTRACT_STEP + ' For this focused question use scope: "question", '
            'playbooks: [], and bind the existing source-bound computed result. Do not add a full analysis, '
            'diagnostics or a report just to repair this binding.')
    if missing_steps:
        result.pop('compose_report', None)
        reasons = {step['reason'] for step in missing_steps}
        if plan.status == 'needs_approval':
            result.pop('recovery_action', None)
            result['next_step'] = 'The revised plan needs approval before completing its work.'
        elif 'approved_plan_snapshot_unavailable' in reasons:
            result.pop('recovery_action', None)
            result['next_step'] = 'Restore the approved plan snapshot before verifying its steps.'
        elif reasons == {'approved_output_definition_missing'}:
            result.pop('recovery_action', None)
            result['next_step'] = ('Obtain confirmation of the intended calculation. Add its typed operation specification '
                                   'to the corresponding approved output slot and include any existing result reference '
                                   'in the revised plan for approval.')
        else:
            operations = ', '.join(f"{step['step_id']} ({', '.join(step['operation_ids'])})"
                                   for step in missing_steps if step['reason'] != 'approved_output_definition_missing')
            result['next_step'] = (f'For {operations}, reuse receipts matching the approved specification and source. '
                                   'If the matching result is missing, propose the approved calculation under '
                                   'the current permissions. Preserve completed work.')
            result.update(recovery_action='inspect_and_repair', recovery_scope='plan_steps',
                          recovery_question_sha256=sha256_canonical(plan.question))
    elif checked['status'] == 'partial' and (lacking := [
            f"{row['id']} ({row['reason'].removeprefix(ASKED_RESULT_MISSING)})" for row in checked['requirements']
            if row['reason'].startswith(ASKED_RESULT_MISSING)]):
        result['next_step'] = ((result['next_step'] + ' ') if result.get('next_step') else '') + (
            f'The person asked for results that the finished work does not report: {listed(lacking, 6)}. Propose the '
            'calculation that reports them as a visible plan change, or say in the answer that they were not delivered.')
    elif checked['status'] == 'partial':
        criteria_guidance = ('A plan marked needs_approval still requires approval; otherwise an executed result '
            'contradicts an approved definition (see criteria_verification): revise the plan visibly rather than refit.')
        result['next_step'] = ((result['next_step'] + ' ') if result.get('next_step') else '') + criteria_guidance


def _check_choices(result, plan, products, request, selected_primaries):
    project_root, session_id = request.project_root, request.session_id
    from .completion_method_choice import primary_choices
    from .prefetch_design import delivered_design_advice
    repository = request.repository
    try:
        receipt = delivered_design_advice(repository, session_id, source=plan.completion["source"])
    except KeyError as exc:
        if exc.args != (f"unknown session: {session_id}",):
            raise
        receipt = None
    if receipt:
        choices = primary_choices(Path(project_root), session_id, plan.completion, selected_primaries, products, receipt)
        if choices:
            result["method_choices"] = choices
            choice_basis = [{k: v for k, v in choice.items() if k != "request_id"} for choice in choices]
            result["verified_manifest_sha256"] = sha256_canonical([result["verified_manifest_sha256"], choice_basis])
            if any(choice["status"] == "reason_required" for choice in choices):
                result["status"] = "partial"
                result["missing"].append("method_choice:override_reason")
                result.pop("compose_report", None)
                result.pop("recovery_action", None)
                result["next_step"] = ("Disclose that the selected primary fit has no verified pre-fit justification "
                                       "for departing from the delivered design advice. A later explanation cannot "
                                       "establish a prior reason. Do not refit simply to create that record.")


UNNAMED_SAMPLE_FIT_STEP = (
    'A fit of the primary specification on another sample already exists but is not in the sensitivity you '
    'named: add these references to completion_evidence.sensitivity with update_plan, then compose the report '
    'with them. Do not refit it.')
UNFITTED_PLAYBOOK_STEP = (
    'The contract declares the {family} playbook, and no fit of its families ({types}) exists in the recent runs. '
    'Fit one only if the research question calls for it. Otherwise the playbook does not apply to this analysis: '
    'say so in your answer and ask the user for a human plan revision that removes it. update_plan cannot remove '
    'a declared playbook, so do not retry it.')


def _unfitted_playbooks(products, result):
    """Declared playbooks with no fit of their families in the recent runs, by family, and how many
    older runs were not searched."""
    from .completion import _recent_runs, playbook_types

    families = [step['family'] for step in result.get('repair_steps', [])
                if step.get('reason') == 'no_eligible_primary' and not step.get('candidates') and not step.get('refit')]
    if not families or not products.runs.is_dir():
        return {}, 0
    runs, unsearched = _recent_runs(products)
    fitted = {model.get('model_type') for run in runs for ref in products.candidate_refs(run)
              if (artifact := products.load(ref)) is not None and (model := products.model(ref, artifact)) is not None}
    return {family: UNFITTED_PLAYBOOK_STEP.format(family=family, types=', '.join(_fittable(playbook_types(family))))
            for family in families if not fitted & set(playbook_types(family))}, unsearched


def _fittable(types):
    """The model_family values model.genesis accepts among a playbook's result types; all of them when none is."""
    from ..contracts.model.family import MODEL_FAMILY_CONTRACTS

    return [name for name in types if name in MODEL_FAMILY_CONTRACTS] or list(types)


_NO_CONTRACT_STEP = ('No completion contract was saved. Call update_plan with completion: select scope '
    'and playbooks from the user request, and bind the registered dataset source. '
    'When adding steps, omit status or use pending; only stored execution receipts can mark them done. '
    'For work already executed, bind its verified completion_evidence; do not repeat it merely to create plan history. '
    'A genuinely missing analysis may be proposed as a scientifically justified supported specification '
    'through the original permissions and approval path; unavailable or unjustified work stays partial. '
    'Check saved is true before checking completion again. Keep unverified evidence partial.')

_CONTRACT_GAP = frozenset({'completion_contract:select_playbooks_and_source', 'target:requested_estimand_unbound'})


def _full_analysis_without_contract(result, requirements) -> bool:
    requirements = requirements or {}
    return (result['status'] == 'partial'
            and 'completion_contract:select_playbooks_and_source' in result['missing']
            and set(result['missing']) <= _CONTRACT_GAP
            and requirements.get('status') == 'verified' and requirements.get('scope') == 'analysis'
            and bool(requirements.get('sources')) and 'sha256' in requirements['sources'][-1])


def _computed_question_request(result, request, products):
    project_root, session_id = request.project_root, request.session_id
    requirements = request.requirements or {}
    if (not session_id or requirements.get('scope') != 'question'
            or not _full_analysis_without_contract(result, {**requirements, 'scope': 'analysis'})):
        return None
    from .completion import _DATA_TYPES, _session_result_refs, computed_result

    latest = request.latest
    if latest is None:
        return None
    question, entry, repository = latest
    from .task_requirements import asks_to_finish

    if not asks_to_finish(entry.payload['content']):
        return None
    commands = _question_command_ids(repository, session_id, requirements, entry)
    if not commands:
        return None
    refs = _session_result_refs(project_root, session_id, command_ids=commands)
    if any(computed_result(products, ref, products.load(ref))
           and any(item.artifact_type in _DATA_TYPES for item in products.ancestors(ref)) for ref in refs):
        return question
    return None


def _focused_question_result(request, products):
    """Bind a focused answer to receipts on the active request, before any plan exists."""
    from .completion import _result
    from .completion_fit_receipt import fit_delivery, is_fit_question
    from .prefetch_field_evidence import field_delivery, is_field_question
    from ..repository.session_log import EntryRef, session_payload_digest

    project_root, session_id, requirements = request.project_root, request.session_id, request.requirements
    if (not requirements or requirements.get('scope') != 'question'
            or requirements.get('status') != 'verified' or requirements.get('estimands')
            or requirements.get('probability_changes')):
        return None
    verified = request.latest
    if not verified:
        return None
    question, user, repository = verified
    text = user.payload['content']
    if is_field_question(text):
        verify = field_delivery
    elif is_fit_question(text):
        verify = fit_delivery
    else:
        return None
    branch = repository.get_branch(session_id, payload_entry_types=frozenset())
    cursor = requirements.get('cursor') or {}
    if not branch or (branch[-1].session_id, branch[-1].entry_id) != (session_id, cursor.get('entry_id')):
        return None
    index = next((i for i in range(len(branch) - 1, -1, -1)
                  if branch[i].session_id == session_id and branch[i].entry_id == user.entry_id), None)
    if index is None:
        return None
    entries = [user]
    types = {'turn_input', 'tool_intent', 'tool_receipt', 'custom_message', 'design_advice_delivered'}
    for header in branch[index + 1:]:
        if header.session_id != session_id or header.entry_type not in types:
            continue
        entry = repository.get_entry(EntryRef(session_id, header.entry_id))
        if entry.entry_type == 'turn_input':
            payload = entry.payload
            identity = {'key': payload.get('command_id'), 'stage': 'turn_input',
                        'payload_sha256': session_payload_digest('turn_input', payload)}
            if payload.get('continuation') is not True or payload.get('text') is not None or entry.idempotency != identity:
                return None
        entries.append(entry)

    receipt = verify(project_root, text, entries, products)
    if receipt is None:
        return None
    result = _result(receipt['missing'], products)
    proof = receipt['evidence']
    references = {key: proof[key] for key in ('kind', 'source', 'model', 'cell_sources',
                                              'operation_record_id', 'entry_id') if key in proof}
    result.update(scope='question', question_evidence=references, next_step=receipt['next_step'])
    result['verified_manifest_sha256'] = sha256_canonical({
        'question': question, 'receipt': receipt['evidence'], 'products': result['verified_manifest_sha256']})
    return result


def _on_selected_run(option, request):
    """Offer a fit where the project conversation may change data: the selected run, when it holds the same data."""
    from ..lineage.model_inputs import same_dataset_in

    target = option['workflow']['target']
    selected = request.selected_run
    if target['run_id'] == selected:
        return option
    node = same_dataset_in(request.project_root, target['run_id'], target['node_ref'], selected)
    if node is None:
        return {**option, 'needs': f"The selected run {selected} is not known to hold this data. Unless the person's latest "
                                   f"message names {target['run_id']}, ask them to select it or write its id first."}
    return {**option, 'workflow': {**option['workflow'], 'target': {'run_id': selected, 'node_ref': node}}}


@dataclass(frozen=True)
class DeliveryRequest:
    """One read-only delivery decision on a server-bound request."""

    project_root: Path
    session_id: str | None
    requirements: dict | None

    @cached_property
    def repository(self):
        from .session import JsonlSessionRepository
        return JsonlSessionRepository(Path(self.project_root) / 'workbench', create=False)

    @cached_property
    def selected_run(self):
        """The run a project conversation has selected. A conversation bound to one chain has none."""
        from .context import latest_focus

        if not self.session_id:
            return None
        try:
            if self.repository.get_metadata(self.session_id).get('role') != 'main':
                return None
            return (latest_focus(self.repository, self.session_id) or {}).get('run_id')
        except (OSError, ValueError, KeyError, TypeError):
            return None

    @cached_property
    def latest(self):
        question = (self.requirements or {}).get('latest_request')
        if self.session_id and question:
            return verified_user_request(self.repository, self.session_id, question)
        return None


def verified_user_request(repository, session_id, question):
    from .session import EntryRef

    if not session_id or question.get('kind') != 'user_message' or question.get('session_id') != session_id:
        return None
    try:
        entry = repository.get_entry(EntryRef(session_id, question['entry_id']))
    except (OSError, ValueError, KeyError, TypeError):
        return None
    command = entry.payload.get('command_id')
    if (entry.entry_type != 'message' or entry.payload.get('role') != 'user'
            or not isinstance(command, str) or not command
            or not isinstance(entry.payload.get('content'), str)
            or sha256_canonical(entry.payload['content']) != question.get('sha256')):
        return None
    return question, entry, repository


def _question_command_ids(repository, session_id, requirements, question):
    """Include durable confirmation continuations on this request's branch, not old turns."""
    from ..repository.session_log import session_payload_digest

    cursor = requirements.get('cursor') or {}
    if cursor.get('session_id') != session_id or not isinstance(cursor.get('entry_id'), str):
        return set()
    try:
        branch = repository.get_branch(session_id, leaf_entry_id=cursor['entry_id'],
                                       payload_entry_types=frozenset({'turn_input'}))
    except (OSError, ValueError, KeyError, TypeError):
        return set()
    positions = [i for i, entry in enumerate(branch)
                 if entry.session_id == session_id and entry.entry_id == question.entry_id]
    if len(positions) != 1:
        return set()
    position = positions[0]
    command = question.payload['command_id']
    commands = {command}
    if any((entry.idempotency or {}).get('key') == command
           and (entry.idempotency or {}).get('stage') == 'initial_user' for entry in islice(branch, position)):
        commands.clear()
    for entry in branch[position + 1:]:
        if entry.entry_type != 'turn_input':
            continue
        payload = entry.payload
        if payload.get('continuation') is not True or payload.get('text') is not None:
            break
        current = payload.get('command_id')
        if (entry.session_id == session_id and isinstance(current, str) and current
                and entry.idempotency == {'key': current, 'stage': 'turn_input',
                    'payload_sha256': session_payload_digest('turn_input', payload)}):
            commands.add(current)
    return commands


def delivery_digest(check: dict[str, Any] | None) -> dict[str, Any] | None:
    """The check as an operation result carries it; None when there is no completion contract."""

    if not check or check.get("missing") == ["completion_contract:select_playbooks_and_source"]:
        return None
    return {**{key: check[key] for key in DIGEST_FIELDS if check.get(key) not in (None, [], {})},
            **{key: check[key] for key in OMISSION_FIELDS if check.get(key)}}


def delivery_lines(digest: dict[str, Any] | None) -> list[str]:
    import json

    if not digest:
        return []
    version = digest.get("current_plan_version")
    title = (f"Current plan v{version} (unchanged by this receipt)" if type(version) is int
             else "Delivery check after this operation")
    lines = [f"{title}: {digest['status']}"
             + (f"; missing: {listed(digest['missing'], 8)}" if digest.get("missing") else "") + "."]
    if digest.get("next_step"):
        lines.append("Next step: " + str(digest["next_step"]))
    checked = digest.get('criteria_verification')
    if checked:
        rows = checked['requirements']
        unbound = checked['unbound_slots']
        summary = {'status': checked['status'], 'basis_sha256': checked['basis_sha256'],
            'requirements': [{'id': str(row['id'])[:120], 'status': row['status'], 'reason': str(row['reason'])[:240]}
                             for row in rows[:6]],
            'unbound_slots': [{k: str(v)[:100] if isinstance(v, str) else v for k, v in slot.items()} for slot in unbound[:8]],
            'omitted_requirements': max(0, len(rows)-6), 'omitted_unbound_slots': max(0, len(unbound)-8)}
        lines.append('Approved deliverables: ' + json.dumps(summary, ensure_ascii=False))
        lines.append('Use inspect_analysis_completion for the complete bounded requirement/proof report; '
                     'reuse registered evidence. Success flags and free-text claims are not proof.')
    if digest.get("verified_artifacts"):
        shown, more = head(digest["verified_artifacts"], 8)
        more += digest.get("omitted_verified_artifacts", 0)
        lines.append("Verified artifact references (integrity only, not scientific certification): "
                     + json.dumps(shown, ensure_ascii=False)[:3000] + (f" and {more} more" if more else ""))
    for key in ("repair_steps", "compose_report", "sensitivity_options", "primary_candidates", "disclosures"):
        if digest.get(key):
            lines.append(f"{key}: " + json.dumps(digest[key], ensure_ascii=False)[:3000])
    lines.append("This is the same check inspect_analysis_completion returns; call it only for its evidence catalog "
                 "or repair steps.")
    return lines


def _outstanding_step(result, codes):
    """Name each outstanding requirement's repair, so the recovery is an action rather than a restatement."""
    actions = [step['action'] for step in result.get('repair_steps', []) if step.get('action')]
    if not actions:
        pending = [code for code in codes if not code.startswith('report:')]
        actions = [f"Missing before the report: {', '.join(pending)}. Call inspect_analysis_completion for their "
                   "exact bindings and repair_steps."]
    for dropped in result.get('dropped_references', []):
        report = dropped.get('report') if isinstance(dropped, dict) else None
        if isinstance(report, dict) and dropped.get('does_not_cover'):
            actions.append(f"The bound report {report.get('artifact_id')} does not cover the selected evidence: "
                           "compose a new report once that evidence is complete.")
            break
    return ' '.join(actions)

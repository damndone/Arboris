"""The delivery check: what the plan's completion contract still lacks, and the next step.

One function for every place that reports it: the inspect_analysis_completion
tool, the final-answer gate, and (v1.9.1) the result of each operation, so the
Agent learns where it stands without asking. In the free-route DeepSeek rounds
18 of 40 completion checks came straight after an operation result.
"""

from __future__ import annotations

from typing import Any

from .completion_outcome import NOT_SERVED, not_served_step

#: What an operation result carries of the check: enough to act on, not the evidence catalog.
DIGEST_FIELDS = ("status", "missing", "next_step", "repair_steps", "compose_report", "sensitivity_options", "primary_candidates",
                 "dropped_references", "disclosures", "verified_artifacts", "scientific_validity",
                 "playbook_status", "criteria_verification", "outcome_not_served")


def review_plan_basis_sha256(*, question, criteria, completion):
    """Research-review inputs that change its meaning, excluding execution progress."""
    from ..canonical import sha256_canonical
    return sha256_canonical({'question': question, 'criteria': list(criteria), 'completion': completion})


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
    from .plan_criteria import verify
    from ..canonical import sha256_canonical

    products = _Products(project_root)
    evidence, bound = derive_evidence(project_root, plan.completion if plan else None,
                                      plan.completion_evidence if plan else None, _products=products,
                                      session_id=session_id)
    selected_primaries = []
    result = evaluate(project_root, plan.completion if plan else None, evidence, suggest=suggest, options=True,
                      _products=products, _selected_primaries=selected_primaries)
    focused = None
    bound_requirements = plan.task_requirements if plan is not None else requirements
    if ((plan is None or (plan.status == 'completed' and not plan.criteria
                          and all(step.status == 'done' for step in plan.steps)))
            and result['missing'] == ['completion_contract:select_playbooks_and_source']):
        focused = _focused_question_result(project_root, session_id, bound_requirements, products)
        if focused is not None:
            result = focused if plan else enforce(focused, requirements)
    probability_gap = None
    if plan is not None:
        from .completion_probability import missing_change
        probability_gap = missing_change(plan.task_requirements, plan.completion, evidence, products)
        if probability_gap:
            result['status'] = 'partial'
            result['missing'].append('question:requested_probability_change')
        result = enforce(result, plan.task_requirements)
        if plan.completion and plan.completion.get('scope', 'analysis') == 'analysis' and plan.delivery_request_sha256:
            result['analysis_request_sha256'] = [plan.delivery_request_sha256]
    # An approved criterion can depend on the report itself. Check the analysis
    # requirements before adding the separate criteria verification result.
    analysis_missing = tuple(result['missing'])
    result['playbook_status'] = result['status']
    answer_steps = None
    if (answer_question and plan and plan.approved_version and plan.question == answer_question
            and result.get('scope') == 'question' and result['status'] == 'requirements_met'
            and sha256_canonical(answer_question) == plan.delivery_request_sha256):
        latest = _latest_user_request(project_root, session_id, plan.task_requirements or {})
        if latest and latest[0]['sha256'] == plan.delivery_request_sha256:
            answer_steps = []
    checked = verify(project_root, plan, products, evidence, answer_steps=answer_steps)
    result['criteria_verification'] = checked
    fit_reader = {}
    wanted = (plan.task_requirements or {}).get('fit_outputs') if plan else None
    if (plan and plan.approved_version and plan.delivery_request_sha256 and (plan.task_requirements or {}).get('latest_request')
            and plan.task_requirements['latest_request'].get('sha256') != plan.delivery_request_sha256):
        from .plan_criteria import _approval_basis
        approval, _ = _approval_basis(project_root, plan)
        if approval and approval.get('session_id') == session_id:
            wanted = (approval['plan_snapshot'].get('task_requirements') or {}).get('fit_outputs', wanted)
    if plan and wanted:
        from .requested_fit_outputs import observed_gaps
        gaps = observed_gaps(plan, checked, products, wanted, reader=fit_reader)
        if gaps:
            result['status'] = 'partial'
            result['missing'].extend('requested_fit:' + gap for gap in gaps)
    if checked['status'] == 'partial':
        result['status'] = 'partial'
        result['missing'] = list(dict.fromkeys([*result['missing'], 'plan:approved_criteria_unverified']))
    elif checked['status'] == 'not_machine_checked':
        result['criteria_not_machine_checked'] = True
    result['verified_manifest_sha256'] = sha256_canonical({
        'products': result['verified_manifest_sha256'],
        'criteria': {key: value for key, value in checked.items() if key != 'plan_version'}})
    result['review_plan_basis_sha256'] = review_plan_basis_sha256(
        question=plan.question if plan else '', criteria=plan.criteria if plan else (),
        completion=plan.completion if plan else None)
    result['bound_by_workbench'] = bound['bound_by_workbench']
    if bound['dropped']:
        # Named back to the Agent: a reference that does not resolve to the right kind
        # of verified product is not evidence, whatever it was meant to be.
        result['dropped_references'] = bound['dropped'][:12]
    ar_repair = next((step for step in result.get('repair_steps', [])
                      if step.get('reason') == 'ar_not_requested'), None)
    if 'completion_contract:select_playbooks_and_source' in result['missing']:
        result['next_step'] = _NO_CONTRACT_STEP
    elif NOT_SERVED in result['missing'] and result.get('outcome_not_served'):
        result['next_step'] = not_served_step(result['outcome_not_served'])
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
        # In the paid fix2 round (iv_weak, Auto) the Agent met every requirement and still
        # would not call the analysis complete, reading not_certified as unfinished.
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
    elif result.get('sensitivity_options') and result['status'] == 'partial':
        # off3 leverage.goal composed its report three times before the sensitivity fit it lacked.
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
            result['next_step'] = 'Resolve the outstanding analysis requirements before composing the delivery report.'
    # Eligible but unchosen primary fits count too: binding one is the gate's own next step, and
    # requiring a bound model first left that state without a recovery (open.r3, 2026-11-10).
    if result['status'] == 'partial' and plan and ((evidence or {}).get('models') or NOT_SERVED in result['missing']
                                                   or bound['primary_candidates']):
        def repairable(code):
            return (code.startswith('report:') or ':model:' in code or ':sensitivity:' in code or code == NOT_SERVED
                or code.endswith(':diagnostics:computed_and_model_bound')
                or code == 'iv:diagnostics:ar_unavailable')
        if all(repairable(code) for code in result['missing']):
            result['recovery_action'] = 'inspect_and_repair'
            from ..canonical import sha256_canonical
            result['recovery_question_sha256'] = sha256_canonical(plan.question)
    if _full_analysis_without_contract(result, bound_requirements):
        # The person asked for a full analysis (server-bound requirements) and no contract is
        # saved, with or without a plan: unfinished work with an executable next step, not a
        # quiet answer. Nine Ask nudges in the 2026-11-10 NVIDIA positions waited on this alone.
        # The recovery answers only the request that asked for the full analysis (or an
        # explicit request to finish it), never a later focused question.
        from ..canonical import sha256_canonical
        result['recovery_action'] = 'inspect_and_repair'
        result['recovery_question_sha256'] = (sha256_canonical(plan.question) if plan is not None
                                              else bound_requirements['sources'][-1]['sha256'])
        if plan is None and (latest := _latest_user_request(project_root, session_id, bound_requirements)):
            from .task_requirements import FULL_ANALYSIS

            # Same-scope requirements retain their first source. A later explicit full
            # request owns this repair; a later coefficient question must not resume it.
            if FULL_ANALYSIS.search(latest[1].payload['content']):
                result['recovery_question_sha256'] = latest[0]['sha256']
    elif question := _computed_question_request(result, bound_requirements, products, project_root, session_id):
        # The person asked for this focused work to be finished and it was computed: it still needs
        # its source/result binding. Repair that omission, not the scope.
        result['recovery_action'] = 'inspect_and_repair'
        result['recovery_scope'] = 'question'
        result['recovery_question_sha256'] = question['sha256']
        result['next_step'] = (_NO_CONTRACT_STEP + ' For this focused question use scope: "question", '
            'playbooks: [], and bind the existing source-bound computed result. Do not add a full analysis, '
            'diagnostics or a report just to repair this binding.')
    missing_operations = [s["step_id"] for s in checked.get("missing_plan_steps", ())
                          if s["reason"] == "approved_operation_receipt_missing"]
    if (missing_operations and plan.status == "approved" and result.get("scope") == "question"
            and sha256_canonical(plan.question) == plan.delivery_request_sha256):
        result.update(recovery_action="inspect_and_repair", recovery_scope="focused_evidence",
                      recovery_question_sha256=plan.delivery_request_sha256,
                      next_step="Obtain the approved missing operation receipts for " + ", ".join(missing_operations)
                                + ". Keep the source and the person's approval rules.")
    elif checked['status'] == 'partial':
        criteria_guidance = ('A plan marked needs_approval still requires approval; otherwise an executed result '
            'contradicts an approved definition (see criteria_verification): revise the plan visibly rather than refit.')
        result['next_step'] = ((result['next_step'] + ' ') if result.get('next_step') else '') + criteria_guidance
    if session_id and selected_primaries:
        from pathlib import Path
        from .completion_method_choice import primary_choices
        from .prefetch_design import delivered_design_advice
        from .session import JsonlSessionRepository
        repository = JsonlSessionRepository(Path(project_root) / "workbench", create=False)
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
    fit_gaps = [code for code in result["missing"] if code.startswith("requested_fit:")]
    if (fit_gaps and session_id and plan and plan.status in {"approved", "completed"}
            and result.get("recovery_action") is None):
        origin = _latest_user_request(project_root, session_id, plan.task_requirements)
        if origin and origin[0]["sha256"] == plan.delivery_request_sha256:
            result.update(recovery_action="inspect_and_repair", recovery_scope="focused_evidence",
                          recovery_question_sha256=plan.delivery_request_sha256,
                          next_step="Use update_plan to propose the missing requested outputs under fresh approval. "
                          "Keep the original question, criteria, typed requirements, source and completed steps. "
                          "Add the new step with explicit input and output bindings. Reuse the registered fit. "
                          "For a robustness comparison, choose a scientifically justified alternative or ask for the "
                          "missing method choice. For a report, select the approved producing steps or exact results.")
    if (result.get('probability_change_clarification') and session_id
            and result['missing'] == ['question:requested_probability_change']):
        from .completion_dictionary import apply_dictionary
        latest = _latest_user_request(project_root, session_id, plan.task_requirements)
        apply_dictionary(result, plan, products, evidence, latest)
    if session_id and plan and result.get('scope') == 'question' and checked.get('verified_proposal_outputs'):
        from .completion_saved_report import covers_saved_comparison, selected_question_report
        report = selected_question_report(project_root, session_id, plan, products, checked)
        if report and 'estimates' not in report:
            result['saved_question_report'] = report
        elif report:
            result['selected_question_report'] = report
            if result['missing'] == ['target:computed_estimand_not_bound'] and covers_saved_comparison(plan, report, checked):
                from .completion import partial_notice
                from .turn_messages import detect_language
                report['covers_declared_targets'] = True
                result.update(status='requirements_met', playbook_status='requirements_met', missing=[])
                result.pop('unbound_targets', None)
                result.pop('recovery_action', None)
                result.pop('recovery_scope', None)
                result['next_step'] = 'Present the saved estimates and registered comparison report.'
                result['approved_result_answer'] = partial_notice(result, detect_language(plan.question))
            result['verified_manifest_sha256'] = sha256_canonical([result['verified_manifest_sha256'], report])
    if session_id and plan and result.get('scope') == 'question' and result['status'] == 'requirements_met':
        from .completion_saved_report import question_report
        if report := question_report(project_root, session_id, plan, evidence, products):
            result['saved_question_report'] = report
    if (session_id and plan and (plan.completion or {}).get("scope", "analysis") == "analysis"
            and result["status"] == "partial" and plan.delivery_request_sha256):
        from .completion_effect_candidates import effect_fit_candidates
        from .completion_saved_report import interim_report
        if options := effect_fit_candidates(project_root, session_id, plan, products):
            result["effect_fit_candidates"] = options
            result["next_step"] = ("Review the approved group-time fits in effect_fit_candidates against the intended "
                                   "estimand, aggregation and comparison group. The current DID completion rule cannot qualify "
                                   "a group-time fit as primary. Document the scientific choice and diagnostic limits.")
        if report := interim_report(project_root, session_id, plan, products):
            result["interim_report"] = report
            if not result.get("effect_fit_candidates"):
                result["next_step"] = ("Review the existing report and approved results against each outstanding scientific "
                                       "requirement. Identify the evidence still needed before proposing additional work.")
    if answer_steps and result['status'] == 'requirements_met' and not result.get('missing'):
        from .completion_approved_answers import render
        if answer := render(project_root, plan, answer_steps, products, checked):
            result.update(answer)
    if (fit_reader and result["status"] == "requirements_met" and not result["missing"]
            and checked["status"] == "requirements_met" and plan.delivery_request_sha256
            and (result.get("saved_question_report") or {}).get("report") == fit_reader["report"]):
        from .requested_fit_outputs import render_fit_report
        from .turn_messages import detect_language
        if answer := render_fit_report(fit_reader, detect_language(plan.question)):
            result.update(approved_result_answer=answer, fit_report_request_sha256=plan.delivery_request_sha256)
    return result, evidence


_NO_CONTRACT_STEP = ('No completion contract was saved. Call update_plan with completion: select scope '
    'and playbooks from the user request, and bind the registered dataset source. '
    'When adding steps, omit status or use pending; only stored execution receipts can mark them done. '
    'For work already executed, bind its verified completion_evidence; do not repeat it merely to create plan history. '
    'A genuinely missing analysis may be proposed as a scientifically justified supported specification '
    'through the original permissions and approval path; unavailable or unjustified work stays partial. '
    'Check saved is true before checking completion again. Keep unverified evidence partial.')

#: Items that can accompany a missing contract: the requested estimands it would bind.
_CONTRACT_GAP = frozenset({'completion_contract:select_playbooks_and_source', 'target:requested_estimand_unbound'})


def _full_analysis_without_contract(result, requirements) -> bool:
    requirements = requirements or {}
    return (result['status'] == 'partial'
            and 'completion_contract:select_playbooks_and_source' in result['missing']
            and set(result['missing']) <= _CONTRACT_GAP
            and requirements.get('status') == 'verified' and requirements.get('scope') == 'analysis'
            and bool(requirements.get('sources')) and 'sha256' in requirements['sources'][-1])


def _computed_question_request(result, requirements, products, project_root, session_id):
    requirements = requirements or {}
    if (not session_id or requirements.get('scope') != 'question'
            or not _full_analysis_without_contract(result, {**requirements, 'scope': 'analysis'})):
        return None
    from .completion import _DATA_TYPES, _session_result_refs, computed_result

    # Requirement sources only grow when scope/estimands change. The latest substantive
    # message and operations' server-owned command IDs identify this question instead.
    latest = _latest_user_request(project_root, session_id, requirements)
    if latest is None:
        return None
    question, entry, repository = latest
    from .task_requirements import asks_to_finish

    # A plain question answered from a computed result stays quiet: replaying 55 recorded focused
    # questions, 50 would have been resumed for a contract nobody asked for (two more requests each).
    if not asks_to_finish(entry.payload['content']):
        return None
    commands = _question_command_ids(repository, session_id, requirements, entry)
    if not commands:
        return None
    refs = _session_result_refs(project_root, session_id, command_ids=commands)
    if any(computed_result(products, ref, products.load(ref))
           and any(item.artifact_type in _DATA_TYPES for item in products.ancestors(ref)) for ref in refs[:24]):
        return question
    return None


def _focused_question_result(project_root, session_id, requirements, products):
    """Bind a focused answer to receipts on the active request, before any plan exists."""
    from .completion import _result
    from .completion_fit_receipt import fit_delivery, is_fit_question
    from .prefetch_field_evidence import field_delivery, is_field_question
    from .session import EntryRef, _payload_digest
    from ..canonical import sha256_canonical

    if (not requirements or requirements.get('scope') != 'question'
            or requirements.get('status') != 'verified' or requirements.get('estimands')
            or requirements.get('probability_changes')):
        return None
    verified = _latest_user_request(project_root, session_id, requirements)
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
                        'payload_sha256': _payload_digest('turn_input', payload)}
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


def _latest_user_request(project_root, session_id, requirements):
    from pathlib import Path
    from .session import JsonlSessionRepository

    if not session_id:
        return None
    repository = JsonlSessionRepository(Path(project_root) / 'workbench', create=False)
    return verified_user_request(repository, session_id, requirements.get('latest_request') or {})


def verified_user_request(repository, session_id, question):
    from ..canonical import sha256_canonical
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
    from .session import _payload_digest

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
    # A queued substantive question can share a command with earlier work. Its old
    # results do not prove work for the new request; only later continuations qualify.
    if any((entry.idempotency or {}).get('key') == command
           and (entry.idempotency or {}).get('stage') == 'initial_user' for entry in branch[:position]):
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
                    'payload_sha256': _payload_digest('turn_input', payload)}):
            commands.add(current)
    return commands


def delivery_digest(check: dict[str, Any] | None) -> dict[str, Any] | None:
    """The check as an operation result carries it; None when there is no completion contract."""

    if not check or check.get("missing") == ["completion_contract:select_playbooks_and_source"]:
        return None
    return {key: check[key] for key in DIGEST_FIELDS if check.get(key) not in (None, [], {})}


def delivery_lines(digest: dict[str, Any] | None) -> list[str]:
    import json

    if not digest:
        return []
    lines = [f"Delivery check after this operation: {digest['status']}"
             + (f"; missing: {', '.join(digest['missing'][:8])}" if digest.get("missing") else "") + "."]
    if digest.get("next_step"):
        lines.append("Next step: " + str(digest["next_step"]))
    checked = digest.get('criteria_verification')
    if checked:
        rows = checked['requirements']
        unbound = checked['unbound_slots']
        summary = {'status': checked['status'], 'basis_sha256': checked['basis_sha256'],
            'requirements': [{'id': row['id'][:120], 'status': row['status'], 'reason': row['reason'][:240]}
                             for row in rows[:6]],
            'unbound_slots': [{k: v[:100] if isinstance(v, str) else v for k, v in slot.items()} for slot in unbound[:8]],
            'omitted_requirements': max(0, len(rows)-6), 'omitted_unbound_slots': max(0, len(unbound)-8)}
        lines.append('Approved deliverables: ' + json.dumps(summary, ensure_ascii=False))
        lines.append('Use inspect_analysis_completion for the complete bounded requirement/proof report; '
                     'reuse registered evidence. Success flags and free-text claims are not proof.')
    if digest.get("verified_artifacts"):
        lines.append("Verified artifact references (integrity only, not scientific certification): "
                     + json.dumps(digest["verified_artifacts"][:8], ensure_ascii=False)[:3000])
    for key in ("repair_steps", "compose_report", "sensitivity_options", "primary_candidates", "disclosures"):
        if digest.get(key):
            lines.append(f"{key}: " + json.dumps(digest[key], ensure_ascii=False)[:3000])
    lines.append("This is the same check inspect_analysis_completion returns; call it only for its evidence catalog "
                 "or repair steps.")
    return lines

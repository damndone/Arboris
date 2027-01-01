"""Machine completion uses persisted products, never plan step statuses."""
from __future__ import annotations

import asyncio
import importlib
import json
from pathlib import Path

import pytest

from tests.operation_request_fixtures import async_test, tool_request, call_tool, execute_tool
from workbench.artifacts import register_artifact
from workbench.artifacts import sha256_file


def api():
    assert importlib.util.find_spec('workbench.agent.completion') is not None, 'A machine completion owner is required'
    return importlib.import_module('workbench.agent.completion')


def artifact(project, run, name, kind, payload, inputs=(), step='fixture'):
    root = project / 'runs' / run
    path = root / f'{name}.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload), encoding='utf-8')
    index = root / 'artifacts_index.json'
    if not index.exists():
        index.write_text(json.dumps({'artifacts': []}))
    record = register_artifact(root, name, path, kind, step, list(inputs))
    return {'run_id': run, 'artifact_id': name}, record.sha256


def exploration_result(project, source, columns, result, *, foreign=False):
    from workbench.statistical_exploration import ExplorationSpec, SCHEMA_VERSION, exploration_fingerprint

    run, key = source["run_id"], source["artifact_id"]
    records = json.loads((project / "runs" / run / "artifacts_index.json").read_text())["artifacts"]
    digest, = (r["sha256"] for r in records if r["artifact_id"] == key)
    spec = ExplorationSpec(operation=result.get("operation", "tabulate"), selected_columns=columns)
    fingerprint = exploration_fingerprint(digest, spec)
    return artifact(project, run, "statistical_exploration_" + fingerprint[:24], "statistical_exploration", {
        "schema_version": SCHEMA_VERSION, "spec": spec.to_dict(), "fingerprint": fingerprint,
        "source_artifact_id": key, "source_sha256": digest, "result": result,
    }, [] if foreign else [key], step="statistical_exploration")


def fixture(project):
    source, digest = artifact(project, 'r', 'data', 'processed_data', {'rows': 'fixture'})
    main, _ = artifact(project, 'r', 'fit', 'model_result', {
        'model_type': 'ols', 'model_id': 'ols_1', 'nobs': 80,
        'coefficients': {'x': {'estimate': 1.2, 'std_error': .2}},
        'point_estimation_fingerprint': 'a' * 64,
        'analysis_sample_fingerprint': 'c' * 64}, ['data'])
    diagnostic, _ = artifact(project, 'r', 'diag', 'model_diagnostic', {
        'model_id': 'ols_1', 'breusch_pagan': {'p_value': .4},
        'cooks_distance': {'max': .02, 'threshold': .05, 'n_high': 0}}, ['fit'])
    sensitivity, _ = artifact(project, 'r', 'alternate', 'model_result', {
        'model_type': 'ols', 'model_id': 'ols_2', 'nobs': 80,
        'coefficients': {'x': {'estimate': 1.1, 'std_error': .25}},
        'point_estimation_fingerprint': 'b' * 64,
        'analysis_sample_fingerprint': 'c' * 64}, ['data'])
    report, _ = artifact(project, 'r', 'report', 'report', {'sections': [{'text': 'Association with uncertainty and limitations.'}]}, ['fit', 'diag', 'alternate'])
    contract = {'playbooks': ['ols'], 'source': {**source, 'sha256': digest}}
    evidence = {'models': [main], 'diagnostics': [diagnostic], 'sensitivity': [sensitivity], 'report': report}
    return contract, evidence


def test_complete_is_an_evidence_check_not_a_scientific_certificate(tmp_path):
    contract, evidence = fixture(tmp_path)
    result = api().evaluate(tmp_path, contract, evidence)
    assert result['status'] == 'requirements_met'
    assert result['missing'] == []
    assert result['scientific_validity'] == 'not_certified'
    assert all(item['sha256'] for item in result['verified_artifacts'])


@pytest.mark.parametrize('suggest', [False, True])
def test_delivery_prioritizes_a_missing_sensitivity_fit_before_report_composition(tmp_path, suggest):
    from workbench.agent.delivery import delivery_check
    from workbench.agent.plans import Plan, PlanStep
    from workbench.agent.session import JsonlSessionRepository
    from workbench.agent.task_requirements import RequirementBinder

    contract, evidence = fixture(tmp_path)
    (tmp_path / 'runs/r/alternate.json').unlink()
    (tmp_path / 'runs/r/report.json').unlink()
    question = 'Complete the full analysis of the association.'
    repository = JsonlSessionRepository(tmp_path / 'workbench')
    repository.create_session('s', chain_id='c', role='chain')
    repository.append('s', 'message', {'role': 'user', 'content': question})
    plan = Plan('p', 1, 'approved', question, (),
                (PlanStep('sensitivity', 'Fit a comparison', ('model.rerun',)),
                 PlanStep('report', 'Compose the report', ('report.compose',), depends_on=('sensitivity',))),
                ('derive',), approved_version=1, completion=contract, completion_evidence=evidence,
                task_requirements=RequirementBinder(repository).bind('s', None))

    result = delivery_check(tmp_path, plan, suggest=suggest)
    assert result['missing'] == ['ols:sensitivity:distinct_point_estimation', 'report:registered_nonempty']
    assert not result.get('sensitivity_options')
    assert 'compose_report' not in result
    assert 'sensitivity' in result['next_step'] and 'before composing' in result['next_step']


def test_inspection_distinguishes_ambiguous_primary_and_returns_exact_bindings(tmp_path):
    contract, evidence = fixture(tmp_path)
    evidence['models'].append(evidence['sensitivity'][0])
    before = json.dumps(evidence, sort_keys=True)
    result = api().evaluate(tmp_path, contract, evidence, suggest=True)
    assert result['status'] == 'partial'
    assert result['repair_steps'][0]['reason'] == 'ambiguous_primary'
    assert result['repair_steps'][0]['candidates'] == evidence['models']
    catalog = result['evidence_catalog']
    assert {m['ref']['artifact_id'] for m in catalog['models']} == {'fit', 'alternate'}
    main = next(m for m in catalog['models'] if m['ref']['artifact_id'] == 'fit')
    assert main['diagnostics'] == evidence['diagnostics']
    assert json.dumps(evidence, sort_keys=True) == before
    assert 'evidence_catalog' not in api().evaluate(tmp_path, contract, evidence)


def test_inspection_lists_registered_reports_without_guessing_suffixes(tmp_path):
    contract, evidence = fixture(tmp_path)
    actual = evidence['report'].copy()
    evidence['report']['artifact_id'] = 'invented_report_without_suffix'
    result = api().evaluate(tmp_path, contract, evidence, suggest=True)
    assert result['missing'] == ['report:registered_nonempty']
    assert result['evidence_catalog']['reports'] == [{'ref': actual, 'covers_submitted_evidence': True}]
    assert result['repair_steps'][-1]['reason'] == 'unregistered_or_empty_report'
    assert evidence['report']['artifact_id'] == 'invented_report_without_suffix'


def test_inspection_never_suggests_changed_or_foreign_products(tmp_path):
    contract, evidence = fixture(tmp_path)
    (tmp_path / 'runs/r/alternate.json').write_text('{}')
    artifact(tmp_path, 'r', 'foreign_fit', 'model_result', {
        'model_type': 'ols', 'model_id': 'foreign', 'nobs': 80,
        'coefficients': {'x': {'estimate': 10, 'std_error': .1}}})
    result = api().evaluate(tmp_path, contract, evidence, suggest=True)
    assert [m['ref']['artifact_id'] for m in result['evidence_catalog']['models']] == ['fit']
    contract['source']['sha256'] = 'f' * 64
    result = api().evaluate(tmp_path, contract, evidence, suggest=True)
    assert not result['evidence_catalog']['models']
    assert not result['evidence_catalog']['reports']


def test_inspection_catalog_is_bounded_and_does_not_certify_alternatives(tmp_path):
    contract, evidence = fixture(tmp_path)
    for i in range(12):
        artifact(tmp_path, 'r', f'other_{i}', 'model_result', {
            'model_type': 'ols', 'model_id': f'ols_other_{i}', 'nobs': 80,
            'coefficients': {'x': {'estimate': i, 'std_error': .2}}}, ['data'])
    result = api().evaluate(tmp_path, contract, evidence, suggest=True)
    catalog = result['evidence_catalog']
    assert len(catalog['models']) == 8 and catalog['omitted_model_count'] == 6
    assert result['status'] == 'requirements_met'
    assert result['scientific_validity'] == 'not_certified'
    assert all(m['ref'] in evidence['models'] or not m['diagnostics'] for m in catalog['models'])


@pytest.mark.parametrize('playbook,required', [
    ('ols', 'ols'), ('survival', 'survival_cox'), ('panel', 'panel'),
    ('did', 'did'), ('iv', 'iv_2sls'), ('time_series', 'time_series'),
    ('lmm', 'linear_mixed_effects'), ('garch', 'arma_garch'),
])
def test_each_playbook_has_a_model_specific_missing_gate(tmp_path, playbook, required):
    contract, _ = fixture(tmp_path)
    contract['playbooks'] = [playbook]
    result = api().evaluate(tmp_path, contract, {})
    assert result['status'] == 'partial'
    assert any(required in item for item in result['missing'])
    assert any('diagnostic' in item for item in result['missing'])
    assert any('sensitivity' in item for item in result['missing'])


def test_imported_ols_cannot_stand_in_for_cox_lmm_or_time_series(tmp_path):
    contract, evidence = fixture(tmp_path)
    for family in ('survival', 'lmm', 'time_series', 'garch'):
        contract['playbooks'] = [family]
        result = api().evaluate(tmp_path, contract, evidence)
        assert result['status'] == 'partial'
        assert any('model:' in item for item in result['missing'])


def test_changed_bytes_stale_source_and_foreign_diagnostics_are_missing(tmp_path):
    contract, evidence = fixture(tmp_path)
    (tmp_path / 'runs/r/fit.json').write_text('{}')
    result = api().evaluate(tmp_path, contract, evidence)
    assert result['status'] == 'partial' and any('model:' in item for item in result['missing'])
    contract, evidence = fixture(tmp_path / 'other')
    contract['source']['sha256'] = 'f' * 64
    assert 'source:changed_or_unavailable' in api().evaluate(tmp_path / 'other', contract, evidence)['missing']
    contract, evidence = fixture(tmp_path / 'third')
    wrong, _ = artifact(tmp_path / 'third', 'r', 'foreign_diag', 'model_diagnostic', {
        'model_id': 'other', 'breusch_pagan': {'p_value': .4},
        'cooks_distance': {'max': .02, 'n_high': 0}}, ['fit'])
    evidence['diagnostics'] = [wrong]
    assert any('diagnostic' in item for item in api().evaluate(tmp_path / 'third', contract, evidence)['missing'])


def test_same_estimate_with_new_standard_errors_is_not_influence_sensitivity(tmp_path):
    contract, evidence = fixture(tmp_path)
    path = tmp_path / 'runs/r/alternate.json'
    value = json.loads(path.read_text())
    value['point_estimation_fingerprint'] = 'a' * 64
    path.write_text(json.dumps(value))
    # Re-registering an identical id is ambiguous, never an alternate source.
    index_path = tmp_path / 'runs/r/artifacts_index.json'
    index = json.loads(index_path.read_text())
    next(a for a in index['artifacts'] if a['artifact_id'] == 'alternate')['sha256'] = sha256_file(path)
    index_path.write_text(json.dumps(index))
    result = api().evaluate(tmp_path, contract, evidence)
    assert result['status'] == 'partial'
    assert 'ols:sensitivity:distinct_point_estimation' in result['missing']


@pytest.mark.parametrize('bad', ['duplicate', 'path_escape', 'failed_diagnostic', 'unrelated_source', 'empty_report'])
def test_registered_name_or_nonempty_json_is_not_evidence(tmp_path, bad):
    contract, evidence = fixture(tmp_path)
    index_path = tmp_path / 'runs/r/artifacts_index.json'
    index = json.loads(index_path.read_text())
    if bad == 'duplicate':
        index['artifacts'].append(index['artifacts'][1].copy())
    elif bad == 'path_escape':
        index['artifacts'][1]['path'] = '../../outside.json'
    elif bad == 'unrelated_source':
        index['artifacts'][1]['inputs'] = []
    else:
        ref = evidence['diagnostics'][0] if bad == 'failed_diagnostic' else evidence['report']
        path = tmp_path / 'runs/r' / (ref['artifact_id'] + '.json')
        payload = {'model_id': 'ols_1', 'breusch_pagan': {'error': 'unavailable'}, 'cooks_distance': {}} if bad == 'failed_diagnostic' else {'sections': []}
        path.write_text(json.dumps(payload))
        next(a for a in index['artifacts'] if a['artifact_id'] == ref['artifact_id'])['sha256'] = sha256_file(path)
    index_path.write_text(json.dumps(index))
    assert api().evaluate(tmp_path, contract, evidence)['status'] == 'partial'


def test_contract_survives_plan_revision_and_cannot_be_silently_weakened(tmp_path):
    from workbench.agent.plans import Plan, PlanError, PlanStep, merge
    contract, evidence = fixture(tmp_path)
    args = dict(question='q', criteria=[], steps=(PlanStep('a', 'a', ('model.genesis',)),), budget=None, allowed_classes=None)
    plan = merge(None, **args, completion=contract, completion_evidence=evidence)
    updated = merge(plan, **args)
    assert Plan.from_dict(updated.to_dict()).completion == contract
    assert updated.completion_evidence == evidence
    with pytest.raises(PlanError, match='completion'):
        merge(plan, **args, completion={'playbooks': ['lmm'], 'source': contract['source']})
    old = merge(None, **args)
    assert 'completion' not in old.to_dict() and 'completion_evidence' not in old.to_dict()


def test_final_reply_is_replaced_with_visible_missing_items_before_streaming(tmp_path):
    from tests.test_numeric_grounding import _agent
    contract, evidence = fixture(tmp_path)
    evidence['models'] = []
    agent, adapter, repo, events = _agent(tmp_path, ['分析完成。'])
    agent.completion_check = lambda: api().evaluate(tmp_path, contract, evidence)
    answer = asyncio.run(agent.prompt('请做完整分析'))
    from tests.agent_reply_view import unverified
    assert 'OLS: a source-bound primary fit is missing.' in unverified(repo, 's')
    assert '分析完成' not in answer
    assert len(adapter.requests) == 1
    visible = [e.payload for e in events.replay('s') if e.event_type in {'message_update', 'message_end'}]
    assert all('分析完成' not in json.dumps(p, ensure_ascii=False) for p in visible)
    assert repo.get_branch('s')[-1].payload['completion_check']['status'] == 'partial'


def test_no_contract_does_not_silently_certify_a_completion_claim(tmp_path):
    from tests.test_numeric_grounding import _agent
    agent, _, repo, _ = _agent(tmp_path, ['Analysis complete.'])
    agent.completion_check = lambda: api().evaluate(tmp_path, None, None)
    answer = asyncio.run(agent.prompt('Perform the full analysis'))
    from tests.agent_reply_view import unverified
    assert answer == 'Analysis complete.' and unverified(repo, 's') == 'No analysis plan is saved, so completeness was not checked.'


def capability_result(project, name='evidence', *, inputs=('data',), error=None, run='q'):
    from workbench.research_contracts import workflow_fingerprint

    op = 'test.evidence'
    request = {'operation_id': op, 'input_mode': 'frame', 'column_bindings': {'columns': ['x', 'y']}, 'options': {}}
    result = {'operation_id': op, 'result': {'results': [{'statistic': 2.0}]}, **({'error': error} if error else {})}
    source = {'run_id': run, 'artifact_id': inputs[0], 'operation_id': op, 'node_ref': 'stage:source',
              'sha256': sha256_file(project / 'runs' / run / f'{inputs[0]}.json'), 'workflow_id': 'wf',
              'workflow_step_id': name, 'workflow_step_fingerprint': 'sha256:' + 'b' * 64}
    payload = {'schema_version': 'workbench.workflow.capability/v1', 'request': request, 'source': source,
               'request_fingerprint': workflow_fingerprint(request), 'result_schema': 'test.evidence/v1',
               'result': result, 'result_sha256': workflow_fingerprint(result).removeprefix('sha256:')}
    return artifact(project, run, name, 'workflow_capability_result', payload, inputs, step=op)[0]


def operation_record(project, session, *, outputs, target=None, status='completed', record='oprec_a'):
    root = project / 'workbench' / 'operation-records'
    root.mkdir(parents=True, exist_ok=True)
    row = {'record_type': 'state', 'record_id': record, 'operation_id': 'operation.multi_step', 'operation_version': 'v1', 'proposal_id': 'p',
           'proposal_revision': 1, 'proposal_fingerprint': 'f', 'agent_session_id': session, 'chain_id': 'c',
           'target': target or {}, 'actor_type': 'user', 'status': status, 'outputs': outputs,
           'created_at': '2026-11-01T00:00:00+00:00', 'updated_at': '2026-11-01T00:00:00+00:00'}
    (root / f'{record}.jsonl').write_text(json.dumps(row) + '\n', encoding='utf-8')


def question_contract(project):
    source, digest = artifact(project, 'q', 'data', 'processed_data', {'fixture': 'table'})
    return {'scope': 'question', 'playbooks': [], 'source': {**source, 'sha256': digest}}


def checked_question(project, contract, evidence=None, *, session='s1'):
    derived, notes = api().derive_evidence(project, contract, evidence, session_id=session)
    return api().evaluate(project, contract, derived), notes


def test_a_capability_result_is_a_computed_result_for_a_question(tmp_path):
    contract = question_contract(tmp_path)
    result = capability_result(tmp_path)
    assert api().evaluate(tmp_path, contract, {'results': [result]})['status'] == 'requirements_met'


def test_a_failed_capability_result_does_not_answer_a_question(tmp_path):
    contract = question_contract(tmp_path)
    result = capability_result(tmp_path, error='singular matrix')
    assert api().evaluate(tmp_path, contract, {'results': [result]})['missing'] == ['question:computed_source_bound_result']


def test_a_question_binds_what_this_conversation_computed_from_its_source(tmp_path):
    contract = question_contract(tmp_path)
    result = capability_result(tmp_path)
    operation_record(tmp_path, 's1', outputs={'post_estimation_results': [{**result, 'artifact_type': 'workflow_capability_result'}]})
    check, notes = checked_question(tmp_path, contract)
    assert check['status'] == 'requirements_met' and 'results' in notes['bound_by_workbench']


def test_a_question_binds_a_step_result_named_only_by_its_id(tmp_path):
    contract = question_contract(tmp_path)
    summary, _ = exploration_result(tmp_path, contract['source'], ('group',), {'rows': [{'count': 7}]})
    operation_record(tmp_path, 's1', outputs={'artifact_ids': [summary['artifact_id']]}, target={'run_id': 'q'})
    assert checked_question(tmp_path, contract)[0]['status'] == 'requirements_met'


@pytest.mark.parametrize('session,status', [('another', 'completed'), ('s1', 'failed')])
def test_a_question_does_not_bind_another_conversation_or_a_failed_operation(tmp_path, session, status):
    contract = question_contract(tmp_path)
    result = capability_result(tmp_path)
    operation_record(tmp_path, session, status=status, outputs={'post_estimation_results': [result]})
    assert checked_question(tmp_path, contract)[0]['missing'] == ['question:computed_source_bound_result']


def test_a_question_does_not_bind_a_result_from_another_dataset(tmp_path):
    contract = question_contract(tmp_path)
    artifact(tmp_path, 'q', 'other', 'processed_data', {'fixture': 'different'})
    result = capability_result(tmp_path, inputs=('other',))
    operation_record(tmp_path, 's1', outputs={'post_estimation_results': [result]})
    assert checked_question(tmp_path, contract)[0]['missing'] == ['question:computed_source_bound_result']


def test_a_question_keeps_a_named_result_that_fails_rather_than_replacing_it(tmp_path):
    contract = question_contract(tmp_path)
    good = capability_result(tmp_path)
    bad = capability_result(tmp_path, 'failed', error='singular matrix')
    operation_record(tmp_path, 's1', outputs={'post_estimation_results': [good]})
    assert checked_question(tmp_path, contract, {'results': [bad]})[0]['missing'] == ['question:computed_source_bound_result']


def test_a_bound_result_does_not_stand_in_for_a_causal_target(tmp_path):
    contract = {**question_contract(tmp_path), 'target': {'estimand': 'ATE', 'outcome': 'y', 'treatment': 't'}}
    result = capability_result(tmp_path)
    operation_record(tmp_path, 's1', outputs={'post_estimation_results': [result]})
    assert 'target:computed_estimand_not_bound' in checked_question(tmp_path, contract)[0]['missing']


def test_a_question_without_a_session_binds_nothing(tmp_path):
    contract = question_contract(tmp_path)
    result = capability_result(tmp_path)
    operation_record(tmp_path, 's1', outputs={'post_estimation_results': [result]})
    assert checked_question(tmp_path, contract, session=None)[0]['missing'] == ['question:computed_source_bound_result']


def test_focused_question_verifies_its_result_without_an_unrequested_model(tmp_path):
    source, digest = artifact(tmp_path, 'q', 'data', 'processed_data', {'fixture': 'category table'})
    result, _ = exploration_result(tmp_path, source, ('colour',), {
            'operation': 'tabulate', 'rows': [{'value': 'red', 'count': 7}, {'value': 'blue', 'count': 3}]})
    contract = {'scope': 'question', 'playbooks': [], 'source': {**source, 'sha256': digest}}
    check = api().evaluate(tmp_path, contract, {'results': [result]})
    assert check['status'] == 'requirements_met' and check['scope'] == 'question'
    assert api().verification_view(check)['status'] == 'verified'
    assert api().evaluate(tmp_path, contract, {})['status'] == 'partial'
    (tmp_path / f"runs/q/{result['artifact_id']}.json").write_text('{}')
    assert api().evaluate(tmp_path, contract, {'results': [result]})['status'] == 'partial'


def test_focused_scope_cannot_satisfy_a_full_analysis_request(tmp_path):
    checked = api().enforce_request_scope({'scope': 'question', 'status': 'requirements_met', 'missing': []},
                                         'Perform the full analysis, diagnostics and report.')
    assert checked['status'] == 'partial'
    assert checked['missing'] == ['task_scope:full_analysis_required']
    contract, evidence = fixture(tmp_path)
    assert api().evaluate(tmp_path, contract, {'models': evidence['models']})['status'] == 'partial'


@pytest.mark.parametrize('problem', ['foreign', 'failed', 'missing', 'empty'])
def test_focused_question_rejects_bad_evidence_even_alongside_a_valid_result(tmp_path, problem):
    source, digest = artifact(tmp_path, 'q', 'data', 'processed_data', {})
    valid, _ = exploration_result(tmp_path, source, ('valid',), {'operation': 'tabulate', 'rows': [{'count': 3}]})
    payload = {'operation': 'tabulate'}
    if problem == 'failed':
        payload['status'] = 'failed'
    if problem == 'empty':
        payload = {}
    invalid, _ = exploration_result(tmp_path, source, ('invalid',), payload, foreign=problem == 'foreign')
    if problem == 'missing':
        invalid['artifact_id'] = 'absent'
    contract = {'scope': 'question', 'playbooks': [], 'source': {**source, 'sha256': digest}}
    assert api().evaluate(tmp_path, contract, {'results': [valid, invalid]})['status'] == 'partial'


def test_focused_question_offline_turn_preserves_answer_and_cannot_downgrade_full_request(tmp_path):
    from tests.test_numeric_grounding import _agent
    source, digest = artifact(tmp_path, 'q', 'data', 'processed_data', {})
    result, _ = exploration_result(tmp_path, source, ('group',), {'operation': 'tabulate', 'rows': [{'count': 3}]})
    contract = {'scope': 'question', 'playbooks': [], 'source': {**source, 'sha256': digest}}
    for question, allowed in [('Classify this variable.', True), ('Perform the full analysis.', False)]:
        agent, _, repo, _ = _agent(tmp_path / str(allowed), ['Answer: categorical. FINAL ANSWER: categorical'])
        agent.completion_check = lambda: api().evaluate(tmp_path, contract, {'results': [result]})
        answer = asyncio.run(agent.prompt(question))
        from tests.agent_reply_view import latest_reply_view
        assert (latest_reply_view(repo, 's')['status'] == 'verified') == allowed
        if allowed:
            assert 'FINAL ANSWER: categorical' in answer


def test_question_contract_schema_is_explicit_and_does_not_change_legacy_analysis():
    from jsonschema import Draft202012Validator
    validator = Draft202012Validator(api().CONTRACT_SCHEMA)
    source = {'run_id': 'r', 'artifact_id': 'data', 'sha256': 'a' * 64}
    assert validator.is_valid({'scope': 'question', 'playbooks': [], 'source': source})
    assert not validator.is_valid({'playbooks': [], 'source': source})
    assert not validator.is_valid({'scope': 'question', 'playbooks': ['ols'], 'source': source})


def test_question_contract_roundtrips_through_the_actual_plan_tools(tmp_path):
    from tests.test_read_only_analysis import _Fixture
    source, digest = artifact(tmp_path, 'q', 'data', 'processed_data', {})
    result, _ = exploration_result(tmp_path, source, ('group',), {'operation': 'tabulate', 'rows': [{'count': 3}]})
    runtime = _Fixture(tmp_path / 'runtime')
    runtime.orchestrator.context_provider.project_root = tmp_path
    runtime.repository.append('chain-session', 'message', {'role': 'user', 'content': 'Classify the variable.'})
    registry = runtime.orchestrator.tool_registry('chain-a')
    call = tool_request(
        'plan', 'update_plan',
        {
            'question': 'Classify the variable.',
            'steps': [{'step_id': 'summary', 'title': 'Tabulate', 'operation_ids': ['statistical.explore']}],
            'completion': {'scope': 'question', 'playbooks': [], 'source': source},
            'completion_evidence': {'results': [result]},
        },
    )
    saved = execute_tool(registry, call, session_id='chain-session')
    assert saved.ok and saved.output['saved'], saved
    assert saved.output['plan']['completion']['source']['sha256'] == digest
    check = call_tool(registry, 'check', 'inspect_analysis_completion', {}, session_id='chain-session')
    assert check.ok and check.output['status'] == 'requirements_met', check


def test_model_cannot_reword_a_full_user_request_into_a_question_contract(tmp_path):
    from tests.test_read_only_analysis import _Fixture
    runtime = _Fixture(tmp_path)
    runtime.repository.append('chain-session', 'message', {'role': 'user', 'content': 'Perform the full analysis.'})
    registry = runtime.orchestrator.tool_registry('chain-a')
    saved = call_tool(registry, 'plan', 'update_plan', {
        'question': 'Only classify a variable.',
        'steps': [{'step_id': 'summary', 'title': 'Tabulate', 'operation_ids': ['statistical.explore']}],
        'completion': {
            'scope': 'question',
            'playbooks': [],
            'source': {'run_id': runtime.run_id, 'artifact_id': runtime.artifact_id},
        },
    }, session_id='chain-session')
    assert saved.ok and not saved.output['saved']
    assert 'task_scope:full_analysis_required' in saved.output['error']


@pytest.mark.parametrize('estimand,matching', [('ATT', True), ('ATC', False), ('ATE', False)])
def test_delivery_binds_the_requested_estimand_not_an_approximate_regression(tmp_path, estimand, matching):
    source, digest = artifact(tmp_path, 'r', 'data', 'processed_data', {})
    matched, _ = artifact(tmp_path, 'r', 'matched', 'p7_analysis', {
        'schema_version': 'workbench.workflow.p7-pack/v1',
        'source': {'operation_id': 'matching.att', 'sha256': digest},
        'result': {'operation_id': 'matching.att', 'status': 'completed',
                   'result': {'estimand': 'ATT', 'att': .4, 'causal_claim_eligible': True,
                              'matching_policy': {'outcome_column': 'y', 'treatment_column': 'treated'}}}}, ['data'])
    contract = {'scope': 'question', 'playbooks': [], 'source': {**source, 'sha256': digest},
                'target': {'estimand': estimand, 'outcome': 'y', 'treatment': 'treated'}}
    checked = api().evaluate(tmp_path, contract, {'results': [matched]})
    assert (checked['status'] == 'requirements_met') == matching
    _, evidence = fixture(tmp_path / 'ols')
    ols_contract, _ = fixture(tmp_path / 'ols')
    ols_contract['target'] = contract['target']
    assert api().evaluate(tmp_path / 'ols', ols_contract, evidence)['status'] == 'partial'


def test_request_for_atc_cannot_be_downgraded_by_omitting_the_target():
    checked = api().enforce_request_scope({'status': 'requirements_met', 'missing': []}, 'Estimate the ATC.')
    assert checked['status'] == 'partial' and 'target:requested_estimand_unbound' in checked['missing']


def test_full_analysis_report_must_cover_its_target_result_too(tmp_path):
    contract, evidence = fixture(tmp_path)
    matched, _ = artifact(tmp_path, 'r', 'matched', 'p7_analysis', {
        'schema_version': 'workbench.workflow.p7-pack/v1',
        'source': {'operation_id': 'matching.att', 'sha256': contract['source']['sha256']},
        'result': {'operation_id': 'matching.att', 'status': 'completed', 'result': {
            'estimand': 'ATT', 'att': .4, 'causal_claim_eligible': True,
            'matching_policy': {'outcome_column': 'y', 'treatment_column': 'treated'}}}}, ['data'])
    contract['target'] = {'estimand': 'ATT', 'outcome': 'y', 'treatment': 'treated'}
    evidence['results'] = [matched]
    assert api().evaluate(tmp_path, contract, evidence)['missing'] == ['report:result_sources']
    catalog = api().evaluate(tmp_path, contract, evidence, suggest=True)['evidence_catalog']
    assert catalog['reports'] == [{'ref': evidence['report'], 'covers_submitted_evidence': False}], (
        'Use the same report coverage rule for the catalog and final gate, including target results'
    )
    derived, notes = api().derive_evidence(tmp_path, contract, evidence)
    assert derived['results'] == [matched]
    assert {**matched, 'role': 'diagnostic'} in notes['compose_report']['spec']['result_refs']


def test_product_registration_and_plan_tool_share_the_final_gate(tmp_path):
    from tests.test_read_only_analysis import _Fixture
    contract, evidence = fixture(tmp_path / 'project')
    f = _Fixture(tmp_path / 'runtime')
    f.orchestrator.context_provider.project_root = tmp_path / 'project'
    f.repository.append('chain-session', 'message', {
        'role': 'user', 'content': 'Complete the source-bound linear analysis.'})
    registry = f.orchestrator.tool_registry('chain-a')
    call = tool_request(
        'plan', 'update_plan',
        {
            'question': 'Complete the source-bound linear analysis',
            'steps': [{'step_id': 'fit', 'title': 'Fit', 'operation_ids': ['model.genesis']}],
            'completion': contract,
            'completion_evidence': evidence,
        },
    )
    result = execute_tool(registry, call, session_id='chain-session')
    assert result.ok and result.output['saved']
    check = tool_request('check', 'inspect_analysis_completion', {})
    result = execute_tool(registry, check, session_id='chain-session')
    assert result.ok and result.output['status'] == 'requirements_met'
    assert result.output['criteria_not_machine_checked'] is True
    assert f.orchestrator._chain('chain-a')[1].completion_check()['status'] == 'requirements_met'
    assert not execute_tool(registry, check, session_id='wrong').ok


def test_high_influence_requires_a_changed_sample_not_just_different_controls(tmp_path):
    contract, evidence = fixture(tmp_path)
    path = tmp_path / 'runs/r/diag.json'
    value = json.loads(path.read_text())
    value['cooks_distance']['n_high'] = 3
    path.write_text(json.dumps(value))
    index_path = tmp_path / 'runs/r/artifacts_index.json'
    index = json.loads(index_path.read_text())
    next(a for a in index['artifacts'] if a['artifact_id'] == 'diag')['sha256'] = sha256_file(path)
    index_path.write_text(json.dumps(index))
    result = api().evaluate(tmp_path, contract, evidence)
    assert 'ols:sensitivity:influence_sample_comparison' in result['missing']


def test_tool_call_narration_cannot_claim_a_missing_model_complete(tmp_path):
    from tests.test_numeric_grounding import _agent, INSPECT
    agent, adapter, repo, events = _agent(tmp_path, [INSPECT, 'Analysis complete.'])
    agent.completion_check = lambda: api().evaluate(tmp_path, None, None)
    answer = asyncio.run(agent.prompt('Perform the analysis'))
    from tests.agent_reply_view import unverified
    assert unverified(repo, 's') == 'No analysis plan is saved, so completeness was not checked.' and answer == 'Analysis complete.'
    assert len(adapter.requests) == 2


M0_ROOT = Path(__file__).parent / 'fixtures' / 'agent_completion'
M0_CASES = json.loads((M0_ROOT / 'manifest.json').read_text())


@pytest.mark.parametrize('case', M0_CASES, ids=lambda case: case['task'])
def test_m0_original_failures_replay_without_provider_or_heldout(tmp_path, case):
    import gzip
    import hashlib
    import shutil
    from tests.test_numeric_grounding import _agent
    project = tmp_path / 'original-project'
    shutil.copytree(M0_ROOT / case['task'] / 'project', project)
    # Large raw recordings are losslessly packed in Git. Always expand the
    # archive, even when this checkout retains its original local raw copy.
    for relative, digest in case.get('packed_files', {}).items():
        assert sha256_file(project / relative) == digest
    for packed in project.rglob('*.gz'):
        packed.with_suffix('').write_bytes(gzip.decompress(packed.read_bytes()))
    for relative, digest in case['files'].items():
        assert sha256_file(project / relative) == digest
    raw = (M0_ROOT / case['task'] / 'final-entry.json').read_text().rstrip('\n')
    assert hashlib.sha256(raw.encode()).hexdigest() == case['final_entry_sha256']
    original = json.loads(raw)['payload']['content']
    result = api().evaluate(project, case['contract'], case['evidence'])
    assert result['status'] == 'partial'
    assert not any(item.startswith('source:') for item in result['missing'])
    expected = {'ols': 'ols:sensitivity:', 'survival': 'survival:model:survival_cox',
                'lmm': 'lmm:model:linear_mixed_effects', 'time_series': 'time_series:diagnostics:',
                'garch': 'garch:sensitivity:', 'iv': 'iv:sensitivity:'}[case['playbook']]
    assert any(item.startswith(expected) for item in result['missing'])
    agent, adapter, repo, events = _agent(tmp_path, [original])
    agent.completion_check = lambda: api().evaluate(project, case['contract'], case['evidence'])
    answer = asyncio.run(agent.prompt('请汇报这项完整分析的完成情况', budget={'max_steps': 1}))
    from tests.agent_reply_view import unverified
    assert unverified(repo, 's')
    assert len(adapter.requests) == 1
    assert all('分析完成' not in json.dumps(e.payload, ensure_ascii=False) for e in events.replay('s')
               if e.event_type in {'message_update', 'message_end'})
    assert repo.get_branch('s')[-1].payload['completion_check']['status'] == 'partial'


@async_test
async def test_resume_rechecks_products_before_publishing_an_old_final_payload(tmp_path, monkeypatch):
    from tests.test_agent_core_restart import setup, ProcessLost
    from tests.test_numeric_grounding import ScriptedAdapter

    contract, evidence = fixture(tmp_path / 'project')
    core, store, _ = setup(tmp_path, ScriptedAdapter(['Analysis complete.']))
    core.completion_check = lambda: api().evaluate(tmp_path / 'project', contract, evidence)
    async def lost(*args, **kwargs):
        raise ProcessLost()
    monkeypatch.setattr(core, '_finish_assistant', lost)
    with pytest.raises(ProcessLost):
        await core.prompt('Perform the analysis', budget={'max_steps': 2, 'timeout_s': 30})
    [record] = store.list_active()
    (tmp_path / 'project/runs/r/fit.json').write_text('{}')
    adapter = ScriptedAdapter([])
    resumed, fresh, repo = setup(tmp_path, adapter, create=False)
    resumed.completion_check = lambda: api().evaluate(tmp_path / 'project', contract, evidence)
    answer = await resumed.resume(record.turn_id)
    from tests.agent_reply_view import unverified
    assert unverified(repo, 'session-a')
    assert not adapter.requests and fresh.get(record.turn_id).steps_used == 1
    last = [e for e in repo.get_branch('session-a') if e.entry_type == 'message'][-1]
    assert last.payload['completion_check']['status'] == 'partial'
    visible = [e.payload for e in resumed.events.replay('session-a') if e.event_type == 'message_end']
    assert visible and answer == 'Analysis complete.'


def test_completion_tool_output_has_a_fixed_bound_even_with_maximum_references(tmp_path):
    contract, evidence = fixture(tmp_path)
    for i in range(24):
        ref, _ = artifact(tmp_path, 'r', 'diagnostic-' + str(i) + 'x' * 180, 'model_diagnostic', {
            'model_id': 'ols_1', 'breusch_pagan': {'p_value': .4},
            'cooks_distance': {'max': .02, 'n_high': 0}}, ['fit'])
        evidence.setdefault('diagnostics', []).append(ref)
    evidence['diagnostics'] = evidence['diagnostics'][-24:]
    result = api().evaluate(tmp_path, contract, evidence)
    assert len(json.dumps(result).encode()) < 12_000
    assert len(result['verified_artifacts']) <= 8
    assert result['verified_artifact_count'] > len(result['verified_artifacts'])



@async_test
async def test_terminal_checkpoint_recovery_does_not_reissue_stale_completion(tmp_path, monkeypatch):
    from tests.test_agent_core_restart import setup, ProcessLost
    from tests.test_numeric_grounding import ScriptedAdapter
    contract, evidence = fixture(tmp_path / 'project')
    core, store, _ = setup(tmp_path, ScriptedAdapter(['Analysis complete.']))
    core.completion_check = lambda: api().evaluate(tmp_path / 'project', contract, evidence)
    original = store.transition
    def lost(turn_id, status, **kwargs):
        if status == 'completed':
            raise ProcessLost()
        return original(turn_id, status, **kwargs)
    monkeypatch.setattr(store, 'transition', lost)
    with pytest.raises(ProcessLost):
        await core.prompt('Perform the analysis', budget={'max_steps': 1, 'timeout_s': 30})
    [record] = store.list_active()
    (tmp_path / 'project/runs/r/fit.json').write_text('{}')
    adapter = ScriptedAdapter([])
    resumed, fresh, repo = setup(tmp_path, adapter, create=False)
    resumed.completion_check = lambda: api().evaluate(tmp_path / 'project', contract, evidence)
    await resumed.resume(record.turn_id)
    from tests.agent_reply_view import unverified
    assert unverified(repo, 'session-a')
    assert not adapter.requests and fresh.get(record.turn_id).steps_used == 1


def test_source_receipt_is_discoverable_without_reading_or_guessing_file_paths(tmp_path):
    from tests.test_read_only_analysis import _Fixture
    contract, _ = fixture(tmp_path / 'project')
    f = _Fixture(tmp_path / 'runtime')
    f.orchestrator.context_provider.project_root = tmp_path / 'project'
    source = {k: v for k, v in contract['source'].items() if k != 'sha256'}
    call = tool_request('source', 'inspect_analysis_completion', {'source': source})
    result = execute_tool(f.orchestrator.tool_registry('chain-a'), call, session_id='chain-session')
    assert result.ok and result.output['source'] == contract['source']
    assert 'rows' not in json.dumps(result.output)


def test_invalid_source_contract_does_not_freeze_an_unrepairable_plan(tmp_path):
    from tests.test_read_only_analysis import _Fixture
    contract, _ = fixture(tmp_path / 'project')
    contract['source']['sha256'] = 'f' * 64
    f = _Fixture(tmp_path / 'runtime')
    f.orchestrator.context_provider.project_root = tmp_path / 'project'
    call = tool_request(
        'plan', 'update_plan',
        {
            'question': 'q',
            'completion': contract,
            'steps': [{'step_id': 'fit', 'title': 'Fit', 'operation_ids': ['model.genesis']}],
        },
    )
    result = execute_tool(f.orchestrator.tool_registry('chain-a'), call, session_id='chain-session')
    # The registered dataset's sha256 is bound (since v1.9.1), so a wrong value cannot freeze an
    # unrepairable plan: what is saved is the real source. An unregistered source is still refused
    # (test_an_unregistered_source_is_still_refused_with_a_way_forward).
    assert result.ok and result.output['saved']
    saved = f.orchestrator.plan_store.current('chain-session')
    assert saved.completion['source']['sha256'] != 'f' * 64
    assert saved.completion['source']['sha256'] == fixture(tmp_path / 'project2')[0]['source']['sha256']


def test_human_can_explicitly_correct_completion_contract_with_new_approval(tmp_path):
    from dataclasses import replace
    from fastapi.testclient import TestClient
    from workbench.app import app
    from tests.test_agent_plan_controls import fixture as plan_fixture
    root, repo, store, plan = plan_fixture(tmp_path)
    contract, evidence = fixture(root)
    store.save('session-a', replace(plan, completion=contract, completion_evidence=evidence))
    with TestClient(app) as client:
        assert client.post('/agent/sessions/session-a/plan/approve', params={'project_root': str(root)},
                           json={'version': plan.version}).status_code == 200
        corrected = {**contract, 'playbooks': ['survival']}
        response = client.patch('/agent/sessions/session-a/plan', params={'project_root': str(root)},
                                json={'version': plan.version, 'completion': corrected})
    assert response.status_code == 200, response.text
    revised = response.json()['plan']
    assert revised['completion'] == corrected and revised['status'] == 'needs_approval'
    assert 'completion_evidence' not in revised
    assert store.current('session-a').completion == corrected


def test_single_result_answers_and_ordinary_tool_narration_do_not_require_full_analysis(tmp_path):
    from tests.test_numeric_grounding import _agent, INSPECT
    agent, _, _, events = _agent(tmp_path, [INSPECT, 'The available p value is 0.098.'])
    agent.completion_check = lambda: api().evaluate(tmp_path, None, None)
    answer = asyncio.run(agent.prompt('What p value was returned?'))
    assert answer == 'The available p value is 0.098.'
    assert 'partial' not in json.dumps([e.payload for e in events.replay('s') if e.event_type == 'message_end'])


@pytest.mark.parametrize('claim', ['全部完成。', '已完成全部分析。', 'I have finished the analysis.',
                                  'All requested analyses have been completed.', 'Everything is done.'])
def test_completion_phrasings_cannot_bypass_missing_contract(tmp_path, claim):
    from tests.test_numeric_grounding import _agent
    agent, _, repo, _ = _agent(tmp_path, [claim])
    agent.completion_check = lambda: api().evaluate(tmp_path, None, None)
    answer = asyncio.run(agent.prompt('Please perform the full analysis'))
    from tests.agent_reply_view import unverified
    assert answer == claim and unverified(repo, 's')


def test_completed_single_operation_is_not_a_full_analysis_claim(tmp_path):
    from tests.test_numeric_grounding import _agent
    agent, _, _, _ = _agent(tmp_path, ['导入全部完成。'])
    agent.completion_check = lambda: api().evaluate(tmp_path, None, None)
    assert asyncio.run(agent.prompt('导入完成了吗？')) == '导入全部完成。'


def test_active_incomplete_plan_also_blocks_generic_done_after_continue(tmp_path):
    from tests.test_numeric_grounding import _agent
    contract, evidence = fixture(tmp_path / 'project')
    evidence['models'] = []
    agent, _, repo, _ = _agent(tmp_path, ['全部完成。'])
    agent.completion_check = lambda: api().evaluate(tmp_path / 'project', contract, evidence)
    answer = asyncio.run(agent.prompt('继续'))
    from tests.agent_reply_view import unverified
    assert answer == '全部完成。' and unverified(repo, 's')


@async_test
async def test_recovering_the_same_partial_answer_does_not_duplicate_the_notice(tmp_path, monkeypatch):
    from tests.test_agent_core_restart import setup, ProcessLost
    from tests.test_numeric_grounding import ScriptedAdapter
    contract, evidence = fixture(tmp_path / 'project')
    evidence['models'] = []
    core, store, _ = setup(tmp_path, ScriptedAdapter(['Analysis complete.']))
    core.completion_check = lambda: api().evaluate(tmp_path / 'project', contract, evidence)
    async def lost(*args, **kwargs):
        raise ProcessLost()
    monkeypatch.setattr(core, '_finish_assistant', lost)
    with pytest.raises(ProcessLost):
        await core.prompt('Perform the full analysis', budget={'max_steps': 1, 'timeout_s': 30})
    [record] = store.list_active()
    adapter = ScriptedAdapter([])
    resumed, _, repo = setup(tmp_path, adapter, create=False)
    resumed.completion_check = lambda: api().evaluate(tmp_path / 'project', contract, evidence)
    answer = await resumed.resume(record.turn_id)
    from tests.agent_reply_view import unverified
    assert 'Partially complete' not in answer and unverified(repo, 'session-a')
    assert not adapter.requests


@pytest.mark.parametrize('given', ['missing', 'one_digit_off'])
def test_the_source_sha256_is_bound_from_the_registered_dataset(tmp_path, given):
    # Free-route no-thinking round (panel_fe): one miscopied hex digit refused every plan to the end.
    from tests.test_read_only_analysis import _Fixture
    contract, evidence = fixture(tmp_path / 'project')
    truth = contract['source']['sha256']
    source = {k: v for k, v in contract['source'].items() if k != 'sha256'}
    if given == 'one_digit_off':
        source['sha256'] = truth[:10] + ('0' if truth[10] != '0' else '1') + truth[11:]
    f = _Fixture(tmp_path / 'runtime')
    f.orchestrator.context_provider.project_root = tmp_path / 'project'
    f.repository.append('chain-session', 'message', {
        'role': 'user', 'content': 'Complete the source-bound linear analysis.'})
    registry = f.orchestrator.tool_registry('chain-a')
    call = tool_request(
        'plan', 'update_plan',
        {
            'question': 'Complete the source-bound linear analysis',
            'steps': [{'step_id': 'fit', 'title': 'Fit', 'operation_ids': ['model.genesis']}],
            'completion': {**contract, 'source': source},
            'completion_evidence': evidence,
        },
    )
    result = execute_tool(registry, call, session_id='chain-session')
    assert result.ok and result.output['saved'], result
    assert result.output['plan']['completion']['source']['sha256'] == truth
    if given == 'one_digit_off':
        assert 'differed in 1 of 64' in result.output['workbench_notes'][0]
    check = tool_request('check', 'inspect_analysis_completion', {})
    checked = execute_tool(registry, check, session_id='chain-session').output
    assert checked['status'] == 'requirements_met' and checked['missing'] == []


def test_an_unregistered_source_is_still_refused_with_a_way_forward(tmp_path):
    from tests.test_read_only_analysis import _Fixture
    contract, evidence = fixture(tmp_path / 'project')
    f = _Fixture(tmp_path / 'runtime')
    f.orchestrator.context_provider.project_root = tmp_path / 'project'
    registry = f.orchestrator.tool_registry('chain-a')
    call = tool_request(
        'plan', 'update_plan',
        {
            'question': 'q',
            'steps': [{'step_id': 'fit', 'title': 'Fit', 'operation_ids': ['model.genesis']}],
            'completion': {**contract, 'source': {'run_id': 'r', 'artifact_id': 'no_such_dataset'}},
        },
    )
    result = execute_tool(registry, call, session_id='chain-session')
    assert 'not a registered dataset' in json.dumps(result.output if result.ok else result.error_details)


def test_a_delivery_decision_reads_the_current_user_once_and_refreshes_on_the_next_question(tmp_path, monkeypatch):
    from workbench.agent import delivery
    from workbench.agent.session import JsonlSessionRepository
    from workbench.agent.task_requirements import RequirementBinder

    repository = JsonlSessionRepository(tmp_path / "workbench")
    repository.create_session("s", chain_id="c", role="chain")
    read, seen = delivery.verified_user_request, []

    def record(*args):
        latest = read(*args)
        seen.append(latest[1].payload["content"])
        return latest

    monkeypatch.setattr(delivery, "verified_user_request", record)
    requirements = None
    questions = ["Compare the two group means.", "Now show the standard deviation."]
    for i, text in enumerate(questions):
        repository.append("s", "message", {"role": "user", "content": text, "command_id": str(i)})
        requirements = RequirementBinder(repository).bind("s", requirements)
        result = delivery.delivery_check(tmp_path, None, session_id="s", requirements=requirements)
        assert result["status"] == "partial"
    assert seen == questions, "Verify one user request per decision without reusing an earlier command"

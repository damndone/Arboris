"""A notice agrees with the receipts: what exists without qualifying is described, not called missing."""
import json
import re
import shutil
from pathlib import Path

import pytest

from tests.test_agent_completion import artifact
from tests.test_agent_completion_binding import FAMILIES, _check
from tests.test_agent_completion_sensitivity import _keep, _offered, _run_option, fitted  # noqa: F401
from tests.test_agent_completion_survival import build_native_products
from workbench.agent import completion, delivery
from workbench.agent.completion import evaluate, partial_notice, verification_view
from workbench.agent.completion_present import DIAGNOSTIC_CONTENT, closest_report, present_label, same_estimation

AGENT = Path(completion.__file__).parent
CODE = re.compile(r"""f?['"]((?:question|target|task_scope|task_requirements|plan|source|report|completion_contract|"""
                  r"""method_choice|field_measurement_level|outcome):[a-z_]*)""")
GENERIC = {'en': 'One requirement is not verified.', 'zh': '有一项要求还没有核验。'}


def label(code, language='en', present=None):
    return completion._missing_label(code, language, present)


def raised_codes():
    found = {code for path in AGENT.glob('*.py') for code in CODE.findall(path.read_text())}
    receipts = (AGENT / 'completion_fit_receipt.py').read_text()
    found |= {'question:fit_' + reason for reason in re.findall(r'_partial\("([a-z_]+)"', receipts)}
    return sorted(code for code in found if not code.endswith((':', ':step', 'fit_')))


@pytest.mark.parametrize('language', ['en', 'zh'])
def test_every_code_the_check_raises_has_its_own_wording(language):
    codes = raised_codes()
    assert {'question:fit_registered_result', 'question:answer_numbers_unverified', 'source:changed_or_unavailable'} <= set(codes)
    assert not [code for code in codes if label(code, language) == GENERIC[language]]


@pytest.mark.parametrize('code', ['field_measurement_level:harvest_grade', 'question:something_new', 'unheard_of:requirement'])
def test_a_requirement_without_a_playbook_is_never_a_sensitivity_comparison(code):
    assert 'sensitivity' not in label(code) and '敏感性' not in label(code, 'zh')
    assert 'unheard_of' not in label(code)


def test_a_variable_type_notice_names_the_variable():
    assert label('field_measurement_level:harvest_grade') == 'The data does not yet establish the variable type of harvest_grade.'
    assert 'harvest_grade' in label('field_measurement_level:harvest_grade', 'zh')


def test_every_playbook_says_what_its_diagnostics_must_hold():
    assert set(DIAGNOSTIC_CONTENT) == {*completion.PLAYBOOKS, completion.OUTCOME_FAMILY}


@pytest.fixture(scope='module')
def products(tmp_path_factory):
    return build_native_products(tmp_path_factory.mktemp('notices'), FAMILIES)


def copy_with_report(products, tmp_path, cited):
    project, contract, evidence = products
    copy = tmp_path / 'copy'
    shutil.copytree(project, copy)
    run = evidence['models'][0]['run_id']
    refs = [ref for role in cited for ref in evidence[role]]
    inputs = [ref['artifact_id'] for ref in refs if ref['run_id'] == run]
    artifact(copy, run, 'short_collection', 'report_collection', {'schema_version': 'workflow-report-collection.v1',
             'status': 'completed', 'steps': {'memo': {'result': {'value': 1}}}}, inputs=inputs)
    artifact(copy, run, 'short_report', 'report', {'sections': [{'title': 'Memo'}]}, inputs=['short_collection'])
    return copy, contract, evidence, run


def without_reports(project, keep):
    for index in (project / 'runs').glob('*/artifacts_index.json'):
        value = json.loads(index.read_text())
        value['artifacts'] = [item for item in value['artifacts']
                              if item['artifact_type'] != 'report' or item['artifact_id'] in keep]
        index.write_text(json.dumps(value))


def notes_for(project, contract, evidence):
    named = {'models': evidence['models'], 'sensitivity': evidence['sensitivity']}
    return _check(project, contract, named)


def test_a_composed_report_that_leaves_results_out_is_not_called_missing(products, tmp_path):
    copy, contract, evidence, _ = copy_with_report(products, tmp_path, ['models'])
    without_reports(copy, {'short_report'})
    checked, _, notes = notes_for(copy, contract, evidence)
    assert 'report:registered_nonempty' in checked['missing']
    found = notes['report_present']
    assert found['state'] == 'report_lacks' and 'sensitivity' in found['roles'] and 'models' not in found['roles']
    line = label('report:registered_nonempty', present={'report:registered_nonempty': found})
    assert line.startswith('A report exists, but it does not cite: ') and 'comparison fits' in line


def test_a_page_a_fit_writes_for_itself_is_not_a_composed_report(products, tmp_path):
    copy, contract, evidence, run = copy_with_report(products, tmp_path, ['models'])
    artifact(copy, run, 'fit_page', 'report', {'sections': [{'title': 'Fit'}]}, inputs=[evidence['models'][0]['artifact_id']])
    without_reports(copy, {'fit_page'})
    checked, _, notes = notes_for(copy, contract, evidence)
    assert 'report:registered_nonempty' in checked['missing'] and 'report_present' not in notes
    assert label('report:registered_nonempty') == 'A report with verified result sources is missing.'


def test_a_named_report_says_what_it_does_not_cite(products, tmp_path):
    copy, contract, evidence, run = copy_with_report(products, tmp_path, ['models'])
    checked = evaluate(copy, contract, {**evidence, 'report': {'run_id': run, 'artifact_id': 'short_report'}})
    assert checked['missing'] == ['report:result_sources'] and checked['status'] == 'partial'
    assert verification_view({**checked})['unverified'][0].startswith('A report exists, but it does not cite: ')
    assert '报告已生成，但没有引用' in partial_notice(checked, 'zh')


def test_repeated_estimates_are_described_and_unknown_ones_are_not():
    main, again, other = ({'point_estimation_fingerprint': value * 64} for value in 'aab')
    assert same_estimation(main, [again, again]) == {'state': 'same_estimation', 'fits': 2}
    assert same_estimation(main, [again, other]) is None
    assert same_estimation(main, [again, {}]) is None and same_estimation({}, [{}]) is None and same_estimation(main, []) is None


def test_a_rerun_of_the_main_fit_is_named_as_a_repeat(tmp_path):
    project, contract, evidence = build_native_products(tmp_path, FAMILIES, specifications=[['x1', 'grp'], ['x1', 'grp']])
    checked = evaluate(project, contract, evidence)
    code = 'survival:sensitivity:distinct_point_estimation'
    assert code in checked['missing']
    assert "1 other fit repeats the main model's point estimates" in label(code, present=checked['present'])


def test_a_diagnostic_record_without_every_item_is_incomplete_and_none_is_missing(tmp_path):
    project, contract, evidence = build_native_products(tmp_path, FAMILIES)
    code = 'survival:diagnostics:computed_and_model_bound'
    absent = evaluate(project, contract, {**evidence, 'diagnostics': []})
    assert code in absent['missing'] and code not in absent.get('present', {})
    assert label(code, present=absent.get('present')).endswith('computed, model-bound diagnostics are missing.')
    line = present_label('Cox survival', 'survival', {'state': 'record_incomplete'}, 'en')
    assert 'recorded but incomplete' in line and 'proportional-hazards' in line


def test_the_report_that_cites_the_most_is_the_one_described():
    contract = {'source': {'run_id': 'r', 'artifact_id': 'orchard'}}
    evidence = {'models': [{'run_id': 'r', 'artifact_id': 'yield_fit'}],
                'sensitivity': [{'run_id': 'r', 'artifact_id': name} for name in ('dry', 'wet', 'late')]}
    lacks = {'early': [*evidence['models'], *evidence['sensitivity']], 'final': evidence['sensitivity'][:2], 'whole': []}
    found = closest_report(contract, evidence, ['early', 'final'], lacks.get)
    assert found == {'state': 'report_lacks', 'roles': {'sensitivity': [2, 3]}}
    assert '2 of the 3 comparison fits' in present_label('', 'report', found, 'en')
    assert '3 项中的 2 项' in present_label('', 'report', found, 'zh')
    assert closest_report(contract, evidence, ['whole'], lacks.get) is None


@pytest.mark.parametrize('state', ['report_unjudged', 'keeps_flagged', 'not_named'])
def test_each_state_has_wording_in_both_languages(state):
    lines = [present_label('OLS', 'ols', {'state': state}, language) for language in ('en', 'zh')]
    assert all(lines) and lines[0] != lines[1]


def test_a_real_record_that_lost_one_test_is_reported_as_incomplete(tmp_path):
    from tests.test_agent_completion import fixture

    contract, evidence = fixture(tmp_path)
    ref = evidence['diagnostics'][0]
    path = tmp_path / 'runs' / ref['run_id'] / f"{ref['artifact_id']}.json"
    kept = {key: value for key, value in json.loads(path.read_text()).items() if key != 'breusch_pagan'}
    short, _ = artifact(tmp_path, ref['run_id'], 'short_record', 'model_diagnostic', kept, ['fit'])
    checked = evaluate(tmp_path, contract, {**evidence, 'diagnostics': [short]})
    assert 'ols:diagnostics:computed_and_model_bound' in checked['missing']
    line = next(line for line in verification_view(checked)['unverified'] if 'diagnostics' in line)
    assert line.startswith('OLS: diagnostics of the main model are recorded but incomplete; needed: a Breusch-Pagan')


def test_a_leave_out_fit_that_keeps_flagged_rows_is_said_to_have_run(fitted, tmp_path):  # noqa: F811
    project, run_id, contract = fitted
    option = _offered(project, contract)
    flagged = option['workflow']['steps'][0]['spec']['filters'][0]['value']
    code = 'ols:sensitivity:influence_sample_comparison'
    assert code not in _check(project, contract, None)[0].get('present', {})
    assert _run_option(project, run_id, _keep(option, flagged[2:]), tmp_path).status == 'completed'
    checked, _, _ = _check(project, contract, None)
    assert code in checked['missing']
    assert 'ran but still holds high-influence observations' in label(code, present=checked['present'])


def test_the_delivery_check_carries_what_exists_to_the_person_and_the_repair(monkeypatch):
    lacks = {'state': 'report_lacks', 'roles': {'diagnostics': [1, 1]}}
    codes = ['ols:sensitivity:influence_sample_comparison', 'report:registered_nonempty']
    monkeypatch.setattr(completion, 'derive_evidence', lambda *_, **__: ({}, {
        'bound_by_workbench': [], 'dropped': [], 'primary_candidates': {}, 'report_present': lacks,
        'unnamed_sample_fits': [{'run_id': 'r9', 'artifact_id': 'ols_1'}]}))
    monkeypatch.setattr(completion, 'evaluate', lambda *_, **__: {
        'status': 'partial', 'missing': list(codes), 'verified_manifest_sha256': 'x',
        'repair_steps': [{'reason': 'unregistered_or_empty_report', 'action': 'Use an exact registered report'}]})
    monkeypatch.setattr('workbench.agent.plan_criteria.verify', lambda *_, **__: {'status': 'not_machine_checked'})
    checked = delivery.delivery_check(Path('.'), None, suggest=True)
    assert checked['missing'] == codes and checked['status'] == 'partial'
    fit, report = verification_view(checked)['unverified']
    assert 'it is not named as the comparison' in fit and report == 'A report exists, but it does not cite: the selected diagnostics.'
    assert checked['repair_steps'][-1]['reason'] == 'report_does_not_cover_selected_evidence'

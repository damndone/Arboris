"""exp-lane-03d307d3 collinear.open: both runs spent their last twenty requests on a report the gate never saw.

collinear.open.2 composed the Workbench's own compose_report ten times; each report landed in the source
run, which with 22 newer model runs lay outside the newest DERIVE_RUN_LIMIT runs the binder scans.
collinear.open.1 ran the offered leave-out refit, but had named its own sensitivity list, so the refit
stayed unbound and the gate offered the same refit again.
"""
import hashlib
import json
import shutil
from pathlib import Path

import pytest

from tests.test_agent_completion import artifact
from tests.test_agent_completion_survival import build_native_products
from workbench.agent import completion
from workbench.agent.completion import _Products, derive_evidence, evaluate

FAMILIES = Path(__file__).parent / 'fixtures/v186_families/families.csv'
SOURCE_RUN = '20000101_000000_000000_source'


@pytest.fixture(scope='module')
def products(tmp_path_factory):
    return build_native_products(tmp_path_factory.mktemp('report-binding'), FAMILIES)


def _without_reports(project, run_id):
    index = project / 'runs' / run_id / 'artifacts_index.json'
    value = json.loads(index.read_text())
    value['artifacts'] = [a for a in value['artifacts'] if a['artifact_type'] != 'report']
    index.write_text(json.dumps(value))


def test_a_report_composed_into_an_old_source_run_is_still_bound(products, tmp_path, monkeypatch):
    from workbench.reporting import render_html_report

    project, contract, evidence = products
    copy = tmp_path / 'copy'
    shutil.copytree(project, copy)
    main, alternate = evidence['models'][0]['run_id'], evidence['sensitivity'][0]['run_id']
    for run in (main, alternate):
        _without_reports(copy, run)
    shutil.copytree(copy / 'runs' / main, copy / 'runs' / SOURCE_RUN)
    source = {**contract['source'], 'run_id': SOURCE_RUN}
    assert source['sha256'] == hashlib.sha256(
        (copy / 'runs' / SOURCE_RUN / 'processed/cleaned_dataset.parquet').read_bytes()).hexdigest()
    old_source = {**contract, 'source': source}
    monkeypatch.setattr(completion, 'DERIVE_RUN_LIMIT', 2)

    derived, notes = derive_evidence(copy, old_source, {'models': evidence['models']})
    assert 'report' not in notes['bound_by_workbench']
    refs = notes['compose_report']['spec']['result_refs']
    artifact(copy, SOURCE_RUN, 'composed_collection', 'report_collection', {
        'schema_version': 'workflow-report-collection.v1', 'status': 'completed', 'steps': {
            'report': {'status': 'completed', 'artifact_ids': [f"{r['run_id']}:{r['artifact_id']}" for r in refs]}}})
    render_html_report({'title': 'Composed', 'facts': [], 'claims': [], 'warnings': [], 'descriptive_stats': []},
                       copy / 'runs' / SOURCE_RUN, filename='composed.html', artifact_id='composed_report',
                       inputs=['composed_collection'])

    derived, notes = derive_evidence(copy, old_source, {'models': evidence['models']})
    assert derived['report'] == {'run_id': SOURCE_RUN, 'artifact_id': 'composed_report'}
    assert 'report' in notes['bound_by_workbench']
    assert {'run_id': SOURCE_RUN, 'artifact_id': 'survival_cox_1'} not in derived['sensitivity']
    assert evaluate(copy, old_source, derived)['status'] == 'requirements_met'


def test_an_unnamed_fit_of_the_primary_on_another_sample_is_named_back(tmp_path):
    from workbench.orchestrator import run_workflow
    from workbench.projects import create_project

    project = create_project(tmp_path, 'cox').root
    runs = []
    for columns in (['x1', 'x2', 'grp'], ['x1', 'grp'], ['x1', 'x2', 'grp']):
        result = run_workflow(project, [FAMILIES], mode='auto', model_type='survival_cox', y='duration', x=columns,
                              model_options={'event_column': 'event', 'ties': 'breslow'})
        runs.append(result['run_id'])
    main, other, leave_out = runs
    cleaned = project / 'runs' / main / 'processed/cleaned_dataset.parquet'
    contract = {'playbooks': ['survival'], 'source': {'run_id': main, 'artifact_id': 'cleaned_dataset',
                                                       'sha256': hashlib.sha256(cleaned.read_bytes()).hexdigest()}}

    class OtherSample(_Products):
        def model(self, ref, artifact):
            model = super().model(ref, artifact)
            if model is not None and ref['run_id'] == leave_out:
                model = {**model, 'analysis_sample_fingerprint': 'f' * 64}
            return model

    named = {'models': [{'run_id': main, 'artifact_id': 'survival_cox_1'}],
             'sensitivity': [{'run_id': other, 'artifact_id': 'survival_cox_1'}]}
    _, notes = derive_evidence(project, contract, named, _products=OtherSample(project))
    assert notes['unnamed_sample_fits'] == [{'run_id': leave_out, 'artifact_id': 'survival_cox_1'}]
    _, notes = derive_evidence(project, contract, {**named, 'sensitivity': [
        *named['sensitivity'], {'run_id': leave_out, 'artifact_id': 'survival_cox_1'}]}, _products=OtherSample(project))
    assert notes['unnamed_sample_fits'] == []
    _, notes = derive_evidence(project, contract, {'models': named['models']}, _products=OtherSample(project))
    assert 'unnamed_sample_fits' not in notes


def test_the_named_back_fit_leads_the_repairs_and_the_next_step(monkeypatch):
    from workbench.agent import delivery

    leave_out = {'run_id': 'r9', 'artifact_id': 'ols_1'}

    def derived(*_, **__):
        return {}, {'bound_by_workbench': [], 'dropped': [], 'primary_candidates': {},
                    'unnamed_sample_fits': [leave_out]}

    def evaluated(*_, **__):
        return {'status': 'partial', 'missing': ['ols:sensitivity:influence_sample_comparison'],
                'repair_steps': [{'reason': 'no_distinct_sensitivity_fit'}], 'sensitivity_options': [{}],
                'verified_manifest_sha256': 'x'}

    monkeypatch.setattr(completion, 'derive_evidence', derived)
    monkeypatch.setattr(completion, 'evaluate', evaluated)
    monkeypatch.setattr('workbench.agent.plan_criteria.verify', lambda *_, **__: {'status': 'not_machine_checked'})
    result = delivery.delivery_check(Path('.'), None, suggest=True)
    first = result['repair_steps'][0]
    assert first == {'reason': 'sample_fit_exists_not_named', 'sensitivity': [leave_out],
                     'action': delivery.UNNAMED_SAMPLE_FIT_STEP}
    assert result['next_step'].startswith(delivery.UNNAMED_SAMPLE_FIT_STEP) and 'r9:ols_1' in result['next_step']

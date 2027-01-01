"""A missing sensitivity fit comes with fits the Agent can propose as given (free-route round off3, 2026-10-22).

iv_weak.goal reported iv:sensitivity:distinct_point_estimation 28 times with no
repair step; leverage.goal composed its report three times and never refitted
without its high-influence rows. Both ended on the nudge budget. The options are
derived from the primary's own specification and validated before they are
offered; replayed on the recorded leverage project, the influence refit gave the
generator's clean-row slope (1.2764 for 1.276) and the gate then asked only for
the report.

A refit that drops only some of the flagged rows is not the influence comparison.

exp-lane-80b22207 leverage.open.2 (2026-12-08): the diagnostic flagged six rows, the Agent dropped the two
with Cook's distance above its own 0.5, the refit counted as the leave-out comparison, and the reported slope
was the one the other four flatten."""

import asyncio
import hashlib
import json
from copy import deepcopy

import numpy as np
import pandas as pd
import pytest

from tests.operation_request_fixtures import admit_proposal
from tests.test_agent_workflow_integration import IdleAdapter
from workbench.agent.completion import derive_evidence, evaluate
from workbench.agent.completion_sensitivity import influence_comparison, primary_specification, specification_options


def _leverage_frame():
    rng = np.random.default_rng(7)
    x = rng.normal(10, 2, 80)
    y = 5 + 1.0 * x + rng.normal(0, 2, 80)
    x[:3], y[:3] = [30, 32, 35], [5, 4, 6]
    return pd.DataFrame({'city': [f'city_{i}' for i in range(80)], 'density': x.round(3), 'rent': y.round(3)})


def _fit(tmp_path, frame):
    from workbench.orchestrator import run_workflow
    from workbench.projects import create_project

    project = create_project(tmp_path, 'leverage')
    source = tmp_path / 'leverage.csv'
    frame.to_csv(source, index=False)
    result = run_workflow(project.root, [source], mode='auto', model_type='ols', y='rent', x=['density'],
                          covariance='robust')
    assert result['status'] == 'completed', result
    run_id = result['run_id']
    data = project.root / 'runs' / run_id / 'processed/cleaned_dataset.parquet'
    contract = {'playbooks': ['ols'], 'source': {'run_id': run_id, 'artifact_id': 'cleaned_dataset',
                                                'sha256': hashlib.sha256(data.read_bytes()).hexdigest()}}
    return project.root, run_id, contract


@pytest.fixture
def fitted(tmp_path):
    return _fit(tmp_path, _leverage_frame())


def _check(project, contract):
    evidence, notes = derive_evidence(project, contract, None)
    return evaluate(project, contract, evidence, options=True), notes


def test_the_offered_influence_refit_meets_both_sensitivity_requirements(fitted, tmp_path):
    project, run_id, contract = fitted
    checked, notes = _check(project, contract)
    assert {'ols:sensitivity:distinct_point_estimation', 'ols:sensitivity:influence_sample_comparison'} <= set(checked['missing'])
    option = checked['sensitivity_options'][0]
    subset, refit = option['workflow']['steps']
    (rule,) = subset['spec']['filters']
    diagnostic = json.loads((project / 'runs' / run_id / 'model_results/diagnostics_ols_1.json').read_text())['cooks_distance']
    # The rows the fit's own diagnostic counts, named by the column that identifies them.
    assert rule['column'] == 'city' and rule['op'] == 'not_in' and len(rule['value']) == diagnostic['n_high']
    assert {'city_0', 'city_1', 'city_2'} <= set(rule['value'])
    assert refit['spec']['branches'][0]['predictors'] == ['density'] and refit['spec']['covariance'] == 'robust'

    assert _run_option(project, run_id, option, tmp_path).status == 'completed'
    checked, notes = _check(project, contract)
    # The refit on the subset is a variant of the fit on the source, which stays primary.
    assert checked['missing'] == ['report:registered_nonempty'], checked['missing']
    assert 'ols:primary' in notes['bound_by_workbench'] and 'sensitivity_options' not in checked


def _run_option(project, run_id, option, tmp_path):
    async def run_option():
        from workbench.agent.chains import ChainStore
        from workbench.agent.context_tools import NodeOperationContextProvider
        from workbench.agent.core import AgentCore
        from workbench.agent.events import AgentEventStream
        from workbench.agent.orchestrator import WorkbenchOrchestrator
        from workbench.agent.session import JsonlSessionRepository

        workbench_root = tmp_path / 'agent-workbench'
        repository = JsonlSessionRepository(workbench_root)
        repository.create_session('main-session', chain_id='project', role='main')
        repository.create_session('chain-session', chain_id='chain-a', role='chain')
        events = AgentEventStream(workbench_root)
        orchestrator = WorkbenchOrchestrator(repository, events, main_session_id='main-session',
                                             context_provider=NodeOperationContextProvider(project))
        orchestrator.register_chain('chain-a', 'chain-session', AgentCore(repository, events, IdleAdapter(), session_id='chain-session'))
        ChainStore(workbench_root).create_root(chain_id='chain-a', run_family_id='family', active_head_run_id=run_id,
                                               agent_session_id='chain-session')
        target = dict(option['workflow']['target'], artifact_id='cleaned_dataset')
        fingerprint = 'nocv1:offered'
        proposal = admit_proposal(orchestrator, chain_id='chain-a', operation_id='operation.multi_step', target=target,
            preconditions={'context_version': 'node-operation-context/v1', 'context_fingerprint': fingerprint,
                           'active_head_run_id': run_id, 'owner_resolution': 'single_candidate'},
            changes={'steps': option['workflow']['steps']}, evidence_refs=['diagnostics_ols_1'],
            expected_effect=['refit without high-influence rows'], risks=['smaller sample'])
        record = orchestrator.confirm_proposal(proposal.proposal_id, revision=proposal.revision, fingerprint=proposal.fingerprint,
            actor_type='user', current_context_fingerprint=fingerprint, current_active_head_run_id=run_id)
        return await orchestrator.execute_confirmed_operation(record.record_id, project_root=project,
            current_context_fingerprint=fingerprint, current_active_head_run_id=run_id)

    return asyncio.run(run_option())


def _write_form(project, run_id, **form):
    path = project / 'runs' / run_id / 'run_inputs.json'
    inputs = json.loads(path.read_text())
    path.write_text(json.dumps({**inputs, 'form': {**inputs['form'], **form}}))


def test_each_option_drops_one_predictor_and_never_the_focal_one(fitted):
    project, run_id, _ = fitted
    _write_form(project, run_id, model_type='iv_2sls', x='age,city_size,coast', iv_endog='["density"]',
                iv_instruments='["rainfall"]', focal_x='coast')
    spec, focal = primary_specification(project, run_id)
    assert spec['iv_endog'] == ['density'] and spec['iv_instruments'] == ['rainfall'] and focal == ['coast']
    options = specification_options(project, {'run_id': run_id, 'artifact_id': 'ols_1'}, {'model_id': 'ols_1'})
    kept = [option['workflow']['steps'][0]['spec']['branches'][0]['predictors'] for option in options]
    assert kept == [['city_size', 'coast'], ['age', 'coast']]
    assert all(option['workflow']['target']['node_ref'] == 'stage:cleaned' for option in options)


def test_a_specification_it_cannot_copy_exactly_gets_no_options(fitted):
    project, run_id, _ = fitted
    _write_form(project, run_id, weights='population')
    assert primary_specification(project, run_id) is None
    assert specification_options(project, {'run_id': run_id, 'artifact_id': 'ols_1'}, {'model_id': 'ols_1'}) == []


def test_rows_are_named_by_an_identifying_column_or_else_by_position(fitted):
    project, run_id, _ = fitted
    path = next((project / 'runs' / run_id / 'processed').glob('cleaned_dataset.*'))
    frame = pd.read_parquet(path).assign(city='same')
    frame.to_parquet(path)
    index = project / 'runs' / run_id / 'artifacts_index.json'
    data = json.loads(index.read_text())
    for item in data['artifacts']:
        if item.get('path') == str(path.relative_to(project / 'runs' / run_id)):
            item['sha256'] = hashlib.sha256(path.read_bytes()).hexdigest()
    index.write_text(json.dumps(data))
    # Without an identifying column the rows are named by position (Hy3 Auto iv_weak looped on no option).
    _, _, option = influence_comparison(project, {'run_id': run_id, 'artifact_id': 'ols_1'}, {'model_id': 'ols_1'}, 0.05, [])
    subset = option['workflow']['steps'][0]['spec']
    assert 'filters' not in subset and subset['columns'] == ['rent', 'density']
    assert {0, 1, 2} <= set(subset['exclude_row_indices']) and 'zero-based rows: 0, 1, 2' in option['label']


def test_a_refit_the_data_rules_out_becomes_a_disclosure_not_a_loop(fitted, monkeypatch):
    project, run_id, contract = fitted
    monkeypatch.setattr('workbench.agent.completion_sensitivity.MAX_INFLUENCE_ROWS', 10)
    checked, _ = _check(project, contract)
    assert 'ols:sensitivity:influence_sample_comparison' not in checked['missing']
    assert checked['disclosures'] == [{'requirement': 'ols:sensitivity:influence_sample_comparison',
                                       'reason': 'rows_above_limit', 'action': checked['disclosures'][0]['action']}]
    assert 'ols:sensitivity:distinct_point_estimation' in checked['missing']


def test_the_offered_positional_refit_meets_the_influence_requirement(tmp_path):
    project, run_id, contract = _fit(tmp_path, _leverage_frame().drop(columns='city'))
    checked, _ = _check(project, contract)
    option = checked['sensitivity_options'][0]
    assert option['workflow']['steps'][0]['spec']['exclude_row_indices'][:3] == [0, 1, 2]
    assert _run_option(project, run_id, option, tmp_path).status == 'completed'
    checked, _ = _check(project, contract)
    assert checked['missing'] == ['report:registered_nonempty'], checked['missing']


def test_a_different_functional_form_on_the_cleaned_rows_does_not_answer_the_influence_requirement(fitted, tmp_path):
    """leverage.open.2 (2026-12-07): a quadratic on the cleaned sample satisfied the influence requirement, so
    the linear fit without the flagged rows was never estimated and the answer kept the flattened slope."""

    project, run_id, contract = fitted
    checked, _ = _check(project, contract)
    option = checked['sensitivity_options'][0]
    option['workflow']['steps'][1]['spec']['branches'][0]['polynomials'] = [{'column': 'density', 'degree': 2}]
    assert _run_option(project, run_id, option, tmp_path).status == 'completed'
    checked, _ = _check(project, contract)
    assert 'ols:sensitivity:influence_sample_comparison' in checked['missing'], checked['missing']
    assert 'ols:sensitivity:distinct_point_estimation' not in checked['missing'], checked['missing']
    evidence, _ = derive_evidence(project, contract, None)
    suggested = evaluate(project, contract, evidence, suggest=True, options=True)
    repair = next(step for step in suggested['repair_steps'] if step['reason'] == 'no_distinct_sensitivity_fit')
    assert 'same family, outcome, predictors and polynomial terms' in repair['action']
    assert all('polynomials' not in step['spec']['branches'][0]
               for item in suggested['sensitivity_options'] for step in item['workflow']['steps']
               if step['operation_id'] == 'model.genesis')


def test_a_run_that_records_the_release_engine_is_still_copyable(tmp_path):
    """leverage.open.2 (2026-12-07): the bound primary was a robust rerun whose form records estimation_engine v1,
    which the genesis schema does not name, so primary_specification returned None and the gate offered no refit."""

    from workbench.agent.completion_sensitivity import primary_specification

    run = tmp_path / 'runs' / 'run-1'
    run.mkdir(parents=True)
    form = {'mode': 'auto', 'model_type': 'ols', 'covariance': 'robust', 'y': 'rent', 'x': 'density',
            'estimation_engine': 'v1', 'model_options': {'covariance': 'robust'}}
    (run / 'run_inputs.json').write_text(json.dumps({'form': form}))
    spec, focal = primary_specification(tmp_path, 'run-1')
    assert spec['estimation_engine'] == 'reference' and spec['covariance'] == 'robust' and focal == []
    assert primary_specification(tmp_path, 'run-1')[0]['branches'][0]['predictors'] == ['density']
    form['estimation_engine'] = 'v9'
    (run / 'run_inputs.json').write_text(json.dumps({'form': form}))
    assert primary_specification(tmp_path, 'run-1') is None


def test_influence_reuses_one_verified_primary_only_within_each_check(fitted, tmp_path, monkeypatch):
    from copy import deepcopy
    from unittest.mock import Mock

    from workbench.agent import completion_sensitivity
    from workbench.data_operations import casts

    project, run_id, contract = fitted
    option = _check(project, contract)[0]['sensitivity_options'][0]
    for n in (1, 2):
        partial = deepcopy(option)
        rule = partial['workflow']['steps'][0]['spec']['filters'][0]
        rule['value'] = rule['value'][:n]
        assert _run_option(project, run_id, partial, tmp_path / str(n)).status == 'completed'
    evidence, _ = derive_evidence(project, contract, None)
    diagnostic = Mock(wraps=completion_sensitivity._flagged_rows)
    decode = Mock(wraps=casts._read_frame)
    monkeypatch.setattr(completion_sensitivity, '_flagged_rows', diagnostic)
    monkeypatch.setattr(casts, '_read_frame', decode)
    monkeypatch.setattr('workbench.data_operations._read_frame', decode)
    for check_number in (1, 2):
        checked = evaluate(project, contract, evidence, suggest=True, options=True)
        repair = next(step for step in checked['repair_steps'] if step['reason'] == 'leave_out_keeps_flagged_rows')
        assert len(repair['sensitivity']) == 2 and checked['sensitivity_options'][0] == option
        assert diagnostic.call_count == check_number, 'Share Cook distances only within one completion check'
        assert sum(run_id in call.args[0].parts for call in decode.call_args_list) == check_number
        assert all(call.kwargs.get('stream') is not None for call in decode.call_args_list)


def test_influence_uses_source_positions_across_missing_rows_and_duplicate_index_labels(monkeypatch):
    from workbench.agent import completion_sensitivity as sensitivity

    frame = _leverage_frame()
    frame.loc[10, 'density'] = np.nan
    frame.index = [7] * len(frame)
    spec = {'branches': [{'outcome': 'rent', 'predictors': ['density']}]}
    monkeypatch.setattr(sensitivity, 'primary_specification', lambda *_: (spec, []))
    monkeypatch.setattr(sensitivity, '_model_frame', lambda *_: ('dataset', frame))
    _, _, option = sensitivity.influence_comparison(None, {'run_id': 'primary'}, {}, 4 / len(frame), [])
    subset = option['workflow']['steps'][0]['spec']
    excluded = subset['filters'][0]['value']
    assert 'city_10' not in excluded and {'city_0', 'city_1', 'city_2'} <= set(excluded)
    assert len(excluded) < len(frame) and frame.index.is_unique is False


def _offered(project, contract):
    checked, _ = _check(project, contract)
    return checked['sensitivity_options'][0]


def _keep(option, rows):
    option = deepcopy(option)
    rule = option['workflow']['steps'][0]['spec']['filters'][0]
    rule['value'] = [value for value in rule['value'] if value not in rows]
    return option


def test_dropping_some_flagged_rows_leaves_the_requirement_open_and_names_the_fit(fitted, tmp_path):  # noqa: F811
    project, run_id, contract = fitted
    option = _offered(project, contract)
    flagged = option['workflow']['steps'][0]['spec']['filters'][0]['value']
    assert len(flagged) > 2
    assert _run_option(project, run_id, _keep(option, flagged[2:]), tmp_path).status == 'completed'
    checked, _ = _check(project, contract)
    assert 'ols:sensitivity:influence_sample_comparison' in checked['missing'], checked['missing']
    assert 'ols:sensitivity:distinct_point_estimation' not in checked['missing'], checked['missing']
    evidence, _ = derive_evidence(project, contract, None)
    suggested = evaluate(project, contract, evidence, suggest=True, options=True)
    repair = next(step for step in suggested['repair_steps'] if step['reason'] == 'leave_out_keeps_flagged_rows')
    assert repair['sensitivity'] and 'drops every flagged row' in repair['action']
    offered = suggested['sensitivity_options'][0]['workflow']['steps'][0]['spec']['filters'][0]['value']
    assert sorted(offered) == sorted(flagged)


def test_dropping_every_flagged_row_and_more_meets_the_requirement(fitted, tmp_path):  # noqa: F811
    project, run_id, contract = fitted
    option = _offered(project, contract)
    rule = option['workflow']['steps'][0]['spec']['filters'][0]
    rule['value'] = [*rule['value'], 'city_79']
    assert _run_option(project, run_id, option, tmp_path).status == 'completed'
    checked, _ = _check(project, contract)
    assert checked['missing'] == ['report:registered_nonempty'], checked['missing']


def test_a_full_refit_next_to_a_partial_one_meets_the_requirement(fitted, tmp_path):  # noqa: F811
    project, run_id, contract = fitted
    option = _offered(project, contract)
    flagged = option['workflow']['steps'][0]['spec']['filters'][0]['value']
    assert _run_option(project, run_id, _keep(option, flagged[1:]), tmp_path / 'partial').status == 'completed'
    assert _run_option(project, run_id, option, tmp_path / 'full').status == 'completed'
    checked, _ = _check(project, contract)
    assert checked['missing'] == ['report:registered_nonempty'], checked['missing']


def test_positional_partial_drop_is_found_by_row_values(tmp_path):
    project, run_id, contract = _fit(tmp_path, _leverage_frame().drop(columns='city'))
    option = deepcopy(_offered(project, contract))
    spec = option['workflow']['steps'][0]['spec']
    spec['exclude_row_indices'] = spec['exclude_row_indices'][:1]
    assert _run_option(project, run_id, option, tmp_path).status == 'completed'
    checked, _ = _check(project, contract)
    assert 'ols:sensitivity:influence_sample_comparison' in checked['missing'], checked['missing']


def test_an_unreadable_refit_sample_adds_no_requirement(fitted, tmp_path, monkeypatch):  # noqa: F811
    from workbench.agent import completion_sensitivity

    project, run_id, contract = fitted
    option = _offered(project, contract)
    flagged = option['workflow']['steps'][0]['spec']['filters'][0]['value']
    assert _run_option(project, run_id, _keep(option, flagged[1:]), tmp_path).status == 'completed'
    real = completion_sensitivity._model_frame

    def unreadable_refit(project_root, run, model_id):
        return None if run != run_id else real(project_root, run, model_id)
    monkeypatch.setattr(completion_sensitivity, '_model_frame', unreadable_refit)
    checked, _ = _check(project, contract)
    assert 'ols:sensitivity:influence_sample_comparison' not in checked['missing'], checked['missing']

@pytest.mark.parametrize("key", ["fit_policy_version", "sampling_weight", "undeclared_setting"])
def test_sensitivity_copies_only_reproducible_form_settings(fitted, key):
    from workbench.contracts.model.result_versions import CURRENT_FIT_POLICY, FIT_POLICY_KEY

    project, run_id, _ = fitted
    saved = project / "runs" / run_id / "run_inputs.json"
    before = saved.read_bytes()
    assert json.loads(before)["form"][FIT_POLICY_KEY] == CURRENT_FIT_POLICY
    copied = primary_specification(project, run_id)
    assert copied is not None, "Recognize the current fit policy before checking for uncopied settings"
    spec, _ = copied
    assert FIT_POLICY_KEY not in spec and spec["covariance"] == "robust"
    assert saved.read_bytes() == before
    values = ("population",) if key != FIT_POLICY_KEY else (
        None, False, 0, "0", [], CURRENT_FIT_POLICY - 1, CURRENT_FIT_POLICY + 1,
        str(CURRENT_FIT_POLICY), float(CURRENT_FIT_POLICY),
    )
    for value in values:
        _write_form(project, run_id, **{key: value})
        assert primary_specification(project, run_id) is None, "Refuse settings that cannot be copied exactly"

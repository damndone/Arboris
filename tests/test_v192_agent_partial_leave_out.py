"""A refit that drops only some of the flagged rows is not the influence comparison.

exp-lane-80b22207 leverage.open.2 (2026-12-08): the diagnostic flagged six rows, the Agent dropped the two
with Cook's distance above its own 0.5, the refit counted as the leave-out comparison, and the reported slope
was the one the other four flatten.
"""
from copy import deepcopy

from tests.test_agent_completion_sensitivity import _check, _fit, _leverage_frame, _run_option, fitted  # noqa: F401
from workbench.agent.completion import derive_evidence, evaluate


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

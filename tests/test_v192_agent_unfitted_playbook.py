"""A declared playbook with no fit of its families at all ends in a request for a human plan revision.

exp-lane-80b22207 cs_hetero.open.1 (2026-12-08): the contract declared ols and outcome_family for a log-wage
OLS question. No outcome-family fit existed, the repair said only "bind exactly one eligible primary" with no
candidates, update_plan could not drop the playbook, and the last 16 requests went to that loop.
"""
from copy import deepcopy

from tests.test_agent_completion import fixture as completion_fixture
from tests.test_agent_plan_criteria import approved_plan


def _check(tmp_path, playbooks):
    from workbench.agent.delivery import delivery_check

    contract, evidence = completion_fixture(tmp_path)
    contract = {**deepcopy(contract), 'playbooks': playbooks}
    plan, _ = approved_plan(tmp_path, contract, evidence)
    return delivery_check(tmp_path, plan, suggest=True)


def test_an_unfitted_outcome_family_playbook_asks_for_a_plan_revision(tmp_path):
    checked = _check(tmp_path, ['ols', 'outcome_family'])
    assert checked['status'] == 'partial'
    assert 'outcome_family:model:served_family' in checked['missing']
    step = next(s for s in checked['repair_steps'] if s.get('family') == 'outcome_family')
    assert step['reason'] == 'declared_playbook_unfitted'
    assert 'human plan revision' in step['action'] and 'do not retry' in step['action']
    assert 'logit' in step['action']
    assert checked['next_step'] == step['action']


def test_the_ols_playbook_alone_is_unaffected(tmp_path):
    checked = _check(tmp_path, ['ols'])
    assert not any(s.get('reason') == 'declared_playbook_unfitted' for s in checked.get('repair_steps', []))
    assert 'declares the' not in (checked.get('next_step') or '')


def test_a_fitted_family_still_gets_the_bind_repair(tmp_path, monkeypatch):
    from workbench.agent import delivery

    def unfitted(products, result):
        return {}, 0
    monkeypatch.setattr(delivery, '_unfitted_playbooks', unfitted)
    checked = _check(tmp_path, ['ols', 'outcome_family'])
    step = next(s for s in checked['repair_steps'] if s.get('family') == 'outcome_family')
    assert step['reason'] == 'no_eligible_primary'


def test_unfitted_playbooks_reads_fitted_model_types(tmp_path):
    from workbench.agent.completion import _Products
    from workbench.agent.delivery import _unfitted_playbooks

    completion_fixture(tmp_path)
    products = _Products(tmp_path)
    repairs = {'repair_steps': [{'family': 'outcome_family', 'reason': 'no_eligible_primary', 'candidates': []},
                                {'family': 'ols', 'reason': 'no_eligible_primary', 'candidates': []},
                                {'family': 'panel', 'reason': 'ambiguous_primary', 'candidates': [{}]}]}
    assert sorted(_unfitted_playbooks(products, repairs)[0]) == ['outcome_family']
    refit = {'family': 'outcome_family', 'reason': 'no_eligible_primary', 'candidates': [],
             'refit': {'operation_id': 'model.rerun'}}
    assert _unfitted_playbooks(products, {'repair_steps': [refit]}) == ({}, 0)
    assert _unfitted_playbooks(products, {}) == ({}, 0)

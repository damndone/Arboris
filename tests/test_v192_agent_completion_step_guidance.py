from workbench.agent.completion import partial_notice


def test_missing_comparison_definition_identifies_the_persons_decision():
    check = {
        'status': 'partial', 'missing': ['plan:step:compare'],
        'criteria_verification': {'missing_plan_steps': [{
            'step_id': 'compare', 'title': 'Compare hourly wages',
            'operation_ids': ['test.t_tests'], 'expected_outputs': ['Group comparison'],
            'reason': 'approved_output_definition_missing',
        }]},
    }
    for language, prompt in [('en', 'Confirm'), ('zh', '确认')]:
        notice = partial_notice(check, language)
        assert 'Compare hourly wages' in notice
        assert prompt in notice
        assert 'say "continue"' not in notice.lower() and '回复「继续」' not in notice


def test_plan_verification_response_preserves_the_pinned_proposal_receipt():
    from pydantic import TypeAdapter
    from workbench.http.responses.agent import PlanCriteriaVerification

    proof = {'step_id': 'comparison', 'operation_id': 'test.t_tests',
             'operation_record_id': 'record', 'artifacts': [
                 {'run_id': 'run', 'artifact_id': 'comparison', 'sha256': 'f' * 64}]}
    response = {'plan_id': 'plan', 'plan_version': 1, 'basis_sha256': 'c' * 64,
                'status': 'requirements_met', 'requirements': [], 'unbound_slots': [],
                'verified_proposal_outputs': [proof]}
    assert TypeAdapter(PlanCriteriaVerification).validate_python(response) == response

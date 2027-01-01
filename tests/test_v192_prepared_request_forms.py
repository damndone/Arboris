"""A prepared step runs when the request names it or repeats its work, however the request words it.

Live A1 (2026-12-26): the fit was prepared, then sent as the plan showed it and refused for its wording; the short
form that the refusal asked for was refused for lacking ``changes``, and the turn stopped.
"""
import pytest

from tests.test_agent_plan_preflight import SESSION, _arguments, _execute_tool, _plan, _prepare, _test_step, fixture


@pytest.fixture
def prepared(fixture):
    fixture.orchestrator.execution_policy = "proposal_only"
    step = {**_test_step(["a", "b"]), "expected_artifacts": ["the comparison"]}
    ref = _prepare(fixture, step).output["proposal_ref"]
    assert _plan(fixture).ok
    assert fixture.orchestrator.plan_store.current(SESSION).steps[0].proposal_ref.to_dict() == ref
    return fixture, step, ref


def sent(fixture, step, **fields):
    full = _arguments(fixture, [step])
    return {"operation_id": full["operation_id"], "operation_version": "v1", "target": full["target"], **fields}


@pytest.mark.parametrize("selector", ["plan_step_id", "proposal_ref"])
@pytest.mark.parametrize("wording", [
    {"expected_artifacts": ["another name"]}, {"expected_artifacts": []}, {"depends_on": []}, {}])
def test_the_same_work_in_other_words_runs_as_it_was_prepared(prepared, selector, wording):
    case, step, ref = prepared
    request = sent(case, step, changes={"steps": [{**step, **wording}]}, expected_effect=["Said again"], risks=["Few rows"])
    result = _execute_tool(case, "run_operation", {**request, selector: "compare" if selector == "plan_step_id" else ref})
    assert result.ok and result.output["requires_confirmation"], result
    card = result.output["proposal"]
    assert card["proposal_id"] == ref["proposal_id"] and card["risks"] != ["Few rows"]
    assert "as it was prepared" in str(result)


@pytest.mark.parametrize("selector", ["plan_step_id", "proposal_ref"])
def test_a_named_step_beside_its_own_target_needs_no_changes(prepared, selector):
    case, step, ref = prepared
    result = _execute_tool(case, "run_operation", sent(case, step, **{selector: "compare" if selector == "plan_step_id" else ref}))
    assert result.ok and result.output["proposal"]["proposal_id"] == ref["proposal_id"], result
    assert "as it was prepared" not in str(result)


def test_a_named_step_with_another_target_does_not_run(prepared):
    case, step, ref = prepared
    request = sent(case, step, plan_step_id="compare")
    result = _execute_tool(case, "run_operation", {**request, "target": {**request["target"], "node_ref": "stage:raw"}})
    assert not result.ok and "INVALID_OPERATION_TARGET" in str(result.error_details)
    assert case.orchestrator.proposal_store.latest_status(ref["proposal_id"]) == "plan_prepared"


def test_a_plain_request_for_the_prepared_work_reuses_it(prepared):
    case, step, ref = prepared
    result = _execute_tool(case, "run_operation", {**_arguments(case, [{**step, "expected_artifacts": ["x"]}]), "risks": ["y"]})
    assert result.ok and result.output["proposal"]["proposal_id"] == ref["proposal_id"], result


@pytest.mark.parametrize("change,field", [("order", "changes"), ("step", "changes"), ("evidence", "evidence_refs"), ("version", None)])
def test_other_work_is_still_refused_and_named(prepared, change, field):
    case, step, ref = prepared
    request = sent(case, step, plan_step_id="compare")
    if change == "order":
        request["changes"] = {"steps": [_test_step(["b", "a"])]}
    elif change == "step":
        request["changes"] = {"steps": [step, {**step, "step_id": "again"}]}
    elif change == "evidence":
        request["evidence_refs"] = ["another source"]
    else:
        request["operation_version"] = "v2"
    result = _execute_tool(case, "run_operation", request)
    assert not result.ok and "differs from the referenced proposal" in str(result.error_details), result
    assert field is None or f"in {field}" in str(result.error_details)
    assert case.orchestrator.proposal_store.latest_status(ref["proposal_id"]) == "plan_prepared"

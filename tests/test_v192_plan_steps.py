"""A saved plan names the work inside a workflow, in Review as in Auto.

Live acceptance C2 (2026-12-26): in Review a step was saved with operation.multi_step as its only operation. The
person approved the run and the answer was right, but no receipt names the workflow itself, so the plan stayed at
0/1 completed steps; approving that plan was refused as well. Auto already declined such a step.
"""
import pytest
from fastapi.testclient import TestClient

from tests.test_agent_plan_preflight import (
    SESSION, _approve, _execute_tool, _project_query, fixture,  # noqa: F401
)
from workbench.agent import plans
from workbench.app import app

WORKFLOW = "operation.multi_step"


def _save(fixture, *steps, mode="ask", **arguments):  # noqa: F811
    fixture.orchestrator.execution_mode = mode
    return _execute_tool(fixture, "update_plan", {"question": "Compare the groups", "steps": [
        {"step_id": step_id, "title": "Compare", "operation_ids": list(operations), "status": status}
        for step_id, operations, status in steps], **arguments}).output


def _current(fixture):  # noqa: F811
    return fixture.orchestrator.plan_store.current(SESSION)


def _legacy(fixture, operations, **state):  # noqa: F811
    """A plan as an earlier version of the product saved it."""
    plan = plans.merge(None, question="Compare the groups", criteria=[], budget=None, allowed_classes=None,
                       steps=(plans.PlanStep("compare", "Compare", tuple(operations), **state),))
    fixture.orchestrator.plan_store.save(SESSION, plan)


@pytest.mark.parametrize("mode", ["ask", "auto"])
@pytest.mark.parametrize("status", ["pending", "awaiting", "running", "done"])
def test_a_step_that_names_only_the_workflow_is_refused_with_the_way_to_correct_it(fixture, mode, status):  # noqa: F811
    refused = _save(fixture, ("tabulate", ["statistical.explore"], "pending"), ("fit", [WORKFLOW], status), mode=mode)
    assert refused["saved"] is False and _current(fixture) is None
    assert "step fit" in refused["error"] and "tabulate" not in refused["error"]
    assert "actual workflow step operation IDs" in refused["error"] and "changes.steps" in refused["error"]


@pytest.mark.parametrize("mode", ["ask", "auto"])
@pytest.mark.parametrize("operations", [
    [WORKFLOW, "statistical.explore"], ["statistical.explore", WORKFLOW], [WORKFLOW, "test.proportions", "statistical.explore"],
])
def test_the_workflow_id_beside_named_operations_is_dropped(fixture, mode, operations):  # noqa: F811
    assert _save(fixture, ("compare", operations, "pending"), mode=mode)["saved"]
    [step] = _current(fixture).steps
    assert step.operation_ids == tuple(op for op in operations if op != WORKFLOW)


def test_the_plan_can_be_approved_and_is_done_once_its_work_ran(fixture):  # noqa: F811
    assert _save(fixture, ("compare", [WORKFLOW, "statistical.explore"], "pending"))["saved"]
    ran = plans.mark_covered(_current(fixture), ["statistical.explore"], "completed")
    assert [step.status for step in ran.steps] == ["done"]
    with TestClient(app) as client:
        assert _approve(client, _project_query(fixture)).status_code == 200


def test_a_plan_saved_before_is_corrected_by_the_next_update(fixture):  # noqa: F811
    _legacy(fixture, [WORKFLOW])
    assert _save(fixture, ("compare", [WORKFLOW], "pending"))["saved"] is False
    assert _current(fixture).steps[0].operation_ids == (WORKFLOW,)
    assert _save(fixture, ("compare", ["statistical.explore"], "pending"))["saved"]
    assert _current(fixture).steps[0].operation_ids == ("statistical.explore",)


def test_a_step_with_recorded_work_keeps_the_operations_it_was_saved_with(fixture):  # noqa: F811
    saved = (WORKFLOW, "test.proportions", "statistical.explore")
    _legacy(fixture, saved, completed_operation_ids=("test.proportions",))
    assert _save(fixture, ("compare", saved, "pending"))["saved"]
    [step] = _current(fixture).steps
    assert step.operation_ids == saved and step.completed_operation_ids == ("test.proportions",)


def test_a_closed_step_of_an_earlier_plan_is_not_asked_to_change(fixture):  # noqa: F811
    assert _save(fixture, ("old", [WORKFLOW], "failed"), ("new", ["statistical.explore"], "pending"))["saved"]
    assert _current(fixture).steps[0].operation_ids == (WORKFLOW,)


def test_an_earlier_step_called_done_without_a_receipt_names_its_work(fixture):  # noqa: F811
    _legacy(fixture, [WORKFLOW], status="done")
    assert _save(fixture, ("compare", [WORKFLOW], "done"))["saved"] is False
    assert _save(fixture, ("compare", ["statistical.explore"], "done"))["saved"]
    assert _current(fixture).steps[0].status == "pending"


def test_an_earlier_failed_step_keeps_its_operations(fixture):  # noqa: F811
    _legacy(fixture, [WORKFLOW], status="failed")
    assert _save(fixture, ("compare", [WORKFLOW], "failed"), ("new", ["statistical.explore"], "pending"))["saved"]
    assert _current(fixture).steps[0].operation_ids == (WORKFLOW,)

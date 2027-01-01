"""A request that was already clear is not refused, and an unclear one still is."""
from __future__ import annotations

import pandas as pd
import pytest

from tests.test_agent_plan_preflight import _arguments, _execute_tool, fixture  # noqa: F401
from tests.workflow_fixtures import model_branch, workflow_step
from workbench.agent.operations import _normalize_steps
from workbench.agent.orchestration_proposals import OrchestrationProposals
from workbench.contracts.common.errors import OperationValidationError
from workbench.data_operations.common import check_subset_filters
from workbench.lineage.node_index import read_node_index

ROADS = pd.DataFrame({"district": ["North Quay", "OldMill", "Harbour"], "season": ["dry", "wet", "dry"],
                      "traffic": [3.0, 9.0, 4.0], "rain": [1.0, 2.0, 3.0]})
REQUEST = "Fit traffic on rain without the Old Mill district."


def _look(columns, **spec):
    return workflow_step("look", "statistical.explore", {"operation": "tabulate", "selected_columns": columns, **spec})


FIT = workflow_step("fit", "model.genesis", {"branches": [model_branch("b", "traffic", ["rain"])]})


def _claims(steps, request=REQUEST):
    proposals = OrchestrationProposals.__new__(OrchestrationProposals)
    proposals._preflight_claimed_exclusions(
        {"changes": {"steps": steps}, "target": {"run_id": "r", "node_ref": "stage:cleaned"}, "expected_effect": []},
        request, frame=ROADS)


def test_listing_the_values_of_the_excluded_column_comes_before_the_exclusion():
    _claims([_look(["district"])])


@pytest.mark.parametrize("steps", [
    [FIT], [_look(["district"]), FIT], [_look(["season"])], [_look(["district", "season"])],
    [_look(["district"], options={"group_by": "season"})],
    [workflow_step("s", "statistical.explore", {"operation": "summarize", "selected_columns": ["traffic"]})],
])
def test_any_other_work_without_the_asked_exclusion_is_still_refused(steps):
    with pytest.raises(OperationValidationError, match="asks to exclude 'OldMill'"):
        _claims(steps)


@pytest.mark.parametrize("value,stored", [("Old Mill", "'OldMill'"), ("old_mill", "'OldMill'"), ("north quay", "'North Quay'")])
def test_a_value_spelled_another_way_is_refused_with_the_stored_one(value, stored):
    with pytest.raises(ValueError) as refused:
        check_subset_filters(ROADS, {"filters": [{"column": "district", "op": "ne", "value": value}]})
    assert f"It is stored as {stored}" in str(refused.value)
    assert not [name for name in ROADS.district if repr(name) != stored and name in str(refused.value)]


@pytest.mark.parametrize("value,held", [("1.5", "15"), ("1-5", "15"), ("A", "A+"), ("A-", "A+"), ("-1", "1"), ("<5", ">5"), ("1 5", "15")])
def test_signs_points_and_symbols_make_another_value(value, held):
    with pytest.raises(ValueError, match="has no value") as refused:
        check_subset_filters(pd.DataFrame({"grade": [held, "other"]}), {"filters": [{"column": "grade", "op": "ne", "value": value}]})
    assert "stored as" not in str(refused.value)


@pytest.mark.parametrize("value", ["Airport", "---", "Harbor"])
def test_a_value_the_column_does_not_hold_names_no_stored_value(value):
    with pytest.raises(ValueError) as refused:
        check_subset_filters(ROADS, {"filters": [{"column": "district", "op": "ne", "value": value}]})
    assert "stored" not in str(refused.value) and not [name for name in ROADS.district if name in str(refused.value)]


def test_a_step_title_is_kept_as_what_the_agent_says_the_step_does():
    step = {**_look(["district"]), "title": "List the districts"}
    done = _normalize_steps({"changes": {"steps": [step, {**FIT, "title": " List the districts "}]}, "expected_effect": ["Show counts"]})
    assert done["expected_effect"] == ["Show counts", "List the districts"]
    assert [set(item) & {"title"} for item in done["changes"]["steps"]] == [set(), set()]


@pytest.mark.parametrize("title", [7, "", None, ["a"]])
def test_a_title_that_is_no_text_is_left_to_be_refused(title):
    done = _normalize_steps({"changes": {"steps": [{**_look(["district"]), "title": title}]}, "expected_effect": []})
    assert "title" in done["changes"]["steps"][0]


def _submit(fixture, steps, **target):  # noqa: F811
    arguments = _arguments(fixture, steps)
    return _execute_tool(fixture, "run_operation", {**arguments, "target": {**arguments["target"], **target}})


def _summary():
    return workflow_step("look", "statistical.explore", {"operation": "summarize", "selected_columns": ["wage"], "options": {}})


def test_a_titled_step_is_accepted_and_the_person_sees_the_title(fixture):  # noqa: F811
    fixture.orchestrator.execution_policy = "proposal_only"
    pending = _submit(fixture, [{**_summary(), "title": "Describe wages"}])
    assert pending.ok, pending
    assert "Describe wages" in pending.output["proposal"]["expected_effect"]
    assert "title" not in pending.output["proposal"]["changes"]["steps"][0]


def test_another_unknown_step_field_is_still_refused(fixture):  # noqa: F811
    refused = _submit(fixture, [{**_summary(), "priority": "high"}])
    assert not refused.ok and "priority" in str(refused.error_details)


def test_a_claimed_exclusion_in_a_title_is_checked_like_any_effect():
    done = _normalize_steps({"changes": {"steps": [{**FIT, "title": "Fit excluding Old Mill"}]}, "expected_effect": []})
    proposals = OrchestrationProposals.__new__(OrchestrationProposals)
    with pytest.raises(OperationValidationError, match="expected_effect says it excludes 'OldMill'"):
        proposals._preflight_claimed_exclusions(
            {**done, "target": {"run_id": "r", "node_ref": "stage:cleaned"}}, "", frame=ROADS)


def test_a_full_node_key_is_the_same_node_where_run_and_node_agree(fixture):  # noqa: F811
    fixture.orchestrator.execution_policy = "proposal_only"
    index = read_node_index(fixture.project_root / "runs" / fixture.run_id)
    digest = index["stage:source"]["node_hash"]
    assert _submit(fixture, [_summary()], node_ref=f"{digest}::stage:source").ok
    changed = ("0" if digest[0] != "0" else "1") + digest[1:]
    for key in (f"{changed}::stage:source", f"{digest}::stage:other", f"{digest}::"):
        refused = _submit(fixture, [_summary()], node_ref=key)
        assert not refused.ok, key

"""A refused workflow is told what the session's own record shows: the proposal holding a step it named, or the
columns a row-only subset should keep.

Panels qr55-ask-7e702656, d011a69d and 6380e031: nine refusals named a step of the model's previous proposal, not
yet run (354, 355, 327, 352, 381, 106); seven sent data.subset with filters and no columns (054, 106, 381, 397).
"""
from types import SimpleNamespace

import pytest

from tests.test_agent_plan_preflight import _arguments, _execute_tool, fixture  # noqa: F401
from workbench.agent.validation_followups import earlier_step_note, subset_columns_note, unknown_step_ids

_SUBSET = {"step_id": "keep", "operation_id": "data.subset",
           "spec": {"columns": ["region", "event"], "filters": [{"column": "event", "op": "eq", "value": 1}]}}


def _reader(step_id="summary", **spec):
    return {"step_id": step_id, "operation_id": "statistical.explore",
            "spec": {"operation": "summarize", "selected_columns": ["event"], **spec}}


def _text(result):
    return " ".join(str(detail.get("message", "")) for detail in result.error_details or [])


@pytest.mark.parametrize("dependency", [{"depends_on": ["keep"]},
                                        {"source": {"from_step": "keep", "output": "produced_dataset"}}])
def test_a_step_of_the_pending_proposal_is_named_with_its_proposal(fixture, dependency):
    first = _execute_tool(fixture, "run_operation", _arguments(fixture, [_SUBSET]))
    assert first.ok and first.output.get("requires_confirmation"), first
    proposal_id = first.output["proposal"]["proposal_id"]
    step = _reader()
    if "depends_on" in dependency:
        step["depends_on"] = dependency["depends_on"]
    else:
        step["spec"]["source"] = dependency["source"]
    refused = _execute_tool(fixture, "run_operation", _arguments(fixture, [step]))
    assert not refused.ok and refused.error == "OperationValidationError"
    text = _text(refused)
    assert f"Step keep is in your proposal {proposal_id}, which has not run" in text
    assert '"operation_id": "data.subset"' in text


def test_an_unknown_step_no_proposal_defines_keeps_the_plain_refusal(fixture):
    refused = _execute_tool(fixture, "run_operation", _arguments(fixture, [{**_reader(), "depends_on": ["nowhere"]}]))
    assert not refused.ok and "depends on unknown step(s): nowhere" in _text(refused)
    assert "your proposal" not in _text(refused)


def test_a_row_only_subset_is_given_every_column_of_its_table(fixture):
    subset = {"step_id": "rows", "operation_id": "data.subset",
              "spec": {"filters": [{"column": "event", "op": "eq", "value": 1}]}}
    refused = _execute_tool(fixture, "run_operation", _arguments(fixture, [subset]))
    assert not refused.ok
    text = _text(refused)
    assert "To keep every column of the target table, set columns to [" in text
    assert '"event"' in text and '"region"' in text


@pytest.mark.parametrize("message", [
    "workflow step b depends on unknown step(s): a, c. depends_on names only step IDs in this changes.steps",
    "workflow step b source refers to unknown step: a",
])
def test_unknown_steps_are_read_from_either_refusal(message):
    assert unknown_step_ids(message)[0] == "a"


def test_a_ran_proposal_is_named_as_such_and_the_newest_wins():
    old = SimpleNamespace(proposal_id="p_old", changes={"steps": [{"step_id": "a", "operation_id": "data.subset"}]})
    new = SimpleNamespace(proposal_id="p_new", changes={"steps": [{"step_id": "a", "operation_id": "data.subset"}]})
    note = earlier_step_note("workflow step b source refers to unknown step: a", [old, new], lambda pid: "confirmed")
    assert note.startswith("Step a belongs to your proposal p_new (confirmed)")
    assert "inspect_completed_operations" in note


def test_a_long_step_is_named_without_its_text():
    step = {"step_id": "a", "operation_id": "data.subset", "spec": {"columns": ["c" * 50] * 20}}
    note = earlier_step_note("workflow step b source refers to unknown step: a",
                             [SimpleNamespace(proposal_id="p", changes={"steps": [step]})], lambda pid: "pending")
    assert "which has not run" in note and "as you sent it" not in note


@pytest.mark.parametrize("arguments,columns", [
    ({"changes": {"steps": [{"operation_id": "data.subset", "spec": {"filters": []}}] * 2}}, ["x"]),
    ({"changes": {"steps": [{"operation_id": "data.subset",
                             "spec": {"filters": [], "source": {"from_step": "s"}}}]}}, ["x"]),
    ({"changes": {"steps": [{"operation_id": "data.subset", "spec": {"filters": []}}]}}, [f"c{i}" for i in range(61)]),
    ({"changes": {"steps": [{"operation_id": "data.subset", "spec": {"filters": []}}]}}, None),
])
def test_a_subset_with_more_than_one_reading_gets_no_column_list(arguments, columns):
    assert subset_columns_note("data.subset spec is missing required field(s): columns", arguments, columns) is None


def test_the_changes_schema_says_steps_reference_only_their_own_request():
    from tests.test_v192_agent_argument_repair import _registry

    _, schemas, _ = _registry()
    branch = next(b for b in schemas["run_operation"]["oneOf"]
                  if b.get("properties", {}).get("operation_id", {}).get("const") == "operation.multi_step")
    assert "name only steps of this same request" in branch["properties"]["changes"]["description"]

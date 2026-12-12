"""A refused workflow is told what the session's own record shows: the proposal holding a step it named, or the
columns a row-only subset should keep.

Panels qr55-ask-7e702656, d011a69d and 6380e031: nine refusals named a step of the model's previous proposal, not
yet run (354, 355, 327, 352, 381, 106); seven sent data.subset with filters and no columns (054, 106, 381, 397).
"""
from types import SimpleNamespace

import pytest

from tests.test_agent_plan_preflight import _arguments, _execute_tool, fixture  # noqa: F401
from workbench.agent.validation_followups import earlier_step_note, unknown_step_ids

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


def test_a_row_only_subset_is_accepted_and_keeps_every_column(fixture):
    subset = {"step_id": "rows", "operation_id": "data.subset",
              "spec": {"filters": [{"column": "event", "op": "eq", "value": 1}]}}
    accepted = _execute_tool(fixture, "run_operation", _arguments(fixture, [subset]))
    assert accepted.ok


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


def test_the_changes_schema_says_steps_reference_only_their_own_request():
    from tests.test_v192_agent_argument_repair import _registry

    _, schemas, _ = _registry()
    branch = next(b for b in schemas["run_operation"]["oneOf"]
                  if b.get("properties", {}).get("operation_id", {}).get("const") == "operation.multi_step")
    assert "name only steps of this same request" in branch["properties"]["changes"]["description"]


def _workflow(*steps):
    return {"operation_id": "operation.multi_step", "changes": {"steps": list(steps)}}


def test_a_dependency_on_a_step_this_conversation_completed_is_met():
    """About 60 live refusals: depends_on named a step an earlier request had already run (describe, cox)."""
    from workbench.agent.validation_followups import without_completed_dependencies

    asked = []
    arguments = _workflow({"step_id": "km", "operation_id": "survival.kaplan_meier", "depends_on": ["describe", "own"]},
                          {"step_id": "own", "operation_id": "statistical.explore"})
    result = without_completed_dependencies(arguments, lambda: asked.append(1) or {"describe"})
    assert result["changes"]["steps"][0]["depends_on"] == ["own"] and asked == [1]


@pytest.mark.parametrize("step,completed", [
    ({"step_id": "km", "depends_on": ["describe"]}, set()),
    ({"step_id": "km", "depends_on": ["describe", "other"]}, {"describe"}),
    ({"step_id": "km", "depends_on": ["prep"], "spec": {"source": {"from_step": "prep"}}}, {"prep"}),
])
def test_a_dependency_not_yet_run_or_read_as_a_source_is_left_for_validation(step, completed):
    from workbench.agent.validation_followups import without_completed_dependencies

    arguments = _workflow(step)
    assert without_completed_dependencies(arguments, lambda: completed) == arguments


def test_records_are_not_read_when_every_dependency_is_in_the_request():
    from workbench.agent.validation_followups import without_completed_dependencies

    arguments = _workflow({"step_id": "a"}, {"step_id": "b", "depends_on": ["a"]})
    assert without_completed_dependencies(arguments, lambda: pytest.fail("read records")) == arguments


def test_only_steps_this_conversation_completed_count_as_met():
    from workbench.agent.orchestration_tools import OrchestrationTools

    def record(session, status, step_status):
        return SimpleNamespace(status=status, chain_id="chain", agent_session_id=session,
                               outputs={"workflow_state": {"steps": {"describe": {"status": step_status}}}})

    def met(*records):
        owner = SimpleNamespace(operation_store=SimpleNamespace(list_records=lambda: list(records)))
        arguments = _workflow({"step_id": "km", "depends_on": ["describe"]})
        result = OrchestrationTools._without_completed_dependencies(owner, arguments, session_id="s", chain_id="chain")
        return result["changes"]["steps"][0]["depends_on"] == []

    assert met(record("s", "completed", "completed"))
    assert not met(record("other", "completed", "completed"))
    assert not met(record("s", "failed", "completed"))
    assert not met(record("s", "completed", "failed"))


def _reading(*steps, target_run="run-a"):
    return {"operation_id": "operation.multi_step", "target": {"run_id": target_run, "node_ref": "stage:cleaned"},
            "changes": {"steps": list(steps)}}


@pytest.mark.parametrize("nodes,target,met", [
    (["derived"], "stage:cleaned", False),
    (["derived"], "derived", True),
    (["derived", "other"], "derived", False),
    ([None], "stage:cleaned", False),
])
def test_an_earlier_transform_cannot_be_removed_as_order_only_on_an_unrelated_frame(nodes, target, met):
    from workbench.agent.orchestration_tools import OrchestrationTools

    records = [SimpleNamespace(
        status="completed", agent_session_id="session", chain_id="chain", target={"run_id": "run-a"},
        changes={"steps": [{"step_id": "chosen", "operation_id": "data.subset"}]},
        outputs={"workflow_state": {"steps": {"chosen": {
            "status": "completed", "produced_dataset": {"node_ref": node} if node else None}}}}) for node in nodes]
    owner = SimpleNamespace(operation_store=SimpleNamespace(list_records=lambda: records))
    request = _reading({"step_id": "fit", "operation_id": "model.genesis", "depends_on": ["chosen"]})
    request["target"]["node_ref"] = target
    result = OrchestrationTools._without_completed_dependencies(owner, request, session_id="session", chain_id="chain")
    assert result["target"] == request["target"]
    assert result["changes"]["steps"][0]["depends_on"] == ([] if met else ["chosen"]), (
        "Require an explicit table binding before removing a completed data dependency")


def _aggregate_then_ratio():
    return (
        {"step_id": "agg", "operation_id": "data.aggregate", "depends_on": ["subset"],
         "spec": {"group_by": ["location"], "source": {"from_step": "subset", "output": "produced_dataset"}}},
        {"step_id": "ratio", "operation_id": "data.feature_recipe", "depends_on": ["agg"],
         "spec": {"output": "r", "source": {"from_step": "agg", "output": "produced_dataset"}}},
    )


def test_steps_reading_a_table_an_earlier_request_produced_target_that_table():
    """40 live refusals (qrdata 381): source named a subset step that an earlier request had run."""
    from workbench.agent.validation_followups import reading_completed_output

    table = "data-subset:sha256:abc"
    result = reading_completed_output(_reading(*_aggregate_then_ratio()), lambda: {"subset": {("run-a", table)}})
    agg, ratio = result["changes"]["steps"]
    assert result["target"] == {"run_id": "run-a", "node_ref": table}
    assert "source" not in agg["spec"] and agg["depends_on"] == [] and ratio["spec"]["source"]["from_step"] == "agg"


@pytest.mark.parametrize("steps,tables,target_run", [
    ("one step reads the target", {"subset": {("run-a", "t")}}, "run-a"),
    ("as built", {"subset": {("run-a", "t"), ("run-a", "u")}}, "run-a"),
    ("as built", {"subset": {("run-b", "t")}}, "run-a"),
    ("as built", {}, "run-a"),
])
def test_a_source_with_more_than_one_reading_is_left_for_validation(steps, tables, target_run):
    from workbench.agent.validation_followups import reading_completed_output

    built = list(_aggregate_then_ratio())
    if steps == "one step reads the target":
        built.append({"step_id": "plain", "operation_id": "statistical.explore", "spec": {"operation": "summarize"}})
    arguments = _reading(*built, target_run=target_run)
    assert reading_completed_output(arguments, lambda: tables) == arguments


def test_the_orchestrator_reads_tables_only_from_this_conversations_completed_steps():
    from workbench.agent.orchestration_tools import OrchestrationTools

    def record(session, node):
        return SimpleNamespace(status="completed", chain_id="chain", agent_session_id=session,
                               target={"run_id": "run-a", "node_ref": "stage:cleaned"},
                               outputs={"workflow_state": {"steps": {"subset": {
                                   "status": "completed", "produced_dataset": {"node_ref": node}}}}})

    def target(*records):
        owner = SimpleNamespace(operation_store=SimpleNamespace(list_records=lambda: list(records)))
        result = OrchestrationTools._without_completed_dependencies(owner, _reading(*_aggregate_then_ratio()),
                                                                     session_id="s", chain_id="chain")
        return result["target"]["node_ref"]

    assert target(record("s", "data-subset:one")) == "data-subset:one"
    assert target(record("other", "data-subset:one")) == "stage:cleaned"
    assert target(record("s", "data-subset:one"), record("s", "data-subset:two")) == "stage:cleaned"

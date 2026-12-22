"""Check that proposed, refused and completed workflows preserve their input tables."""

from types import SimpleNamespace

import pandas as pd
import pytest

from tests.workflow_fixtures import dependent_step, workflow_step
from tests.test_agent_plan_preflight import _arguments, _execute_tool, fixture  # noqa: F401
from tests.test_v192_agent_chain_two_period import confirm, design_fixture
from workbench.agent.validation_followups import (
    earlier_step_note,
    model_owner_from_dependencies,
    reading_completed_output,
    unknown_step_ids,
    without_completed_dependencies,
)

from workbench.agent.orchestration_tools import OrchestrationTools
from workbench.contracts.common.errors import OperationValidationError
from workbench.research_intents import compile_intent

_SUBSET = workflow_step("keep", "data.subset",
    {"columns": ["region", "event"], "filters": [{"column": "event", "op": "eq", "value": 1}]})


def _reader(step_id="summary", **spec):
    return workflow_step(step_id, "statistical.explore",
        {"operation": "summarize", "selected_columns": ["event"], **spec})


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
    subset = workflow_step("rows", "data.subset", {"filters": [{"column": "event", "op": "eq", "value": 1}]})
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


@pytest.mark.parametrize("step", [
    dict(_reader(), spec=["bad"]), dict(_reader(), depends_on="rows"),
    _reader(source={"from_step": ["x"], "output": "produced_dataset"}),
    _reader(source={"from_step": "x", "output": []}),
])
def test_malformed_step_returns_a_correctable_refusal(fixture, step):
    result = _execute_tool(fixture, "run_operation", _arguments(fixture, [step]))
    assert not result.ok and result.error in {"invalid_tool_arguments", "OperationValidationError"}
    assert result.error_details, "Return the field error through the tool before looking up previous tables"


def test_source_retry_preserves_target_choice_and_never_suggests_a_summary_as_a_table(fixture):
    bad = _execute_tool(fixture, "run_operation", _arguments(fixture, [_reader(source="target")]))
    assert not bad.ok and "omit spec.source" in _text(bad)
    proposal = SimpleNamespace(proposal_id="p", changes={"steps": [_reader()]})
    note = earlier_step_note("source refers to unknown step: summary", [proposal], lambda _: "confirmed")
    assert "does not produce a dataset" in note and "target that node" not in note


def test_a_long_step_is_named_without_its_text():
    step = workflow_step("a", "data.subset", {"columns": ["c" * 50] * 20})
    note = earlier_step_note("workflow step b source refers to unknown step: a",
                             [SimpleNamespace(proposal_id="p", changes={"steps": [step]})], lambda pid: "pending")
    assert "which has not run" in note and "as you sent it" not in note


def test_the_changes_schema_distinguishes_local_dependencies_from_prior_tables():
    from tests.test_v192_agent_argument_repair import _registry

    _, schemas, _ = _registry()
    branch = next(b for b in schemas["run_operation"]["oneOf"]
                  if b.get("properties", {}).get("operation_id", {}).get("const") == "operation.multi_step")
    guidance = branch["properties"]["changes"]["description"]
    assert "Keep dependent steps together" in guidance
    assert "verified prior table" in guidance and "spec.source" in guidance
    assert "depends_on alone never selects input" in guidance


def _workflow(*steps):
    return {"operation_id": "operation.multi_step", "changes": {"steps": list(steps)}}


def test_a_dependency_on_a_step_this_conversation_completed_is_met():
    """About 60 live refusals: depends_on named a step an earlier request had already run (describe, cox)."""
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
    arguments = _workflow(step)
    assert without_completed_dependencies(arguments, lambda: completed) == arguments


def test_records_are_not_read_when_every_dependency_is_in_the_request():
    arguments = _workflow({"step_id": "a"}, {"step_id": "b", "depends_on": ["a"]})
    assert without_completed_dependencies(arguments, lambda: pytest.fail("read records")) == arguments


def test_only_steps_this_conversation_completed_count_as_met():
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
        dependent_step("agg", "data.aggregate", ["subset"],
            {"group_by": ["location"], "source": {"from_step": "subset", "output": "produced_dataset"}}),
        dependent_step("ratio", "data.feature_recipe", ["agg"],
            {"output": "r", "source": {"from_step": "agg", "output": "produced_dataset"}}),
    )


def test_steps_reading_a_table_an_earlier_request_produced_target_that_table():
    """40 live refusals (qrdata 381): source named a subset step that an earlier request had run."""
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
    built = list(_aggregate_then_ratio())
    if steps == "one step reads the target":
        built.append(workflow_step("plain", "statistical.explore", {"operation": "summarize"}))
    arguments = _reading(*built, target_run=target_run)
    assert reading_completed_output(arguments, lambda: tables) == arguments


def test_the_orchestrator_reads_tables_only_from_this_conversations_completed_steps():
    def record(session, node, **binding):
        output = {"node_ref": node, **binding} if node else None
        return SimpleNamespace(status="completed", chain_id="chain", agent_session_id=session,
                               target={"run_id": "run-a", "node_ref": "stage:cleaned"},
                               outputs={"workflow_state": {"steps": {"subset": {
                                   "status": "completed", "produced_dataset": output}}}})

    def target(*records):
        owner = SimpleNamespace(operation_store=SimpleNamespace(list_records=lambda: list(records)))
        result = OrchestrationTools._without_completed_dependencies(owner, _reading(*_aggregate_then_ratio()),
                                                                     session_id="s", chain_id="chain")
        return result["target"]["node_ref"]

    assert target(record("s", "data-subset:one")) == "data-subset:one"
    assert target(record("other", "data-subset:one")) == "stage:cleaned"
    assert target(record("s", "data-subset:one"), record("s", "data-subset:two")) == "stage:cleaned"
    table, summary = record("s", "t"), record("s", None)
    assert target(table, summary) == target(summary, table) == "stage:cleaned"
    assert target(table, record("other", None)) == "t"
    assert target(record("s", "t", run_id="other")) == "stage:cleaned"
    summary.changes = {"steps": [{"step_id": "subset", "operation_id": "statistical.explore"}]}
    summary.outputs = table.outputs
    assert target(summary) == "stage:cleaned", "A summary cannot publish a table even if the record claims it did"


@pytest.mark.parametrize("invalid", ["subset", None, False, [{}]])
def test_retargeting_cannot_consume_an_invalid_dependency(invalid):
    request = _reading(dict(_aggregate_then_ratio()[0], depends_on=invalid))
    assert reading_completed_output(request, lambda: {"subset": {("run-a", "t")}}) is request


def test_recipe_inputs_wait_for_materialization_without_losing_source_types(tmp_path, monkeypatch):
    from tests.test_research_orchestration import compose, goal
    frame = pd.DataFrame({"amount": range(1, 41), "height": [45, 55, 65, 63, 62] * 8, "other": range(40)})
    derive = goal("statistical.derive_numeric", recipes=[
        {"operator": "natural_log", "input_columns": ["amount"], "output_name": "logged"}])
    explore = {**goal("statistical.explore", operation="summarize_detail", selected_columns=["logged"]), "from": [1]}
    model = goal("model.ols", outcome="height", predictors=["logged"])
    intent = compose(derive, explore, {**model, "from": [2]})
    _, research, types = compile_intent(intent, {}, frame)
    assert research["input_checks"][-1] == {
        "step_id": "goal3", "status": "deferred", "code": "UPSTREAM_SOURCE_PENDING"}
    assert types == {name: str(frame[name].dtype) for name in ("height", "amount")}
    assert compile_intent(compose(derive, {**model, "from": [1]}), {}, frame)[2] == types
    for bad in (compose(derive, model), compose(derive, explore, {
            **goal("model.ols", outcome="height", predictors=["misspelled"]), "from": [2]})):
        with pytest.raises(OperationValidationError, match="missing column"):
            compile_intent(bad, {}, frame)
    case = design_fixture(tmp_path, monkeypatch, frame)
    proposal = _execute_tool(case, "run_operation", {
        "intent": intent, "source": {"run_id": case.run_id, "node_ref": "stage:source"}})
    assert proposal.ok and proposal.output["requires_confirmation"], proposal
    done = confirm(case, proposal)
    assert done.status == "completed", done.error
    fitted = case.orchestrator.context_provider.executed_workflow_results(done)[-1]
    result, = fitted["model_estimates"]["models"]
    assert result["nobs"] == len(frame) and any(row["term"] == "logged" for row in result["coefficients"])


def test_pack_proposal_validates_the_materialized_recipe_on_both_routes(tmp_path, monkeypatch):
    from tests.test_p7_adoption_calls import _synthetic_control_case
    from tests.test_research_orchestration import compose, goal
    wide, options = _synthetic_control_case()
    frame = wide.assign(period=options.pop("periods")).melt(id_vars="period", var_name="unit", value_name="value")
    frame["volume"] = frame["value"].abs() + 1
    options.update(unit_column="unit", time_column="period")
    derive = goal("statistical.derive_numeric", recipes=[
        {"operator": "natural_log", "input_columns": ["volume"], "output_name": "logged"}])
    explore = {**goal("statistical.explore", operation="summarize_detail", selected_columns=["logged"]), "from": [1]}
    estimate = {**goal("synthetic_control.fit", outcomes=["logged"], options=options), "from": [2]}
    intent = compose(derive, explore, estimate)
    steps, research, _ = compile_intent(intent, {}, frame)
    assert research["input_checks"][-1]["code"] == "UPSTREAM_SOURCE_PENDING"
    case = design_fixture(tmp_path, monkeypatch, frame)
    for args in (_arguments(case, steps), {"intent": intent, "source": {
            "run_id": case.run_id, "node_ref": "stage:source"}}):
        proposal = _execute_tool(case, "run_operation", args)
        assert proposal.ok and proposal.output["requires_confirmation"], (
            "Defer checks on a declared recipe until the pack receives the computed column", proposal)
    done = confirm(case, proposal)
    assert done.status == "completed", done.error


def test_explicit_source_repair_fits_only_the_confirmed_rows(tmp_path, monkeypatch):
    sample = pd.DataFrame({"active": [1] * 40 + [0] * 20, "arm": [0, 1] * 30,
                           "score": [1, 5, 3, 7] * 10 + [50, 2] * 10})
    case = design_fixture(tmp_path, monkeypatch, sample)
    subset = workflow_step("eligible", "data.subset", {"filters": [{"column": "active", "op": "eq", "value": 1}]})
    created = _execute_tool(case, "run_operation", _arguments(case, [subset]))
    assert created.ok and created.output["requires_confirmation"], created
    produced = confirm(case, created)
    assert produced.status == "completed", produced.error
    binding = produced.outputs["workflow_state"]["steps"]["eligible"]["produced_dataset"]
    def recorded_step():
        read = _execute_tool(case, "inspect_completed_operations", {"run_id": case.run_id, "node_id": "stage:source"})
        operation, = read.output["completed_operations"]
        step, = operation["workflow"]["steps"]
        return step

    step = recorded_step()
    assert "inspect_data_schema" in step, "Offer an exact scoped inspection when step names cannot select a table"
    inspect = step["inspect_data_schema"]
    assert inspect == {"run_id": case.run_id, "node_id": binding["node_ref"]}
    checked = _execute_tool(case, "inspect_data_schema", inspect)
    assert checked.ok and checked.output["inspected_address"]["target"]["node_ref"] == binding["node_ref"]
    analysis = dependent_step("contrast", "model.genesis", ["eligible"], {"model_family": "ols", "branches": [
                    {"branch_id": "difference", "model_family": "ols", "outcome": "score", "predictors": ["arm"]}]})
    prior = _arguments(case, [analysis])
    incorrect = _execute_tool(case, "run_operation", dict(prior, prepare_only=True))
    assert not incorrect.ok, "Never prepare the original frame when the only declared dependency produced a subtable"
    receipt, = case.orchestrator.context_provider.executed_workflow_results(produced)
    source = receipt["input_for_next_step"]["spec.source"]
    assert source == {"from_step": "eligible", "output": "produced_dataset"}
    repaired = dict(analysis, spec={**analysis["spec"], "source": source})
    proposal = _execute_tool(case, "run_operation", _arguments(case, [repaired]))
    assert proposal.ok and proposal.output["requires_confirmation"], proposal
    assert proposal.output["proposal"]["target"]["node_ref"] == binding["node_ref"]
    done = confirm(case, proposal)
    assert done.status == "completed", done.error
    evidence = case.orchestrator.context_provider.executed_workflow_results(done)[0]
    model, = evidence["model_estimates"]["models"]
    assert model["nobs"] == 40
    term, = [row for row in model["coefficients"] if row["term"] == "arm"]
    assert abs(term["estimate"] - 4) < 1e-12
    assert "from_step" in str(incorrect.error_details), "Give the exact source repair on a rejected data dependency"
    binding["content_sha256"] = "0" * 64
    case.orchestrator.operation_store.append_status(produced.record_id, "completed", outputs=produced.outputs)
    assert "inspect_data_schema" not in recorded_step(), "A stale output must not recommend a table"


@pytest.mark.parametrize("consumer,fields", [
    ("data.aggregate", {"output": "model_result"}),
    ("data.aggregate", {"output": "produced_dataset", "other": "sample"}),
    ("unregistered", {"output": "produced_dataset"}),
])
def test_never_discard_an_unverified_source(consumer, fields):
    step = workflow_step("summary", consumer, {"source": {"from_step": "trim", **fields}})
    request = {"operation_id": "operation.multi_step", "changes": {"steps": [step]},
               "target": {"run_id": "run", "node_ref": "raw"}}
    assert reading_completed_output(request, lambda: {"trim": {("run", "sample")}}) is request


def test_empty_adjustment_roles_explain_the_requested_model_route_without_changing_methods():
    from workbench.agent.workflow_contracts import validate_workflow_steps
    from workbench.research_orchestration import compose_roles

    method = "treatment_effects.estimate"
    declarations = compose_roles([method, "matching.att", "iv.gmm"])
    for name in (method, "matching.att"):
        assert declarations[name]["minimum_items"]["covariates"] == 1
    assert declarations["iv.gmm"]["minimum_items"]["instruments"] == 1
    frame = pd.DataFrame({"price": [1, 2, 3, 4], "coupon": [1, 0, 0, 1]})
    roles = {"outcome": "price", "treatment": "coupon", "covariates": []}
    options = {"method": "ra", "estimand": "ATE"}
    direct = workflow_step("effect", method, {
        "column_bindings": roles, "input_mode": "frame", "options": options})
    with pytest.raises(OperationValidationError, match="unadjusted regression"):
        validate_workflow_steps([direct], available_columns=list(frame))
    for intent in ({"design": "treatment_effect", **roles, **options},
                   {"design": "compose", "goals": [{"capability": method, "bindings": dict(roles, options=options)}]}):
        with pytest.raises(OperationValidationError, match="unadjusted regression"):
            compile_intent(intent, {}, frame)


def test_one_proposal_keeps_the_requested_unadjusted_model_on_the_derived_frame(tmp_path, monkeypatch):
    case = design_fixture(tmp_path, monkeypatch, pd.DataFrame({
        "eligible": [True] * 40 + [False] * 20, "coupon": [1, 0, 0, 1] * 15,
        "price": [4, 9, 7, 6] * 10 + [40, 11, 9, 42] * 5}))
    args = {"source": {"run_id": case.run_id, "node_ref": "stage:source"},
            "intent": {"design": "compose", "goals": [
                {"capability": "data.subset", "bindings": {
                    "filters": [{"column": "eligible", "op": "eq", "value": True}]}},
                {"capability": "model.ols", "from": [1],
                 "bindings": {"outcome": "price", "predictors": ["coupon"]}}]}}
    result = _execute_tool(case, "run_operation", args)
    assert result.ok and result.output["requires_confirmation"], result
    done = confirm(case, result)
    assert done.status == "completed", done.error
    _, fitted = case.orchestrator.context_provider.executed_workflow_results(done)
    model, = fitted["model_estimates"]["models"]
    term, = [x for x in model["coefficients"] if x["term"] == "coupon"]
    assert model["nobs"] == 40 and term["estimate"] == pytest.approx(-3)


def _margins(**spec):
    return dependent_step("margins", "postestimation.margins", ["logit_main"],
        {"model_ref": "logit_1", "variables": ["income_k"], **spec})


@pytest.mark.parametrize("saved, spec, bound", [
    ({"logit_main": {"20261215_075139_270775_41c699c9:logit_1", "20261215_075139_270775_41c699c9:checks_logit_1"}},
     {}, "20261215_075139_270775_41c699c9"),
    ({"logit_main": {"r1:logit_1", "r2:logit_1"}}, {}, None),
    ({"logit_main": {"r1:probit_1"}}, {}, None),
    ({"logit_main": {"r1:logit_1"}}, {"model_run_id": "20261215_075203_695836_b92d0267"}, None),
    ({"logit_main": {"r1:logit_1"}}, {"model_ref": "step:fit:main"}, None),
])
def test_a_model_reference_reads_the_run_where_the_step_it_depends_on_saved_that_model(saved, spec, bound):
    from workbench.agent import tools
    arguments = _workflow(_margins(**spec))
    notes = []
    token = tools._TOOL_NOTES.set(notes)
    try:
        result = model_owner_from_dependencies(arguments, lambda: saved)
    finally:
        tools._TOOL_NOTES.reset(token)
    written = result["changes"]["steps"][0]["spec"]
    if bound is None:
        assert result == arguments and notes == []
    else:
        assert written["model_run_id"] == bound and len(notes) == 1 and "logit_main saved it" in notes[0]


def test_a_model_reference_with_no_earlier_dependency_reads_no_records():
    arguments = _workflow({"step_id": "fit", "operation_id": "statistical.explore"},
                          {**_margins(), "depends_on": ["fit"]})
    assert model_owner_from_dependencies(arguments, lambda: pytest.fail("read records")) == arguments


@pytest.mark.parametrize("status, expected", [
    ("confirmed", 'read its table with spec.source={"from_step": "derive_log_wage", "output": "produced_dataset"}'),
    ("pending", "which has not run; send both steps in one request"),
])
def test_a_missing_column_an_earlier_step_makes_is_named_with_that_step(status, expected):
    from workbench.agent.validation_followups import earlier_column_note

    recipe = workflow_step("derive_log_wage", "data.feature_recipe",
        {"recipes": [{"operator": "natural_log", "input_columns": ["wage"], "output_name": "log_wage"}]})
    message = ("workflow step model_main references missing column(s): log_wage. Columns it can read: "
               "education, experience, female, wage.")
    note = earlier_column_note(message, [SimpleNamespace(proposal_id="p1", changes={"steps": [recipe]})],
                               lambda _: status)
    assert note.startswith("log_wage is made by step derive_log_wage of your proposal p1") and expected in note
    assert earlier_column_note(message.replace("log_wage", "other"), [SimpleNamespace(
        proposal_id="p1", changes={"steps": [recipe]})], lambda _: status) is None

"""Panels qr55-ask-7e702656-20261209 and qr55-ask-d011a69d-20261210: refusals with one reading that offered no patch.

Nine run_operation calls sent changes = {"steps": [...], "playbook": null}: changes takes steps or playbook, and the
null was read as a playbook of the wrong type. Six calls ran a prepared step as {"operation_id", "operation_version",
"plan_step_id"} after the prepare result said to run it by its plan_step_id; the refusal read them as the full
proposal form, listed six missing fields and told the model to remove plan_step_id.
"""
import asyncio
import json
import copy

from jsonschema import Draft202012Validator

from tests.test_agent_tool_contract_recovery import _request
from tests.test_v192_agent_argument_repair import _execute, _offered, _patched, _registry
from tests.test_agent_plan_preflight import fixture  # noqa: F401
from workbench.agent.argument_repair import argument_repair


def test_new_proposal_repair_keeps_the_binding_and_stops_at_review(tmp_path, monkeypatch):
    from tests.test_agent_plan_preflight import _execute_tool
    from tests.test_research_intents import DID, data, design_fixture

    case = design_fixture(tmp_path, monkeypatch, data())
    new = {"source": {"run_id": case.run_id, "node_ref": "stage:source"}, "intent": DID}
    mixed = dict(new, operation_id="operation.multi_step")
    refused = _execute_tool(case, "run_operation", mixed)
    assert not refused.ok and refused.error == "invalid_tool_arguments"
    detail = refused.error_details[0]
    assert detail.get("unexpected_fields") == ["operation_id"], "For source and intent do not suggest a missing target"
    corrected = _patched(mixed, detail["example_arguments_patch"])
    assert corrected == new
    result = _execute_tool(case, "run_operation", corrected)
    assert result.ok and result.output["requires_confirmation"] and not case.orchestrator.operation_store.list_records()


def test_scoped_repair_only_suggests_valid_new_proposals(tmp_path):
    from dataclasses import replace
    from types import SimpleNamespace
    from tests.test_research_intents import DID
    from workbench.agent.plans import Plan, PlanProposalRef, PlanStep, PlanStore
    from workbench.agent.tool_batches import _invoke

    registry, _, calls = _registry()
    core = SimpleNamespace(tools=registry.descriptors(), tool_runtime=registry, _steps_used=3,
                           repository=SimpleNamespace(root=tmp_path), session_id="chain")
    store = PlanStore(tmp_path)
    step = PlanStep("draft", "Inspect", ("statistical.explore",))
    plan = Plan("p", 1, "draft", "Inspect", (), (step,), ("analyze",))
    store.save("chain", plan)

    def hint(args, mode, **scope):
        call = {"tool_id": "run_operation", "arguments": args}
        result = asyncio.run(_invoke(core, call, dict(scope, discovery=mode, offered_tools=["run_operation"])))
        assert result.error == "tool_not_offered" and not calls
        return result.error_details[0].get("example_arguments_patch")

    clean = {"source": _request()["target"], "intent": DID}
    bad = dict(clean, plan_step_id="draft", operation_id="operation.multi_step", intent=json.dumps(DID)[:-1])
    assert _patched(bad, hint(bad, True)) == clean
    workflow = _request()
    assert not hint(dict(workflow, plan_step_id="draft"), "workflow"), "Reject unsupported operations"
    workflow["changes"]["steps"][0]["spec"]["operation"] = "summarize_detail"
    direct = dict(workflow, plan_step_id="draft")
    assert _patched(direct, hint(direct, "workflow")) == workflow
    assert not hint(direct, True) and not hint(bad, True, allowed_operations=[])
    incomplete = {"design": "compose", "goals": [{"capability": "statistical.explore", "bindings": {}}]}
    assert not hint(dict(bad, intent=incomplete), True), "Check capability bindings before offering a retry"
    dangling = copy.deepcopy(direct)
    dangling["changes"]["steps"][0]["depends_on"] = ["missing"]
    assert not hint(dangling, "workflow"), "Check local dependencies before offering a retry"
    for extra in ({"prepare_only": True}, {"intent": '{"design":'}, {"operation_id": "model.rerun"}):
        assert not hint({**bad, **extra}, True)
    bound = replace(step, proposal_ref=PlanProposalRef("prepared", 1, "a" * 64))
    store.save("chain", replace(plan, version=2, steps=(bound,)))
    assert not hint(bad, True) and not hint(direct, "workflow")


def test_compose_retry_checks_links_before_suggesting_a_valid_shape():
    from tests.test_research_orchestration import compose, goal

    registry, _, calls = _registry()
    model = goal("model.ols", outcome="score", predictors=["hours"])
    diagnostic = goal("model.white_test")

    def refused(*goals):
        new = {"source": _request()["target"], "intent": compose(*goals)}
        mixed = dict(new, operation_id="operation.multi_step")
        result = _execute(registry, "run_operation", mixed)
        assert result.error == "invalid_tool_arguments" and not calls
        return result.error_details[0]

    for goals in [(diagnostic,), (model, model, diagnostic), (dict(model, **{"from": [1]}),)]:
        detail = refused(*goals)
        assert "example_arguments_patch" not in detail, "Do not propose a retry with unresolved dependencies"
        assert "Goal" in detail["message"] and detail["path"].startswith("intent.goals")
    assert refused(model, diagnostic)["example_arguments_patch"] == [{"op": "remove", "path": "/operation_id"}]


def test_repair_never_advertises_unbound_or_denied_steps(tmp_path, monkeypatch):
    from tests.test_research_intents import data, design_fixture
    from tests.test_research_orchestration import compose, goal
    from tests.test_research_recovery import execute
    from workbench.agent.permission_config import MISSING_PERMISSIONS_REVISION, save_project_permission_settings
    from workbench.agent.tool_batches import _invoke, ran_nothing

    case = design_fixture(tmp_path, monkeypatch, data())
    source = {"run_id": case.run_id, "node_ref": "stage:source"}
    bare = {"source": source, "intent": {"design": "model.white_test"}}
    args = dict(bare, operation_id="operation.multi_step",
                intent=compose(goal("model.ols", outcome="value", predictors=["time"])))
    _, core = case.orchestrator._chain("chain-a")

    def scoped():
        call = {"tool_id": "run_operation", "tool_call_id": "mixed", "arguments": args}
        return asyncio.run(_invoke(core, call, {"discovery": True, "offered_tools": ["run_operation"]}))

    invalid = execute(case, dict(bare, intent=compose(goal("model.white_test"))))
    assert invalid.error == "OperationValidationError", "Keep the public validation code for unresolved inputs"
    assert "example_arguments_patch" in scoped().error_details[0]
    save_project_permission_settings(case.project_root, expected_revision=MISSING_PERMISSIONS_REVISION,
        payload={"deny": [{"class": "high", "operation_id": "model.genesis"}]})
    assert not ran_nothing(core, scoped()), "Keep policy refusals in the recovery budget"
    for result in (execute(case, bare), scoped(), execute(case, args)):
        assert result.error in {"invalid_tool_arguments", "tool_not_offered"}
        assert "example_arguments_patch" not in str(result.error_details), "Check the proposed steps and current policy"
    assert not case.orchestrator.operation_store.list_records()


def test_generic_repair_keeps_preparation_and_registered_references():
    from tests.test_research_intents import DID

    registry, _, calls = _registry()
    new = {"source": _request()["target"], "intent": DID}
    ref = "opreq:" + "a" * 32 + ":0"
    for args in (dict(new, prepare_only=True), dict(new, request_ref=ref), dict(new, operation_id="model.rerun"),
                 {"request_ref": ref, "prepare_only": True}):
        result = _execute(registry, "run_operation", args)
        assert result.error == "invalid_tool_arguments" and not calls
        assert not any("example_arguments_patch" in d for d in result.error_details), (
            "Never suggest dropping a requested preflight, reference or conflicting operation")


def _with_null_playbook():
    arguments = _request()
    arguments["changes"] = {**arguments["changes"], "playbook": None}
    return arguments


def test_a_null_for_a_field_that_takes_no_null_is_read_as_not_given():
    """Approved 2026-12-10 (user: "Approve both"), replacing the offered-but-unapplied patch of 719e45f9: the
    exploratory round on 6145eae5 still lost four turns to playbook: null beside steps."""
    registry, _, calls = _registry()
    result = _execute(registry, "run_operation", _with_null_playbook())
    assert result.ok and len(calls) == 1 and "playbook" not in calls[0]["changes"]


def test_the_patch_for_a_null_is_still_offered_where_it_is_computed():
    _, schemas, _ = _registry()
    arguments = _with_null_playbook()
    detail = argument_repair(schemas["run_operation"], arguments)
    patch = detail["example_arguments_patch"] if isinstance(detail, dict) else detail
    assert {"op": "remove", "path": "/changes/playbook"} in (patch or [])


def test_a_null_for_a_required_field_gets_no_patch():
    schema = {"type": "object", "required": ["spec"], "additionalProperties": False,
              "properties": {"spec": {"type": "object"}}}
    assert argument_repair(schema, {"spec": None}) is None


def test_a_null_where_null_is_allowed_is_left_alone():
    schema = {"type": "object", "additionalProperties": False,
              "properties": {"note": {"type": ["string", "null"]}, "count": {"type": "integer"}}}
    assert argument_repair(schema, {"note": None, "count": "3"}) is None


def test_a_prepared_step_named_with_its_operation_or_its_whole_proposal_reaches_the_handler():
    """64 live refusals sent a full proposal with plan_step_id; the handler checks both against the plan step."""
    registry, _, calls = _registry()
    for arguments in ({"operation_id": "operation.multi_step", "operation_version": "v1", "plan_step_id": "estimate_att"},
                      {**_request(), "plan_step_id": "estimate_att"}):
        assert _execute(registry, "run_operation", arguments).ok
    assert len(calls) == 2


def test_the_patch_never_mutates_the_call():
    _, schemas, _ = _registry()
    arguments = _with_null_playbook()
    before = copy.deepcopy(arguments)
    argument_repair(schemas["run_operation"], arguments)
    assert arguments == before


def test_preparing_a_step_of_the_open_plan_names_the_exact_call_that_runs_it(fixture):
    import json

    from tests.test_agent_plan_preflight import SESSION, _execute_tool, _prepare, _test_step

    saved = _execute_tool(fixture, "update_plan", {"question": "Compare the groups", "steps": [
        {"step_id": "compare", "title": "compare", "operation_ids": ["test.proportions"]}]})
    assert saved.ok and saved.output["saved"]
    prepared = _prepare(fixture, _test_step(["a", "b"]))
    assert prepared.ok and prepared.output["plan_step_id"] == "compare"
    call = json.dumps({"plan_step_id": "compare"})
    assert call in prepared.output["guidance"] and "no other field" in prepared.output["guidance"]
    assert fixture.orchestrator.plan_store.current(SESSION).steps[0].step_id == "compare"


def test_preparing_with_no_matching_plan_step_says_how_to_run_it(fixture):
    """qrdata.222 (panel qr55-ask-6380e031-20261210) prepared with no plan step, then sent its proposal_id as plan_step_id."""
    from tests.test_agent_plan_preflight import _prepare, _test_step

    prepared = _prepare(fixture, _test_step(["a", "b"]))
    assert prepared.ok and "plan_step_id" not in prepared.output
    guidance = prepared.output["guidance"]
    assert "without prepare_only" in guidance and "proposal_id is not a plan_step_id" in guidance


def test_a_proposal_id_sent_as_plan_step_id_is_named_as_one(fixture):
    from tests.test_agent_plan_preflight import _execute_tool, _prepare, _test_step

    prepared = _prepare(fixture, _test_step(["a", "b"]))
    proposal_id = prepared.output["proposal_ref"]["proposal_id"]
    refused = _execute_tool(fixture, "run_operation", {"plan_step_id": proposal_id})
    text = json.dumps(refused.output if refused.ok else refused.error_details)
    assert "is a proposal_id, not a plan step" in text and "without prepare_only" in text


def test_a_value_matching_two_forms_is_told_which_fields_matched_both():
    """Exploratory round 6145eae5: the refusal echoed a truncated copy of changes and never named the forms."""
    registry, _, _ = _registry()
    arguments = _request()
    arguments["changes"] = {**arguments["changes"], "playbook": {"id": "binary_response", "outcome": "y",
                                                                 "predictors": ["x"]}}
    result = _execute(registry, "run_operation", arguments)
    detail = next(item for item in result.error_details if item.get("constraint") == "oneOf")
    assert detail["message"].startswith("changes matches more than one of its forms (forms: steps; playbook)")
    assert "it gives steps, playbook" in detail["message"]

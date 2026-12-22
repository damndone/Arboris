"""Offline regressions for the recorded IV tool failures, using generic bindings."""

from __future__ import annotations

import copy
import json

import pytest

from tests.workflow_fixtures import model_branch, workflow_step
from tests.operation_request_fixtures import call_tool, tool_definition
from workbench.agent.operations import OperationRegistry
from workbench.agent.tools import (
    MAX_VALIDATION_MESSAGE_CHARS,
    ToolRegistry,
    ToolVisibleError,
)
from workbench.contracts.common.errors import OperationValidationError


def _execute(registry, tool_id, arguments, *, call_id="offline"):
    return call_tool(registry, call_id, tool_id, arguments, session_id="offline-session")


def test_long_string_changes_reports_expected_and_actual_types_before_the_excerpt():
    from tests.test_agent_tool_error_help import _workflow_request
    executed = []
    registry = ToolRegistry()
    registry.register(tool_definition("run_operation", "proposal", OperationRegistry().proposal_tool_schema(),
        lambda arguments, context: executed.append(arguments)))
    request = _workflow_request()
    request["changes"]["steps"][0]["spec"]["selected_columns"] = ["column_" + "x" * 1200]
    # Text that does not parse: complete JSON text is decoded with a note instead,
    # and so is text missing only its closing brackets.
    intended = request["changes"]
    request["changes"] = json.dumps(intended)[:-1] + "]}"
    original = copy.deepcopy(request)

    refused = _execute(registry, "run_operation", request)

    assert not refused.ok and refused.error == "invalid_tool_arguments"
    assert not executed and request == original
    detail = next(d for d in refused.error_details if d["path"] == "changes" and d["constraint"] == "type")
    assert detail["expected_type"] == "object"
    assert detail["actual_type"] == "string"
    assert detail["message"].startswith("changes: broken JSON at char ")
    assert detail["text_breaks_at"] is not None
    assert len(detail["message"]) <= MAX_VALIDATION_MESSAGE_CHARS
    assert len(json.dumps(detail)) < 1200
    # Correction keeps the same tool/strict schema.
    request["changes"] = intended
    accepted = _execute(registry, "run_operation", request, call_id="corrected")
    assert accepted.ok and executed == [request]


@pytest.fixture
def context_tools(tmp_path):
    from tests.operation_request_fixtures import write_project_run as _write_project_run
    from workbench.agent.context_tools import NodeOperationContextProvider

    project = tmp_path / "project"
    _write_project_run(project)
    operations = OperationRegistry()
    provider = NodeOperationContextProvider(project)
    registry = ToolRegistry()
    for definition in provider.tool_definitions(
        chain_id="chain-a", session_id="offline-session", operation_registry=operations,
    ):
        registry.register(definition)
    return registry, operations


def _inspect(registry, operation_id="model.rerun", *, steps=None):
    arguments = {
        "owner_run_id": "run-a", "op_node_id": "model:ols_1",
        "active_head_run_id": "run-a", "operation_id": operation_id,
    }
    if steps is not None:
        arguments["step_operation_ids"] = steps
    result = _execute(registry, "inspect_operation_contract", arguments)
    assert result.ok, result.to_payload()
    return result.output["contract"]


def test_rerun_inspection_only_advertises_fields_accepted_by_the_actual_tool(context_tools):
    registry, operations = context_tools
    contract = _inspect(registry)
    proposal = next(branch for branch in operations.proposal_tool_schema()["oneOf"]
                    if branch["properties"]["operation_id"].get("const") == "model.rerun")
    normal_patch = proposal["properties"]["changes"]["oneOf"][0]
    advertised = {control["key"] for control in contract["editable_schema"]}

    assert advertised <= set(normal_patch["properties"])
    assert {"model_type", "model_options"} <= advertised
    assert "x" not in advertised
    # The agent projection must not remove capabilities from the manual node contract.
    from workbench.lineage.op_contract import resolve_operation_contract
    manual = resolve_operation_contract(stage="model", manifest={"model_routing": {
        "requested_model_type": "ols", "effective_model_type": "ols",
    }})
    assert "x" in {control["key"] for control in manual.editable_schema}


def test_switches_use_the_same_rerun_catalog_once(context_tools, monkeypatch):
    from workbench.engine import capabilities
    from workbench.engine.packs import loader
    from workbench.lineage import op_contract

    registry, _ = context_tools
    builds, loads = [], []
    build, bootstrap = capabilities.build_capabilities, loader.bootstrap_builtin_packs

    def snapshot(**kwargs):
        caps = build(**kwargs)
        builds.append(kwargs)
        caps["model_types"] = caps["model_types"][:-1]
        return caps

    def load():
        loads.append(1)
        return bootstrap()

    monkeypatch.setattr(capabilities, "build_capabilities", snapshot)
    monkeypatch.setattr(op_contract, "build_capabilities", snapshot)
    monkeypatch.setattr(loader, "bootstrap_builtin_packs", load)
    contract = _inspect(registry)
    assert builds == [{"for_rerun": True}], "use one Workbench catalog to describe the source and all targets"
    assert len(loads) == 1, "resolve registered option owners without reloading the packs for each model"
    selector = next(c for c in contract["editable_schema"] if c["key"] == "model_type")
    assert list(contract["family_switch_requirements"]) == [item["value"] for item in selector["options"]]


def test_rerun_family_switch_requirements_point_new_bindings_to_the_existing_workflow(context_tools):
    registry, _ = context_tools
    contract = _inspect(registry)
    model_control = next(control for control in contract["editable_schema"] if control["key"] == "model_type")
    assert "iv_2sls" in {option["value"] for option in model_control["options"]}
    requirements = contract["family_switch_requirements"]["iv_2sls"]
    assert {"iv_endog", "iv_instruments"} <= set(requirements["required_fields"])
    assert {"iv_endog", "iv_instruments"} <= set(requirements["not_writable_fields"])
    guidance = contract["family_switch_guidance"]
    assert "retained" in guidance and "model_options" in guidance
    assert "operation.multi_step" in guidance and "model.genesis" in guidance
    assert len(json.dumps(contract)) < 65536

    # Follow the advertised existing route: bindings belong to the genesis spec,
    # not to a newly invented rerun envelope or a top-level genesis operation.
    workflow = _inspect(registry, "operation.multi_step", steps=["model.genesis"])
    genesis = workflow["step_vocabulary"]["step_operations"]["model.genesis"]
    assert {"iv_endog", "iv_instruments"} <= set(genesis["fields"])
    assert "branches" in genesis["required"]


def _model_workflow_steps(model_ref):
    return [
        workflow_step("fit", "model.genesis", {
            "model_family": "iv_2sls", "iv_endog": ["endogenous"],
            "iv_instruments": ["instrument"],
            "branches": [model_branch("main_branch", "outcome", [])],
        }),
        workflow_step("inference", "iv.ar_confidence", {"model_ref": model_ref}),
    ]


def _compile(steps):
    from workbench.agent.workflow import compile_workflow

    return compile_workflow(
        workflow_id="offline-model-binding", target={"run_id": "source", "node_ref": "stage:cleaned",
                                                     "artifact_id": "cleaned_dataset"},
        preconditions={"source_artifact_fingerprint": "source-hash", "context_fingerprint": "offline"},
        steps=steps,
    )


def test_bare_branch_refusal_teaches_the_existing_plan_local_reference_via_the_tool(context_tools):
    registry, _ = context_tools
    executed = []

    def compile_only(arguments, context):
        draft = _compile(arguments["steps"])
        executed.append(draft)
        return {"status": "compiled"}

    registry.register(tool_definition("compile_workflow", "none", {"type": "object"}, compile_only))
    refused = _execute(registry, "compile_workflow", {"steps": _model_workflow_steps("main_branch")})
    assert not refused.ok and not executed
    message = refused.error_details[0]["message"]
    assert len(message) <= MAX_VALIDATION_MESSAGE_CHARS
    assert "step:<producer>:<branch>" in message
    assert "inspect_operation_contract" in message
    assert "operation.multi_step" in message and "iv.ar_confidence" in message
    contract = _inspect(registry, "operation.multi_step", steps=["iv.ar_confidence"])
    assert "step:<producer>:<branch>" in contract["step_vocabulary"]["step_operations"]["iv.ar_confidence"]["fields"]["model_ref"]

    corrected = _execute(registry, "compile_workflow",
                         {"steps": _model_workflow_steps("step:fit:main_branch")}, call_id="corrected")
    assert corrected.ok and len(executed) == 1
    assert "fit" in executed[0].steps[1].depends_on


@pytest.mark.parametrize("reference", ["step:missing:main_branch", "step:fit:missing_branch"])
def test_reference_guidance_does_not_accept_unknown_producers_or_branches(reference):
    with pytest.raises(OperationValidationError):
        _compile(_model_workflow_steps(reference))


def test_branch_instrument_refusal_explains_step_ownership_before_missing_global_fields():
    steps = [workflow_step("fit", "model.genesis", {
        "model_family": "iv_2sls", "iv_endog": ["endogenous"],
        "branches": [
            {"branch_id": "first", "outcome": "outcome", "predictors": ["control"],
             "iv_instruments": ["instrument_a"]},
            {"branch_id": "second", "outcome": "outcome", "predictors": ["control"],
             "iv_instruments": ["instrument_b"]},
        ],
    })]
    original = copy.deepcopy(steps)

    with pytest.raises(OperationValidationError) as refused:
        _compile(steps)

    message = str(refused.value)
    assert "iv_instruments" in message and "whole model.genesis step" in message
    assert "step.spec" in message and "own model.genesis step" in message
    assert steps == original


def test_a_branch_cannot_override_a_global_family_field():
    steps = _model_workflow_steps("step:fit:main_branch")[:1]
    steps[0]["spec"]["branches"][0]["iv_instruments"] = ["other_instrument"]
    original = copy.deepcopy(steps)

    with pytest.raises(OperationValidationError, match="iv_instruments.*whole model.genesis step"):
        _compile(steps)

    assert steps == original


def test_different_instrument_sets_compile_as_independent_model_steps():
    first = _model_workflow_steps("step:fit:main_branch")[0]
    second = copy.deepcopy(first)
    second["step_id"] = "fit_other"
    second["spec"]["iv_instruments"] = ["other_instrument"]
    steps = [first, second]
    original = copy.deepcopy(steps)

    compiled = _compile(steps)

    assert len(compiled.steps) == 2
    assert [step.spec["iv_instruments"] for step in compiled.steps] == [["instrument"], ["other_instrument"]]
    assert steps == original


def test_unknown_pack_field_points_to_its_registered_workflow_contract(context_tools):
    registry, _ = context_tools
    compiled = []

    def compile_only(arguments, context):
        draft = _compile(arguments["steps"])
        compiled.append(draft)
        return {"status": "compiled"}

    registry.register(tool_definition("compile_workflow", "none", {"type": "object"}, compile_only))
    operation_id = "iv.weak_instruments"
    steps = [workflow_step("check", operation_id, {"model_ref": "completed_model"})]
    original = copy.deepcopy(steps)

    refused = _execute(registry, "compile_workflow", {"steps": steps})

    assert not refused.ok and not compiled
    message = refused.error_details[0]["message"]
    assert "unsupported field(s): model_ref" in message
    assert "inspect_operation_contract" in message and "operation.multi_step" in message
    assert f"step_operation_ids={json.dumps([operation_id])}" in message
    assert steps == original

    contract = _inspect(registry, "operation.multi_step", steps=[operation_id])
    published = contract["step_vocabulary"]["step_operations"][operation_id]
    assert "model_ref" not in published["fields"]
    assert {"outcome", "exog", "endog", "instruments"} == set(
        published["field_schemas"]["column_bindings"]["required"])
    steps[0]["spec"] = {
        "input_mode": published["field_enums"]["input_mode"][0],
        "column_bindings": {"outcome": "outcome", "exog": ["control"],
                            "endog": ["endogenous"], "instruments": ["instrument"]},
        "options": {},
    }
    corrected = _execute(registry, "compile_workflow", {"steps": steps}, call_id="explicit-bindings")
    assert corrected.ok and len(compiled) == 1


def test_absent_completion_contract_returns_an_actionable_plan_repair(tmp_path):
    from tests.test_read_only_analysis import _Fixture

    runtime = _Fixture(tmp_path)
    registry = runtime.orchestrator.tool_registry("chain-a")
    result = call_tool(registry, "missing-contract", "inspect_analysis_completion", {},
        session_id="chain-session")
    assert result.ok
    assert result.output["status"] == "partial"
    guidance = result.output["next_step"]
    assert "update_plan" in guidance and "completion" in guidance
    assert "pending" in guidance and "do not repeat it merely to create plan history" in guidance
    assert "genuinely missing analysis" in guidance
    assert "original permissions and approval path" in guidance
    assert runtime.orchestrator.plan_store.current("chain-session") is None


def test_done_without_receipts_can_be_corrected_without_rerunning_an_operation(tmp_path):
    from tests.test_agent_plan_coverage import _runtime, _update

    runtime = _runtime(tmp_path)
    # The claim is not applied; the rest of the update lands, and the note says what to do instead.
    claimed = _update(runtime, status="done")
    assert claimed.ok and claimed.output["saved"] and claimed.output["plan"]["steps"][0]["status"] == "pending"
    assert "not rerun" in str(claimed.output.get("workbench_notes"))
    corrected = _update(runtime)
    assert corrected.ok and corrected.output["saved"]
    assert corrected.output["plan"]["steps"][0]["status"] == "pending"
    assert not corrected.output["plan"]["steps"][0].get("completed_operation_ids")


def test_rerun_contract_says_which_target_families_take_model_options(context_tools):
    # d6895419 round, binary_logit.open.r3: refitting an OLS node as logit, the Agent put covariance at the top
    # of changes, then in model_options; logit declares none, and the contract showed only OLS's vocabulary.
    registry, _ = context_tools
    contract = _inspect(registry)
    requirements = contract["family_switch_requirements"]
    assert requirements["logit"]["takes_model_options"] is False
    assert requirements["probit"]["takes_model_options"] is False
    assert requirements["ols"]["takes_model_options"] is True
    assert contract["option_vocabulary_family"] == contract["op_type"]
    guidance = contract["family_switch_guidance"]
    assert "takes_model_options" in guidance and "omit model_options" in guidance
    assert "never combined with model_type" in contract["analysis_loop_guidance"]


@pytest.mark.parametrize("family", ["logit", "probit"])
@pytest.mark.parametrize("options", [{"covariance": "robust"}, {"predictors": ["income", "age"]}])
def test_unsupported_model_options_feedback_does_not_suggest_another_invalid_patch(tmp_path, family, options):
    from tests.operation_request_fixtures import write_project_run as _write_project_run
    from workbench.agent.context_tools import NodeOperationContextProvider
    from workbench.agent.operation_handlers.proposal_arguments import _precheck_model_options
    project = tmp_path / "project"
    _write_project_run(project)
    provider = NodeOperationContextProvider(project)
    changes = {"model_type": family, "model_options": options}
    original = copy.deepcopy(changes)

    with pytest.raises(ToolVisibleError) as failure:
        _precheck_model_options(owner_run_id="run-a", changes=changes, context_provider=provider)

    message = str(failure.value)
    assert "MODEL_OPTIONS_UNSUPPORTED" in message
    assert "editable_schema" in message  # misplaced common inputs can use their actual declared fields
    assert "top-level fields" not in message
    assert "unsupported settings" in message
    assert "then propose again" not in message
    assert len(message) <= MAX_VALIDATION_MESSAGE_CHARS
    assert changes == original


def test_a_single_column_where_a_column_list_is_declared_is_answered_with_the_list_form():
    """Live NVIDIA check, 2026-12-19: model.iv_2sls got iv_endog "educ", was told only that it is not an array,
    and the Agent stopped at its recovery limit."""
    from workbench.research_orchestration import family_step

    spec = {"outcome": "wage", "iv_endog": "educ", "iv_instruments": ["dist"], "predictors": ["age"]}

    with pytest.raises(OperationValidationError) as refused:
        family_step("model.iv_2sls", spec, "iv_2sls")

    assert '$.iv_endog: write ["educ"]' in str(refused.value)


@pytest.mark.parametrize("value,hinted", [("educ", True), ("", False), (3, False), ({"a": 1}, False)])
def test_tool_arguments_get_the_list_form_only_when_it_would_be_accepted(value, hinted):
    from workbench.agent.tools import validation_details

    schema = {"type": "object", "properties": {"columns": {
        "type": "array", "minItems": 1, "items": {"type": "string", "minLength": 1}}}}

    message = validation_details(schema, {"columns": value})[0]["message"]

    assert ("write " + json.dumps([value]) in message) is hinted

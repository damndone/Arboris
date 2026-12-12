"""Rejected inputs retain their requested operation and expose verifiable repair paths."""
import asyncio

import pytest

from tests.test_agent_context_tools import _write_project_run
from tests.test_agent_tool_contract_recovery import _execute, _registry, _request
from workbench.agent.context_tools import NodeOperationContextProvider
from workbench.agent.tools import ToolRegistry
from workbench.agent.workflow_contracts import WORKFLOW_STEP_SPEC_CONTRACTS


def test_shared_readers_keep_instance_and_scope_boundaries():
    from workbench.agent.context_tools_support.tool_specs import chain_tool_specs, global_tool_specs

    chain = chain_tool_specs(top_level_operation_ids=[])
    chain["inspect_node_context"]["input_schema"]["required"].clear()
    assert chain["inspect_data_schema"]["input_schema"]["required"] == ["run_id", "node_id"]
    for tools, scope, limit in ((chain, ("project", "chain"), 4), (global_tool_specs(), ("project",), 16)):
        tool = tools["inspect_project_model_coefficients"]
        assert tool["scope_requirements"] == scope
        assert tool["input_schema"]["properties"]["terms"]["maxItems"] == limit


@pytest.mark.parametrize("extra", [
    {"at": "average", "model_ref": "logit_1", "variables": ["x"]},
    {"at": "average", "model_ref": "model:logit_1", "model_run_id": "fit", "variables": ["x"]},
])
def test_rerun_with_postestimation_fields_does_not_suggest_a_family_switch(extra):
    registry, _, calls = _registry()
    result = _execute(registry, {**_request(), "operation_id": "model.rerun", "changes": extra})
    assert not result.ok and not calls
    detail = next(d for d in result.error_details if d["path"] == "changes")
    assert set(detail["unexpected_paths"]) == {"arguments.changes." + key for key in extra}
    assert detail.get("did_you_mean", {}).get("model_ref") is None
    assert "inspect_operation_contract" in detail["hint"]
    assert "steps of an earlier operation" not in detail["hint"]


@pytest.mark.parametrize("field", ["source", "expected_artifacts"])
def test_misplaced_workflow_fields_keep_their_specific_repair(field):
    registry, _, calls = _registry()
    request = _request()
    request["changes"][field] = {} if field == "source" else ["model"]
    result = _execute(registry, request)
    assert not result.ok and not calls
    detail = next(d for d in result.error_details if d["path"] == "changes")
    assert detail["unexpected_paths"] == ["arguments.changes." + field]
    assert "changes.steps[i]" in detail["hint"]


def test_registered_margin_step_as_top_level_returns_the_step_contract():
    registry, _, calls = _registry()
    request = {**_request(), "operation_id": "postestimation.margins",
               "preconditions": {"active_head_run_id": "fit"},
               "changes": {"model_ref": "model:logit_1", "model_run_id": "fit", "variables": ["x"]}}
    result = _execute(registry, request)
    assert not result.ok and not calls
    assert result.error_details[0]["retry_hint"] == {
        "tool_id": "inspect_operation_contract",
        "arguments_patch": {"operation_id": "operation.multi_step", "step_operation_ids": ["postestimation.margins"]}}


def test_panel_effect_flag_refusal_identifies_the_path_and_preserves_requested_effect(tmp_path):
    from tests.test_agent_context_tools import _load_provider_type, _make_orchestrator, _write_project_run
    from workbench.agent.tools import ToolVisibleError

    project = tmp_path / "project"
    _write_project_run(project)
    core = _make_orchestrator(tmp_path, context_provider=_load_provider_type()(project))
    with pytest.raises(ToolVisibleError, match="PANEL_MODEL_OPTIONS_UNKNOWN_FIELD") as error:
        core._precheck_model_options(owner_run_id="run-a", changes={"model_type": "panel_ols",
            "model_options": {"covariance": "clustered", "cluster": "firm", "time_effects": True}})
    assert "arguments.changes.model_options.time_effects" in str(error.value)
    assert "inspect_operation_contract" in str(error.value)
    assert "requested effect" in str(error.value)


def test_two_existing_coefficients_need_an_explicit_comparison_target():
    from tests.test_agent_analysis_loop_plan import _source
    from workbench.analysis_loop.preflight import resolve_comparison_target

    source = _source(primary_estimand=None)
    assert len(source.result_ids) == 2
    assert resolve_comparison_target(source, None).code == "COMPARISON_TARGET_REQUIRED"
    for selected in source.result_ids:
        assert resolve_comparison_target(source, selected).result_id == selected


_QR108 = ('{"steps": [{"step_id": "paired_t_test", "operation_id": "test.evidence", "spec": '
          '{"input_mode": "frame", "column_bindings": {"columns": ["dx90_1948", "dx90_2018"]}, '
          '"options": {"paired_columns": [["dx90_1948", "dx90_2018"]]}}]')
_QR368 = ('{"steps": [{"step_id": "did_estimate", "operation_id": "model.genesis", "spec": '
          '{"model_family": "did", "branches": [{"branch_id": "did_main", "outcome": "deposits", '
          '"predictors": [], "model_options": {"did_mode": "two_by_two", "did_treat_col": "poa", '
          '"did_post_col": "jul"}}]}]}')


@pytest.mark.parametrize("text,expected", [
    (_QR108, [(226, "}"), (225, "}")]),
    (_QR108 + "}", [(225, "}")]),
    (_QR368, [(277, "}")]),
    (_QR108.replace('"dx90_1948"', '"' + 'x' * 4096 + '"'), [(8400, "}"), (8399, "}")]),
])
def test_a_workflow_missing_one_closer_is_read_with_it_and_checked_like_any_value(text, expected):
    import json
    from jsonschema import Draft202012Validator

    from workbench.agent.operations import OperationRegistry
    from workbench.agent.toolsets import build_chain_tool_registry

    calls = []
    def handler(args, context):
        calls.append(args)
        return {"received": True}
    registry = build_chain_tool_registry(context_tools=(), proposal_tool_schema=OperationRegistry().proposal_tool_schema,
        update_plan=handler, run_operation=handler, plan_analysis=handler, inspect_analysis_completion=handler)
    schema = next(t["input_schema"] for t in registry.descriptors() if t["tool_id"] == "run_operation")
    args = {**_request(), "changes": text}
    corrected_text = text
    for i, closing in expected:
        corrected_text = corrected_text[:i] + closing + corrected_text[i:]
    corrected = {**args, "changes": json.loads(corrected_text)}
    assert Draft202012Validator(schema).is_valid(corrected)
    result = _execute(registry, args)
    assert result.ok and calls == [corrected] and args["changes"] == text
    assert "its only possible place" in json.dumps(result.output, ensure_ascii=False)
    from workbench.agent.workflow_contracts import OperationValidationError, validate_workflow_steps
    if "did_estimate" in text:
        with pytest.raises(OperationValidationError, match="did requires entity_col and time_col"):
            validate_workflow_steps(corrected["changes"]["steps"])
    else:
        assert validate_workflow_steps(corrected["changes"]["steps"])


@pytest.mark.parametrize("text", [
    _QR108.replace('"input_mode": "frame"', '"input_mode": "frame", "input_mode": "data"'),
    _QR108.replace('"input_mode": "frame"', '"input_mode": NaN'),
    _QR108.replace('"paired_t_test"', 'null'),
    _QR108.replace('"dx90_1948"', '"unterminated', 1),
    '{"steps":[{]}',
    _QR108.replace('}}]', ']'),
])
def test_no_correction_for_ambiguous_or_incomplete_requests(text):
    registry, _, calls = _registry()
    result = _execute(registry, {**_request(), "changes": text})
    assert not result.ok and not calls
    assert all("insert_before_char_in_order" not in d for d in result.error_details)


@pytest.fixture
def lookup(tmp_path):
    _write_project_run(tmp_path)
    provider = NodeOperationContextProvider(tmp_path)
    registry = ToolRegistry()
    for tool in provider.tool_definitions(chain_id="chain-a", session_id="session"):
        registry.register(tool)

    def read(operation_id, requested, head="run-a"):
        return asyncio.run(registry.execute({
            "tool_call_id": "contracts", "tool_id": "inspect_operation_contract",
            "arguments": {"operation_id": operation_id, "operation_version": "v1",
                          "step_operation_ids": requested, "owner_run_id": "run-a",
                          "op_node_id": "model:ols_1", "active_head_run_id": head}
        }, session_id="session"))

    return read


def test_named_child_already_in_full_list_reads_the_same_twelve_contracts(lookup):
    child = "model.joint_f_test"
    others = [step for step in WORKFLOW_STEP_SPEC_CONTRACTS if step != child]
    requested = [*others[:11], child]
    direct = lookup("operation.multi_step", requested)
    assert direct.ok
    aliased = lookup(child, requested)
    assert aliased.ok
    assert aliased.output["contract"] == direct.output["contract"]
    assert list(aliased.output["contract"]["step_vocabulary"]["step_operations"]) == requested
    assert not lookup(child, others[:12]).ok
    assert not lookup(child, [*requested, child]).ok
    assert not lookup(child, requested, head="stale").ok


@pytest.mark.parametrize("invalid", [{"x": 1}, 42])
def test_malformed_step_list_is_rejected_as_for_the_parent(lookup, invalid):
    for operation in ("operation.multi_step", "model.joint_f_test"):
        result = lookup(operation, invalid)
        assert not result.ok and result.error == "invalid_tool_arguments"


def test_single_string_keeps_the_whole_requested_step_name(lookup):
    result = lookup("model.joint_f_test", "model.genesis")
    assert result.ok
    vocabulary = result.output["contract"]["step_vocabulary"]
    assert list(vocabulary["step_operations"]) == ["model.joint_f_test", "model.genesis"]
    assert "unknown_step_operation_ids" not in vocabulary


def test_a_null_step_list_is_read_as_not_given(lookup):
    """Approved 2026-12-10: a null for a field that never takes null is read as not given."""
    for operation in ("operation.multi_step", "model.joint_f_test"):
        assert lookup(operation, None).ok


@pytest.mark.parametrize("tool_id", ["export_dataset", "export_analysis_script"])
def test_export_help_identifies_pending_confirmation(tmp_path, tool_id):
    """The full declaration is what the model reads since bb262be3; the compact projection was removed 2026-12-11."""
    definitions = NodeOperationContextProvider(tmp_path).tool_definitions(chain_id="chain", session_id="session")
    descriptor = next(tool.descriptor() for tool in definitions if tool.tool_id == tool_id)
    description = descriptor["description"]
    for term in ("requires_confirmation", "Ask", "Auto", "after confirmation"):
        assert term in description

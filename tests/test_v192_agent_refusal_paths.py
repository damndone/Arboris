"""Rejected inputs retain their requested operation and expose verifiable repair paths."""
import pytest

from tests.test_agent_tool_contract_recovery import _execute, _registry, _request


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


# Three original QR108 calls share this prefix. The third included the final
# outer brace. QR368's malformed request had the same mismatch inside DID.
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
])
def test_broken_workflow_offers_only_schema_checked_delimiter_positions(text, expected):
    import json
    from jsonschema import Draft202012Validator

    from workbench.agent.operations import OperationRegistry
    from workbench.agent.toolsets import build_chain_tool_registry

    calls = []
    def handler(args, context):
        calls.append(args)
    registry = build_chain_tool_registry(context_tools=(), proposal_tool_schema=OperationRegistry().proposal_tool_schema,
        update_plan=handler, run_operation=handler, plan_analysis=handler, inspect_analysis_completion=handler)
    schema = next(t["input_schema"] for t in registry.descriptors() if t["tool_id"] == "run_operation")
    args = {**_request(), "changes": text}
    refused = _execute(registry, args)
    assert not refused.ok and not calls and args["changes"] == text
    detail = next(d for d in refused.error_details if d["path"] == "changes")
    assert refused.error_details == [detail] and "text_before_break" not in detail
    assert all(value not in json.dumps(refused.error_details) for value in ("dx90_", "deposits", "source-fingerprint"))
    positions = detail["insert_before_char_in_order"]
    assert positions == [{"char": i, "insert": closing} for i, closing in expected]
    for item in positions:
        i = item["char"]
        text = text[:i] + item["insert"] + text[i:]
    corrected = {**args, "changes": json.loads(text)}
    assert Draft202012Validator(schema).is_valid(corrected)
    from workbench.agent.workflow_contracts import OperationValidationError, validate_workflow_steps
    if "did_estimate" in text:
        with pytest.raises(OperationValidationError, match="did requires entity_col and time_col"):
            validate_workflow_steps(corrected["changes"]["steps"])
    else:
        assert validate_workflow_steps(corrected["changes"]["steps"])
        assert _execute(registry, corrected).ok and calls == [corrected]


@pytest.mark.parametrize("text", [
    _QR108.replace('"input_mode": "frame"', '"input_mode": "frame", "input_mode": "data"'),
    _QR108.replace('"input_mode": "frame"', '"input_mode": NaN'),
    _QR108.replace('"paired_t_test"', 'null'),
    _QR108.replace('"dx90_1948"', '"unterminated', 1),
    _QR108.replace('"dx90_1948"', '"' + 'x' * 4096 + '"', 1),
    '{"steps":[{]}',
])
def test_no_positional_correction_for_ambiguous_incomplete_or_oversized_requests(text):
    registry, _, calls = _registry()
    result = _execute(registry, {**_request(), "changes": text})
    assert not result.ok and not calls
    assert all("insert_before_char_in_order" not in d for d in result.error_details)

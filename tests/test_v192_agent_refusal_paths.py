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

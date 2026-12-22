"""Recovery must preserve the caller's method, bindings, approval policy and data scope."""
import asyncio
from copy import deepcopy

import pandas as pd

from tests.test_research_intents import confirm, design_fixture
from workbench.agent.permission_config import MISSING_PERMISSIONS_REVISION, save_project_permission_settings
from workbench.agent.tools import MAX_VALIDATION_DETAIL_CHARS, _json_size


def execute(case, arguments, *, name="run_operation", available=True):
    session, core = case.orchestrator._chain("chain-a")
    scope = ["run_operation", "inspect_operation_contract"] if available else ["run_operation"]
    return asyncio.run(core.tool_runtime.execute({"tool_call_id": "try", "tool_id": name, "arguments": arguments},
                       session_id=session, metadata={"request_tool_names": scope}))


def corrected(arguments, detail):
    copy = deepcopy(arguments)
    for change in detail["example_arguments_patch"]:
        item = copy
        *path, key = change["path"].split("/")[1:]
        for field in path:
            item = item[int(field)] if isinstance(item, list) else item[field]
        item[key] = copy["intent"].pop(change["from"].split("/")[-1]) if change["op"] == "move" else deepcopy(change["value"])
    return copy


def test_capability_in_design_produces_a_bounded_correction_and_rechecks_the_same_inputs(tmp_path, monkeypatch):
    frame = pd.DataFrame({"arm": ["L", "R"], "observed": [6, 12], "sample": [50, 52]})
    case = design_fixture(tmp_path, monkeypatch, frame)
    case.orchestrator.execution_policy = "proposal_only"
    options = {"group_column": "arm", "events_column": "observed", "trials_column": "sample"}
    args = {"source": {"run_id": case.run_id, "node_ref": "stage:source"},
            "intent": {"design": "test.proportions", "column_bindings": {"columns": list(frame)}, "options": options}}
    original = deepcopy(args)
    refusal = execute(case, args)
    assert not refusal.ok and args == original and not case.orchestrator.operation_store.list_records()
    detail = refusal.error_details[0]
    assert detail["path"] == "intent.design", "Explain the capability role instead of an unrelated design branch"
    assert _json_size(detail) < MAX_VALIDATION_DETAIL_CHARS and "observed" not in str(detail)
    amended = corrected(args, detail)
    assert amended == {"source": args["source"], "intent": {"design": "compose", "goals": [
        {"capability": "test.proportions", "bindings": {"columns": list(frame), "options": options}}]}}
    pending = execute(case, amended)
    assert pending.ok and pending.output["requires_confirmation"] and not case.orchestrator.operation_store.list_records()
    assert confirm(case, pending).status == "completed"


def test_repair_never_substitutes_a_method_or_overrides_a_current_denial(tmp_path, monkeypatch):
    case = design_fixture(tmp_path, monkeypatch, pd.DataFrame({"x": range(25), "y": range(25)}))
    source = {"run_id": case.run_id, "node_ref": "stage:source"}
    model = {"design": "model.ols", "outcome": "y", "predictors": ["x"]}
    args = {"source": source, "intent": model}
    resubmit = corrected(args, execute(case, args).error_details[0])
    for variant in (dict(model, design="unknown"), dict(model, extra=4), dict(model, predictors=[],
                    column_bindings={"predictors": ["x"]}), dict(model, design="code.execute")):
        invalid = execute(case, dict(args, intent=variant))
        assert not invalid.ok and "example_arguments_patch" not in str(invalid.error_details)
        assert "treated_group" not in str(invalid.error_details), "Suppress fields from unrelated designs"
    assert "example_arguments_patch" not in str(execute(case, args, available=False).error_details)
    save_project_permission_settings(case.project_root, expected_revision=MISSING_PERMISSIONS_REVISION,
        payload={"deny": [{"class": "high", "operation_id": "model.genesis"}]})
    assert "example_arguments_patch" not in str(execute(case, args).error_details)
    denied = execute(case, resubmit)
    assert not denied.ok and denied.error == "permission_denied"
    case.orchestrator.execution_mode = "auto"
    draft = execute(case, {"question": "Explain this model", "steps": [
        {"step_id": "fit", "title": "Fit", "operation_ids": ["model.genesis"]}]}, name="update_plan")
    assert draft.ok and not draft.output["saved"] and not draft.output.get("requires_confirmation")
    assert draft.output["preflight"]["blockers"][0]["code"] == "PROJECT_OPERATION_DENIED"
    assert not case.orchestrator.operation_store.list_records()


def test_read_permissions_distinguish_review_from_policy_denial(tmp_path, monkeypatch):
    for decision, code in (("ask", "permission_required"), ("deny", "permission_denied")):
        case = design_fixture(tmp_path / decision, monkeypatch, pd.DataFrame({"quantity": [1, 2]}))
        save_project_permission_settings(case.project_root, expected_revision=MISSING_PERMISSIONS_REVISION,
            payload={decision: [{"class": "read", "operation_id": "inspect_operation_contract"}]})
        address = {"run_id": case.run_id, "active_head_run_id": case.run_id, "node_id": "stage:source"}
        refused = execute(case, dict(address, operation_id="operation.multi_step"), name="inspect_operation_contract")
        assert not refused.ok and refused.error == code and not refused.output

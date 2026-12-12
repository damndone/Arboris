"""Explicit assignment columns must agree with the actual synthetic-control fit."""
import pandas as pd
import pytest

from tests.test_p7_frame_preflight import _pack_input, _preflight
from workbench.contracts.common.errors import OperationValidationError
from workbench.research_intents import compile_intent

ROLES = {"design": "synthetic_control", "outcome": "traffic", "unit": "district", "time": "wave",
         "treated_indicator": "eligible", "post_indicator": "in_force"}


def panel():
    return pd.DataFrame([
        {"district": unit, "wave": wave, "traffic": trend * wave + (5 if treated and wave >= 7 else 0),
         "eligible": int(treated), "in_force": wave >= 7}
        for unit, trend, treated in [(92, 4, False), (21, 2, True), (12, 1, False)]
        for wave in (9, 1, 3, 7, 5)])


def test_inspected_design_can_be_bound_and_confirmed_in_one_proposal(tmp_path, monkeypatch):
    import asyncio
    from tests.test_agent_plan_preflight import _execute_tool
    from tests.test_v192_agent_chain_two_period import confirm, design_fixture

    case = design_fixture(tmp_path, monkeypatch, panel())
    session, core = case.orchestrator._chain("chain-a")
    call = {"tool_call_id": "inspect", "tool_id": "inspect_operation_contract", "arguments": {
        "operation_id": "operation.multi_step", "research_capability": ROLES["design"],
        "run_id": case.run_id, "node_id": "stage:source", "active_head_run_id": case.run_id}}
    scope = {"request_tool_names": [call["tool_id"], "run_operation"]}
    lookup = asyncio.run(core.tool_runtime.execute(call, session_id=session, metadata=scope))
    assert lookup.ok, lookup
    intent = dict(lookup.output["intent_template"], **{k: v for k, v in ROLES.items() if k != "design"})
    proposed = _execute_tool(case, "run_operation", {
        "source": lookup.output["inspected_address"]["target"], "intent": intent})
    assert proposed.ok and proposed.output["requires_confirmation"], proposed
    step, = proposed.output["proposal"]["changes"]["steps"]
    assert step["spec"]["options"]["treated_unit"] == "21"
    assert step["spec"]["options"]["post_periods"] == [7, 9]
    done = confirm(case, proposed)
    assert done.status == "completed", done.error


def test_fit_uses_the_bound_unit_and_a_verified_period_partition():
    frame = panel()
    [step], research, columns = compile_intent(ROLES, {}, frame)
    assert research["intent"] == ROLES and set(columns) == set(frame)
    spec = step["spec"]
    options = spec["options"]
    assert str(options["treated_unit"]) == "21" and options["pre_periods"] == [1, 3, 5]
    assert options["post_periods"] == [7, 9]
    args = step["operation_id"], spec["column_bindings"], options
    assert _preflight(frame, *args)["status"] == "passed"
    operation, request = _pack_input(*args)
    result = operation.execute(frame, request)["result"]
    assert result["treated_unit"] == "21"
    assert result["post_treatment"]["gap_mean"] == pytest.approx(5)
    for conflict in ({"treated_unit": "92"}, {"pre_periods": [1, 3], "post_periods": [5, 7, 9]}):
        mismatch = dict(request, options=dict(options, **conflict))
        for check in (operation.preflight_inputs, operation.execute):
            with pytest.raises(ValueError, match="indicator"):
                check(frame, mismatch)


def test_assignment_correction_reports_all_conflicts_and_preserves_an_explicit_window():
    frame = panel()
    [step], _, _ = compile_intent(ROLES, {}, frame)
    spec = step["spec"]
    op, request = _pack_input(step["operation_id"], spec["column_bindings"], spec["options"])
    mismatch = dict(spec["options"], treated_unit="92", pre_periods=[1, 3], post_periods=[5, 7, 9])
    for options in (mismatch, dict(mismatch, post_periods=[5, 7]), dict(mismatch, donor_pool=["12", "21"])):
        with pytest.raises(ValueError) as exc:
            op.preflight_inputs(frame, dict(request, options=options))
        message = str(exc.value)
        assert "treated_unit" in message and "post_periods" in message, "Report every conflicting role in one reply"
        assert "21" not in message and "92" not in message
        assert (("research_capability=" + ROLES["design"]) in message) == (options is mismatch), "Never widen a window or drop donor restrictions"
    op.preflight_inputs(frame, dict(request, options=dict(spec["options"], pre_periods=[3, 5], post_periods=[7])))


@pytest.mark.parametrize("change", [
    {"eligible": lambda df: df.district.ne(12)},
    {"eligible": lambda df: df.district.eq(21) & df.in_force},
    {"in_force": lambda df: df.wave.eq(3)},
    {"in_force": lambda df: df.wave.eq(9) & df.district.eq(92)},
    {"in_force": 2},
    {"in_force": None},
])
def test_never_guess_assignment_or_start_from_inconsistent_flags(change):
    with pytest.raises(OperationValidationError, match="indicator"):
        compile_intent(ROLES, {}, panel().assign(**change))

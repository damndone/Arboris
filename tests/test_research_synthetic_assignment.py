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

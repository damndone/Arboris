"""A treated unit is a value of the unit column, so it is a string or a number, as the column holds it."""
import pytest

from workbench.agent.workflow_contracts import validate_workflow_steps
from workbench.contracts.common.errors import OperationValidationError


def _step(treated_unit):
    return [{"step_id": "synth", "operation_id": "synthetic_control.fit",
             "spec": {"input_mode": "typed", "column_bindings": {"outcomes": ["sales"]},
                      "options": {"unit_column": "state", "time_column": "year", "treated_unit": treated_unit,
                                  "pre_periods": [1, 2, 3], "post_periods": [4, 5]}}}]


@pytest.mark.parametrize("treated_unit", [3, 3.0, "3", "California"])
def test_a_unit_value_written_as_the_column_holds_it_is_accepted(treated_unit):
    """Replay of 22ee4cf2 (qrdata 374): treated_unit 3 for a numeric state column was refused as not a string."""
    validate_workflow_steps(_step(treated_unit), available_columns=["state", "year", "sales"])


@pytest.mark.parametrize("treated_unit", [True, "", {"id": 3}, [3]])
def test_anything_that_is_not_one_unit_value_is_still_refused(treated_unit):
    with pytest.raises(OperationValidationError, match="treated_unit"):
        validate_workflow_steps(_step(treated_unit), available_columns=["state", "year", "sales"])


def test_the_adapter_reads_a_numeric_unit_as_its_label():
    import pandas as pd

    from workbench.agent.p7_pack_adapters.synthetic_power import _wide_from_long

    frame = pd.DataFrame({"state": [1, 1, 3, 3], "year": [1, 2, 1, 2], "sales": [1.0, 2.0, 3.0, 4.0]})
    _, labels, options = _wide_from_long(frame, ["sales"], {"unit_column": "state", "time_column": "year",
                                                             "treated_unit": 3})
    assert labels == ["1", "3"] and options["treated_unit"] == "3" and options["donor_pool"] == ["1"]

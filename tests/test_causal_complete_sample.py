"""The same complete sample must qualify in a research proposal and in the estimator."""
import numpy as np
import pandas as pd
import pytest

from workbench.contracts.common.errors import OperationValidationError
from workbench.research_intents import compile_intent
from workbench.statistical_test_causal_direction import causal_directions
from workbench.statistical_test_values import StatisticalTestContractError


def _preflight(frame, columns, options):
    bindings = {"columns": columns, "options": options}
    task = {"capability": "test.causal_direction", "bindings": bindings}
    return compile_intent({"design": "compose", "goals": [task]}, {}, frame)


@pytest.mark.parametrize("reason,change", [
    ("40 complete rows.*binary.*dose", {"dose": [0., 1.] * 20 + [2.]}),
    ("39 complete rows.*constant.*dose", {"dose": [0.] * 39 + [1., 2.],
                                           "yield_kg": list(range(39)) + [np.nan, np.nan]}),
    ("non-finite.*dose", {"dose": [np.inf] + list(range(40))}),
    ("41 complete rows.*binary.*dose", {"dose": [2**55, 2**55 + 1, 2**55 + 8] * 13 + [2**55] * 2,
                                         "yield_kg": list(range(41))}),
    ("finite correlation.*dose.*yield_kg", {"dose": np.arange(41.) * 1e200}),
    ("at least 30 rows.*29 remain", {"yield_kg": [np.nan] * 12 + list(range(29))}),
    ("exact linear function", {"yield_kg": [-2 * i + 5 for i in range(40)] + [np.nan]}),
])
def test_check_analysis_rows_before_approving_or_fitting(change, reason):
    frame = pd.DataFrame({"dose": np.arange(41.), "yield_kg": [*np.arange(40.) ** 2, np.nan]}).assign(**change)
    columns = list(frame)
    with pytest.raises(OperationValidationError, match=reason):
        _preflight(frame, columns, {})
    with pytest.raises(StatisticalTestContractError, match=reason):
        causal_directions(frame, columns, {})


def test_graph_controls_are_checked_even_when_only_one_pair_is_reported():
    frame = pd.DataFrame({"intake": np.arange(41.), "hours": [*np.arange(40.) ** 2, np.nan],
                          "region": [1., 2.] * 20 + [3.]})
    with pytest.raises(OperationValidationError, match="binary.*region"):
        _preflight(frame, list(frame), {"focus": ["intake", "hours"]})


def test_valid_missing_rows_preserve_fixed_seed_results_and_ignore_unbound_columns():
    draws = np.random.default_rng(74).uniform(size=(81, 2))
    frame = pd.DataFrame(draws, columns=["hours", "intake"]).assign(unused=np.nan)
    frame.loc[3, "hours"] = np.nan
    columns = ["intake", "hours"]
    options = {"seed": 19, "bootstrap_replications": 50}
    _, preview, _ = _preflight(frame, columns, options)
    assert preview["input_checks"][0]["code"] == "OWNER_CHECK_PASSED"
    actual, = causal_directions(frame, columns, options)
    expected, = causal_directions(frame.dropna(subset=columns), columns, options)
    assert actual == dict(expected, nobs=80, rows_dropped_missing=1)

"""Common adoption must preserve the supplied group-by-period exposure."""
import numpy as np
import pandas as pd
import pytest

from workbench.contracts.common.errors import OperationValidationError
from workbench.engine.did_spec import DIDSpecError, normalize_did_input
from workbench.research_intents import compile_intent


SPEC = dict(mode="two_by_two", entity="site", time="wave", y="visits", treat="arm", post="after")
BINDINGS = dict(did_mode=SPEC["mode"], entity_col=SPEC["entity"], time_col=SPEC["time"],
                did_treat_col=SPEC["treat"], did_post_col=SPEC["post"], outcome=SPEC["y"], predictors=[])
INTENT = {"design": "compose", "goals": [{"capability": "model.did", "bindings": BINDINGS}]}


def _panel():
    return pd.DataFrame({"site": [3, 3, 1, 1, 2, 2], "wave": [8, 4] * 3,
                         "arm": [1, 1, 1, 1, 0, 0], "after": [1, 0] * 3, "visits": range(6)})


@pytest.mark.parametrize("change,reason", [
    ({"after": [1, 0, 0, 0, 1, 0]}, "DID_INCONSISTENT_POST.*after.*input row 3"),
    ({"after": [0, 1] * 3}, "DID_INCONSISTENT_POST.*after"),
    ({"arm": [0, 1, 1, 1, 0, 0]}, "DID_INCONSISTENT_GROUP.*arm.*input row 1"),
    ({"arm": [1, 1, 1, 2, 0, 0]}, "DID_INVALID_INDICATOR.*arm"),
    ({"after": [1, 0, 1, np.nan, 1, 0]}, "DID_INVALID_INDICATOR.*after"),
    ({"arm": ["no", "no", "1", "1", "0", "0"]}, "DID_INVALID_INDICATOR.*arm"),
    ({"wave": [8, 4, 8, 4, 8, np.nan]}, "DID_INVALID_PANEL.*wave"),
    ({"site": [3, 3, 1, 1, np.nan, 2]}, "DID_INVALID_PANEL.*site"),
    ({"after": 1}, "DID_NO_PRE_PERIOD"),
    ({"after": 0}, "DID_NO_POST_PERIOD"),
    ({"arm": 1}, "DID_NO_COMPARISON_GROUP"),
])
def test_refuse_inconsistent_adoption_at_proposal_and_normalization(change, reason):
    frame = _panel().assign(**change)
    with pytest.raises(OperationValidationError, match=reason):
        compile_intent(INTENT, {}, frame)
    with pytest.raises(DIDSpecError, match=reason):
        normalize_did_input(frame, **SPEC)


def test_name_the_conflicting_rows_without_echoing_a_private_group_key():
    frame = _panel().assign(site=pd.Categorical(["north", "north", "private", "private", "south", "south"]),
                            arm=[1, 1, 0, 1, 0, 0])
    with pytest.raises(OperationValidationError, match="input row 3") as caught:
        compile_intent(INTENT, {}, frame)
    assert "private" not in str(caught.value)


@pytest.mark.parametrize("dtype", ["boolean", "string", "Int64"])
def test_preserve_unsorted_unbalanced_common_adoption_and_input(dtype):
    frame = pd.concat([_panel(), _panel().iloc[[1, 5]].assign(wave=6)], ignore_index=True)
    frame = frame.astype({"arm": dtype, "after": dtype})
    original = frame.copy()
    _, preview, _ = compile_intent(INTENT, {}, frame)
    assert preview["input_checks"][0]["code"] == "OWNER_CHECK_PASSED"
    normalized = normalize_did_input(frame, **SPEC)
    pd.testing.assert_frame_equal(frame, original)
    np.testing.assert_array_equal(normalized.frame["_did_D"], frame.arm.astype(int) * frame.after.astype(int))
    assert normalized.summary["n_never_treated"] == 1
    assert not normalized.summary["staggered"]

import json

import numpy as np
import pandas as pd
import pytest

from workbench.data_v2 import bitmaps
from workbench.statistical_test_proportions import check_groups, two_proportions
from workbench.statistical_test_values import StatisticalTestContractError


def test_proportion_counts_use_complete_numeric_cells_and_preserve_event_and_group_order(monkeypatch):
    if bitmaps.library() is None:
        pytest.skip("optional native/data_core build absent")
    frame = pd.DataFrame({"arm": [-0., 0., 1., np.nan, 1., 1., 0., 1.],
                          "event": [0., 1., 1., 2., 0., 1., 1., np.nan]})

    def run(options):
        check_groups(frame, options)
        return json.dumps(two_proportions(frame, options))

    for extra in ({}, {"event_value": 0, "group_order": [1., -0.]}):
        options = {"group_column": "arm", "outcome_column": "event", **extra}
        with monkeypatch.context() as fast:
            fast.setattr(pd.DataFrame, "dropna", lambda *_a, **_k: pytest.fail("use complete cell counts"))
            actual = run(options)
        with monkeypatch.context() as reference:
            reference.setattr(bitmaps, "library", lambda: None)
            assert actual == run(options)
        assert json.loads(actual)["rows_dropped_missing"] == 2


def test_proportions_preserve_event_refusals_and_text_signed_zero_matching():
    frame = pd.DataFrame({"arm": [1, 1, 2, 2], "y": [-0., 0., 1., 1.]})
    options = {"group_column": "arm", "outcome_column": "y"}
    result = two_proportions(frame, {**options, "event_value": "-0.0"})
    assert result["effect"]["counts"]["1"]["events"] == 1
    with pytest.raises(StatisticalTestContractError, match="must be binary"):
        check_groups(frame, {**options, "event_value": 2})
    frame["y"] = [2., 2., 3., 3.]
    with pytest.raises(StatisticalTestContractError, match="set event_value"):
        check_groups(frame, options)

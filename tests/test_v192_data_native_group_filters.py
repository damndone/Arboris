import numpy as np
import pandas as pd
import pytest

from workbench import statistical_exploration_compute as compute
from workbench.statistical_exploration import ExplorationSpec, FilterSpec


@pytest.mark.parametrize("requested", [None, [4, 2, 4, 55, 3]])
def test_grouped_rows_share_base_selection_and_keep_group_order_and_filters(monkeypatch, requested):
    frame = pd.DataFrame({"g": np.arange(50) % 12, "keep": np.arange(50) % 2, "x": np.arange(50)},
                         index=[3, 5] * 25)
    selected = FilterSpec("keep", "eq", 1)
    options = {"group_by": "g"}
    if requested is not None:
        options["group_values"] = requested
    spec = ExplorationSpec(operation="summarize", selected_columns=("x",), filters=(selected,), options=options)
    calls = []
    original = compute.numeric_membership

    def observe(series, *args, **kwargs):
        calls.append(series.name)
        return original(series, *args, **kwargs)

    monkeypatch.setattr(compute, "numeric_membership", observe)
    result = compute.execute_exploration(frame, spec)
    assert calls.count("keep") == 1
    assert result["filtered_row_count"] == 25
    labels = list(range(12)) if requested is None else requested
    assert [group["value"] for group in result["groups"]] == labels
    for group in result["groups"]:
        value = group["value"]
        expected = frame.loc[(frame.g == value) & (frame.keep == 1), "x"]
        assert group["filtered_row_count"] == len(expected)
        assert group["variables"]["x"]["mean"] == (expected.mean() if len(expected) else None)
        filters = [selected.to_dict()]
        if requested is not None:
            filters.append(FilterSpec("g", "eq", value).to_dict())
        assert group["filters"] == filters

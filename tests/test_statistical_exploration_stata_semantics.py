from __future__ import annotations

import pandas as pd
import pytest

from workbench.statistical_exploration import (
    ExplorationSpec,
    FilterSpec,
    StatisticalExplorationValidationError,
    execute_exploration,
)


def test_detail_uses_the_stata_summarize_detail_percentile_definition() -> None:
    frame = pd.DataFrame({"value": [1, 2, 3, 4]})

    result = execute_exploration(
        frame,
        ExplorationSpec(operation="summarize_detail", selected_columns=("value",)),
    )

    detail = result["variables"]["value"]
    assert detail["quantile_method"] == "stata_summarize_detail_v1"
    assert detail["percentiles"]["p25"] == pytest.approx(1.5)
    assert detail["percentiles"]["p75"] == pytest.approx(3.5)


def test_boolean_filters_require_typed_boolean_values() -> None:
    frame = pd.DataFrame({"flag": pd.Series([True, False, True], dtype="boolean")})

    with pytest.raises(StatisticalExplorationValidationError, match="boolean"):
        execute_exploration(
            frame,
            ExplorationSpec(
                operation="summarize",
                selected_columns=("flag",),
                filters=(FilterSpec(column="flag", operator="eq", value="true"),),
            ),
        )


def test_detail_filters_each_original_column_once(monkeypatch) -> None:
    frame = pd.DataFrame({"value": pd.Series([None, 5, 7, 9], dtype="Int64")})
    original_dropna = pd.Series.dropna
    filtered = []

    def track_dropna(series, *args, **kwargs):
        if series.name == "value" and series.dtype == frame["value"].dtype and len(series) == len(frame):
            filtered.append(series.name)
        return original_dropna(series, *args, **kwargs)

    monkeypatch.setattr(pd.Series, "dropna", track_dropna)
    result = execute_exploration(frame, ExplorationSpec(operation="summarize_detail", selected_columns=("value",)))
    assert result["variables"]["value"]["mean"] == 7
    assert filtered == ["value"]


def test_empty_filters_reuse_the_source_frame() -> None:
    from workbench.statistical_exploration_compute import _apply_filters

    frame = pd.DataFrame({"value": [5, 7, 9]}, index=pd.Index([4, 1, 4], name="row"))
    assert _apply_filters(frame, ()) is frame
    selection = _apply_filters(frame, (FilterSpec(column="value", operator="gte", value=7),))
    pd.testing.assert_frame_equal(selection, frame.iloc[1:])

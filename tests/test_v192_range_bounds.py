"""A range filter compares its bounds in the type of the column, and refuses a range that column cannot order."""

from __future__ import annotations

import datetime as dt

import pandas as pd
import pytest

from workbench.data_operations import DataColumnCastValidationError
from workbench.data_operations.transforms import _execute_subset
from workbench.statistical_exploration_compute import _filter_mask
from workbench.statistical_exploration_spec import FilterSpec, StatisticalExplorationValidationError

WRITTEN = ["2026-01-09", "2026-01-10", None, "2026-02-01"]
DAYS = pd.Series(pd.to_datetime(WRITTEN))
SIZES = pd.Series(pd.Categorical(["small", "middle", None, "large"], ["small", "middle", "large"], ordered=True))
EXPLORED = {"ge": "gte", "le": "lte", "gt": "gt", "lt": "lt", "between": "between"}


def _transformed(series: pd.Series, operator: str, value) -> list[int]:
    frame = pd.DataFrame({"v": series, "row": range(len(series))})
    return _execute_subset(frame, {"filters": [{"column": "v", "op": operator, "value": value}]})["row"].tolist()


def _explored(series: pd.Series, operator: str, value) -> list[int]:
    spec = FilterSpec(column="v", operator=EXPLORED[operator], value=value)
    return [int(row) for row in _filter_mask(series.to_frame("v"), (spec,)).to_numpy().nonzero()[0]]


REFUSED = (DataColumnCastValidationError, StatisticalExplorationValidationError)
both = pytest.mark.parametrize("select", [_transformed, _explored])


@both
@pytest.mark.parametrize("days", [DAYS, DAYS.dt.tz_localize("Asia/Shanghai"), DAYS.dt.to_period("D")],
                         ids=["plain", "zoned", "period"])
def test_a_date_range_reads_unpadded_dates(select, days) -> None:
    assert select(days, "between", ["2026-1-9", "2026-1-10"]) == [0, 1]
    assert select(days, "between", ["2026-1-10", "2026-01-10"]) == [1]
    with pytest.raises(REFUSED, match="lower bound must not exceed upper bound"):
        select(days, "between", ["2026-1-10", "2026-1-9"])


@both
def test_a_zoned_range_reads_bounds_with_and_without_an_offset(select) -> None:
    zoned = DAYS.dt.tz_localize("Asia/Shanghai")
    assert select(zoned, "between", ["2026-1-9", "2026-01-10T00:00:00+08:00"]) == [0, 1]


@both
def test_every_date_range_matches_the_dates_themselves(select) -> None:
    dates = [dt.date(2026, month, day) for month in (1, 9, 10, 12) for day in (1, 9, 10, 28)]
    column = pd.Series(pd.to_datetime(dates))
    styles = (lambda d: d.isoformat(), lambda d: f"{d.year}-{d.month}-{d.day}")
    for low in dates[::3]:
        for high in dates[1::3]:
            for style in styles:
                bounds = [style(low), style(high)]
                if low > high:
                    with pytest.raises(REFUSED, match="lower bound"):
                        select(column, "between", bounds)
                else:
                    assert select(column, "between", bounds) == [i for i, d in enumerate(dates) if low <= d <= high]


@both
def test_a_duration_range_orders_by_length(select) -> None:
    waits = pd.Series(pd.to_timedelta(["2 days", "9 days", None, "11 days"]))
    assert select(waits, "between", ["2 days", "10 days"]) == [0, 1]


@both
def test_an_ordered_category_range_follows_the_declared_order(select) -> None:
    assert select(SIZES, "between", ["small", "middle"]) == [0, 1]
    assert select(SIZES, "ge", "middle") == [1, 3]
    with pytest.raises(REFUSED, match="lower bound"):
        select(SIZES, "between", ["large", "small"])
    with pytest.raises(REFUSED, match="is not a category"):
        select(SIZES, "between", ["small", "huge"])
    with pytest.raises(REFUSED, match="have no order"):
        select(SIZES.cat.as_unordered(), "between", ["small", "large"])


@both
@pytest.mark.parametrize("series, bounds", [
    (DAYS, ["", "2026-02-01"]), (DAYS, ["2026-01-09", None]), (pd.Series([1.0, 2.0]), [float("nan"), 2]),
])
def test_an_empty_bound_is_refused(select, series, bounds) -> None:
    with pytest.raises(REFUSED, match="a bound is empty"):
        select(series, "between", bounds)


@both
@pytest.mark.parametrize("operator, bound", [("gt", None), ("le", float("nan"))])
def test_an_empty_single_bound_is_refused(select, operator, bound) -> None:
    with pytest.raises(REFUSED, match="a bound is empty"):
        select(pd.Series([1.0, 2.0]), operator, bound)


@both
@pytest.mark.parametrize("written, operator, bound", [
    (["9", "10", "11"], "gt", "5"), (["-5", "-7"], "lt", "-6"), (["1/2/2026", "1/10/2026"], "ge", "1/3/2026"),
    (["01/02/2026", "02/01/2025"], "ge", "01/15/2026"), (["2026-01-09", "2026-01-10"], "gt", "2026-1-9"),
    (["9.5", "10.25"], "between", ["9.0", "11.0"]),
])
def test_a_range_over_numbers_or_dates_written_as_text_is_refused_when_text_order_differs(select, written, operator, bound) -> None:
    with pytest.raises(REFUSED, match="(?i)convert the column first"):
        select(pd.Series(written), operator, bound)


@both
def test_a_bound_written_unlike_the_column_is_told_how_to_write_it(select) -> None:
    with pytest.raises(REFUSED, match="text such as 2026-01-09, so write the bound the same way"):
        select(pd.Series(WRITTEN), "between", ["2026-1-9", "2026-1-12"])


@both
@pytest.mark.parametrize("written, operator, bound, kept", [
    (WRITTEN, "between", ["2026-01-10", "2026-12-31"], [1, 3]), (WRITTEN, "ge", "2026-02", [3]),
    (["2026-01-09 08:00", "2026-01-10 09:30"], "ge", "2026-01-10", [1]), (["007", "012", "120"], "le", "012", [0, 1]),
    (["09:30", "14:05"], "gt", "12:00", [1]), (["ann", "bob", "eve"], "between", ["b", "d"], [1]),
])
def test_text_that_sorts_as_it_reads_is_still_compared(select, written, operator, bound, kept) -> None:
    assert select(pd.Series(written), operator, bound) == kept

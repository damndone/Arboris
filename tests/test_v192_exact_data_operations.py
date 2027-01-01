"""Data operations return exact values or refuse. Each expected value comes from Python integers or the dates themselves."""

from __future__ import annotations

import itertools

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from workbench.api import app
from workbench.data_operations import DataColumnCastValidationError, _recode_into_new_column, read_typed, write_frame_artifact
from workbench.data_operations.common import exact_integer_total
from workbench.data_operations.transforms import _execute_aggregate, _execute_lag, _execute_subset
from workbench.orchestrator import run_workflow
from workbench.projects import create_project

INTEGERS = ("int8", "int16", "int32", "int64", "uint8", "uint16", "uint32", "uint64",
            "Int8", "Int16", "Int32", "Int64", "UInt8", "UInt16", "UInt32", "UInt64")
MOMENTS = pd.to_datetime(["2026-01-01", "2026-01-02", "2026-02-10", None, "2026-01-02"])
TIMES = {
    "plain": pd.Series(MOMENTS),
    "zoned": pd.Series(MOMENTS).dt.tz_localize("Asia/Shanghai"),
    "period": pd.Series(MOMENTS).dt.to_period("D"),
    "category": pd.Series(MOMENTS).astype("category"),
}


def _limits(dtype: str):
    kind = pd.api.types.pandas_dtype(dtype)
    return np.iinfo(getattr(kind, "numpy_dtype", kind))


def _pick(series: pd.Series, operator: str, value) -> list[int]:
    frame = pd.DataFrame({"when": series, "row": range(len(series))})
    return _execute_subset(frame, {"filters": [{"column": "when", "op": operator, "value": value}]})["row"].tolist()


def _lagged(series: pd.Series, difference: int, lag: int = 1) -> pd.Series:
    return _execute_lag(pd.DataFrame({"v": series}), {"columns": ["v"], "lags": [lag], "difference": difference})[f"v_lag{lag}"]


def _summed(frame: pd.DataFrame) -> pd.DataFrame:
    return _execute_aggregate(frame, {"group_by": ["g"], "aggregations": [{"column": "v", "func": "sum", "output": "s"}]})


@pytest.mark.parametrize("kind", TIMES)
def test_a_date_list_selects_and_excludes_the_dates_it_names(kind) -> None:
    dates = TIMES[kind]
    assert _pick(dates, "in", ["2026-01-02"]) == _pick(dates, "eq", "2026-01-02") == [1, 4]
    assert _pick(dates, "not_in", ["2026-01-02"]) == _pick(dates, "ne", "2026-01-02") == [0, 2]
    assert _pick(dates, "in", ["2026-01-01", "2026-02-10"]) == [0, 2]
    assert _pick(dates, "not_in", ["2026-01-01", "2026-02-10"]) == [1, 4]
    with pytest.raises(DataColumnCastValidationError, match="has no value '2026-03-01'"):
        _pick(dates, "in", ["2026-01-02", "2026-03-01"])


def test_a_duration_list_selects_the_durations_it_names() -> None:
    lengths = pd.Series(pd.to_timedelta([1, 2, None], unit="D"))
    assert _pick(lengths, "in", ["1 days"]) == [0]
    assert _pick(lengths, "not_in", ["1 days"]) == [1]


@pytest.mark.parametrize("series, values", [
    (pd.Series(["a", "b", None, "a"]), ["a"]), (pd.Series(["a", "b", None, "a"], dtype="category"), ["a", "b"]),
    (pd.Series([1, 2, None, 1], dtype="Int64"), [1]), (pd.Series([True, False, None, True], dtype="boolean"), [True]),
    (pd.Series([0.1, 2.0, None, 0.1], dtype="float32"), [0.1]), (pd.Series([1, 2, 3, 1], dtype="uint8"), [1, 3]),
    (pd.Series(["a", 1, None, "a"], dtype=object), ["a", 1]),
])
def test_a_list_filter_is_the_union_of_its_single_value_filters(series, values) -> None:
    chosen = sorted(set().union(*(_pick(series, "eq", value) for value in values)))
    assert _pick(series, "in", values) == chosen
    assert _pick(series, "not_in", values) == [row for row in range(len(series)) if series.notna()[row] and row not in chosen]


@pytest.mark.parametrize("dtype", INTEGERS)
def test_integer_differences_equal_python_integers_or_are_refused(dtype) -> None:
    limits = _limits(dtype)
    pool = [int(limits.min), int(limits.min) + 1, 0, 3, 5, int(limits.max) - 1, int(limits.max)]
    refused = 0
    for before, after in itertools.product(pool, repeat=2):
        series = pd.Series([before, after, after], dtype=dtype)
        expected = after - before
        if -(2**63) <= expected < 2**63:
            assert int(_lagged(series, 1).iloc[2]) == expected
        else:
            refused += 1
            with pytest.raises(DataColumnCastValidationError, match=r"difference of v is beyond the 64-bit integer range in 1 row"):
                _lagged(series, 1)
    assert (refused > 0) == (limits.bits == 64)


def test_a_difference_that_fits_keeps_its_type_and_values() -> None:
    for dtype in INTEGERS:
        series = pd.Series([1, 3, 7, 12], dtype=dtype)
        pd.testing.assert_series_equal(_lagged(series, 1), series.diff(1).shift(1).rename("v_lag1"))
        pd.testing.assert_series_equal(_lagged(series, 9), series.diff(9).shift(1).rename("v_lag1"))
        assert len(_lagged(series.iloc[:0], 1)) == 0
    decimals = pd.Series([0.1, None, 0.7, 1.9])
    pd.testing.assert_series_equal(_lagged(decimals, 2), decimals.diff(2).shift(1).rename("v_lag1"))
    gaps = pd.Series([5, None, 3, 9, 2], dtype="UInt64", index=[9, 7, 5, 3, 1])
    assert _lagged(gaps, 2).tolist()[3:] == [-2, pd.NA] and str(_lagged(gaps, 2).dtype) == "Int64"
    assert _lagged(gaps, 2).index.tolist() == [9, 7, 5, 3, 1]


def test_a_lag_never_rounds_a_large_integer() -> None:
    for dtype in ("int64", "uint64", "Int64", "UInt64"):
        assert _lagged(pd.Series([2**53 + 1, 2, 3], dtype=dtype), 0).tolist()[1:] == [2**53 + 1, 2]
    assert _lagged(pd.Series([2**64 - 1, 2, 3], dtype="uint64"), 0).tolist()[1:] == [2**64 - 1, 2]
    assert _lagged(pd.Series([1, 2, 3]), 0).dtype == "float64"


@pytest.mark.parametrize("dtype", ["bool", "boolean"])
def test_true_and_false_have_no_difference(dtype) -> None:
    with pytest.raises(DataColumnCastValidationError, match="column v holds true and false.*Recode it to numbers first"):
        _lagged(pd.Series([True, False, True], dtype=dtype), 1)


@pytest.mark.parametrize("dtype", INTEGERS)
def test_a_grouped_sum_equals_python_integers_or_is_refused(dtype) -> None:
    limits = _limits(dtype)
    wide = np.iinfo("int64" if limits.min else "uint64")
    for values in itertools.product([int(limits.min), 0, 1, int(limits.max) // 2, int(limits.max)], repeat=3):
        frame = pd.DataFrame({"g": ["b", "a", "b", "b"], "v": pd.Series([values[0], 7, *values[1:]], dtype=dtype)})
        if wide.min <= sum(values) <= wide.max:
            assert _summed(frame)["s"].tolist() == [sum(values), 7]
        else:
            with pytest.raises(DataColumnCastValidationError, match=r"sum of v is beyond the 64-bit integer range in 1 group\(s\)"):
                _summed(frame)


def test_large_sums_that_fit_and_missing_groups_are_kept() -> None:
    frame = pd.DataFrame({"g": [None, "a", None, "a"], "v": pd.array([2**62, None, 2**62 - 1, None], dtype="Int64")})
    assert _summed(frame)["s"].tolist() == [2**63 - 1, 0]
    assert _summed(frame.assign(v=pd.array([None] * 4, dtype="Int64")))["s"].tolist() == [0, 0]
    cancelling = pd.DataFrame({"g": ["a"] * 4, "v": [2**62, 2**62, -(2**62), 5]})
    assert _summed(cancelling)["s"].tolist() == [2**62 + 5]


@pytest.mark.parametrize("values, dtype", [([2**63 - 1] * 9, "int64"), ([-(2**63)] * 5 + [3], "int64"), ([2**64 - 1] * 7, "UInt64"),
                                           ([-1, None, 5], "Int8"), ([], "int64"), ([None], "Int64")])
def test_the_total_of_an_integer_column_is_exact(values, dtype) -> None:
    assert exact_integer_total(pd.Series(values, dtype=dtype)) == sum(value for value in values if value is not None)


def _recoded(values, rules, **options) -> pd.Series:
    frame = pd.DataFrame({"code": pd.Series(values, **options)})
    return _recode_into_new_column(frame, {"column": "code", "output": "n", "rules": rules})["n"]


def test_a_recode_keeps_codes_as_text() -> None:
    copy = {"from": "else", "to": "copy"}
    for options in ({}, {"dtype": "category"}, {"dtype": object}):
        assert _recoded(["007", "12", "x"], [{"from": "x", "to": 9}, copy], **options).tolist() == ["007", "12", "9"]
    assert _recoded(["1234567890123456789", "x"], [{"from": "x", "to": None}, copy]).iloc[0] == "1234567890123456789"
    assert _recoded([1, 2], [{"from": 1, "to": "001"}, {"from": 2, "to": "002"}]).tolist() == ["001", "002"]


def test_a_recode_still_turns_plain_numbers_into_a_numeric_column() -> None:
    cleaned = _recoded(["1", "0.5", "x", "-3"], [{"from": "x", "to": None}, {"from": "else", "to": "copy"}])
    assert cleaned.dtype == "float64" and cleaned.dropna().tolist() == [1.0, 0.5, -3.0]
    assert _recoded(["a", "b"], [{"from": "a", "to": "1"}, {"from": "b", "to": "0"}]).tolist() == [1, 0]
    mixed = _recoded(["a", "2"], [{"from": "a", "to": 1}, {"from": "else", "to": "copy"}])
    assert mixed.dtype == "int64" and mixed.tolist() == [1, 2]


def test_a_saved_table_returns_the_integers_and_text_it_holds(tmp_path) -> None:
    frame = pd.DataFrame({
        "signed": pd.array([None, 2**53 + 1, -(2**63)], dtype="Int64"),
        "unsigned": pd.array([None, 2**64 - 1, 5], dtype="UInt64"),
        "small": pd.array([None, 7, -7], dtype="Int8"),
        "code": pd.array(["007", None, "7"], dtype="string"),
        "when": pd.to_datetime(["2026-01-01", None, "2026-01-02"]),
    })
    path = tmp_path / "data.csv"
    write_frame_artifact(path, frame, "csv")
    pd.testing.assert_frame_equal(read_typed(path, ".csv", {name: str(kind) for name, kind in frame.dtypes.items()}), frame)


def test_exact_results_survive_two_operations_through_the_api(tmp_path) -> None:
    rng = np.random.default_rng(5)
    count = 60
    frame = pd.DataFrame({"y": rng.normal(size=count), "x": rng.normal(size=count), "site": [f"{i % 9:03d}" for i in range(count)],
                          "ticket": [2**53 + 1 + 2 * i for i in range(count)],
                          "day": pd.date_range("2026-01-01", periods=count).strftime("%Y-%m-%d")})
    source = tmp_path / "d.csv"
    frame.to_csv(source, index=False)
    project = create_project(tmp_path, "p")
    run = run_workflow(project.root, [source], mode="auto", model_type="ols", y="y", x=["x"])["run_id"]
    client, params = TestClient(app), {"project_root": str(project.root)}

    def apply(node, artifact, kind, **fields):
        body = {"source_run_id": run, "source_node_id": node, "source_artifact_id": artifact, **fields}
        preview = client.post(f"/data-operations/{kind}/preview", params=params, json=body)
        assert preview.status_code == 200, preview.text
        done = client.post(f"/data-operations/{kind}/confirm", params=params,
                           json={**body, "preview_fingerprint": preview.json()["preview"]["fingerprint"]})
        assert done.status_code == 200, done.text
        effect = done.json()["effect"]
        return effect["child_node_id"], effect["artifact_id"], effect

    def rows(node):
        return client.get(f"/runs/{run}/datasets/rows", params={**params, "node_id": node, "limit": count}).json()["rows"]

    node, artifact, _ = apply("stage:raw", "raw_d.csv", "transform", operation="lag", parameters={"columns": ["ticket"], "lags": [1]})
    node, artifact, _ = apply(node, artifact, "transform", operation="recode", parameters={
        "column": "site", "output": "place", "rules": [{"from": "008", "to": "other"}, {"from": "else", "to": "copy"}]})
    node, artifact, _ = apply(node, artifact, "transform", operation="subset", parameters={
        "filters": [{"column": "place", "op": "in", "value": ["001", "002"]}]})
    shown = rows(node)
    chosen = [i for i in range(count) if i % 9 in (1, 2)]
    assert [row["place"] for row in shown] == [f"{i % 9:03d}" for i in chosen]
    assert [int(row["ticket_lag1"]) for row in shown] == [2**53 + 1 + 2 * (i - 1) for i in chosen]

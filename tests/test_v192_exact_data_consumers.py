"""Exploration, exported scripts and saved tables follow the same exact rules as the data operations."""

from __future__ import annotations

from dataclasses import replace
import hashlib

import pandas as pd
import pytest
from fastapi.testclient import TestClient

from test_script_export_data_oracles import execute, fresh_directory
from test_script_export_render import renderer
from workbench.api import app
from workbench.data_operation_registry import get_data_operation
from workbench.data_operations import (
    DataColumnCastSpecV1, DataTransformSpecV1, apply_data_column_cast, apply_data_transform, preview_data_column_cast,
    preview_data_transform,
)
from workbench.orchestrator import run_workflow
from workbench.projects import create_project
from workbench.script_export.builder import _Builder
from workbench.script_export.plan import ScriptPlan, ScriptSource, ScriptStep
from workbench.statistical_exploration_compute import _filter_mask, _stata_moments
from workbench.statistical_exploration_spec import FilterSpec

DAYS = pd.to_datetime(["2026-01-01", "2026-01-02", None, "2026-01-05"])


def _rows(series: pd.Series, operator: str, value) -> list[int]:
    mask = _filter_mask(series.to_frame("v"), (FilterSpec(column="v", operator=operator, value=value),))
    return [int(row) for row in mask.to_numpy().nonzero()[0]]


@pytest.mark.parametrize("zone", [None, "Asia/Shanghai"])
def test_an_exploration_filter_reads_a_list_of_dates(zone) -> None:
    days = pd.Series(DAYS).dt.tz_localize(zone)
    assert _rows(days, "in", ["2026-01-02", "2026-01-05"]) == [1, 3]
    assert _rows(days, "not_in", ["2026-01-02"]) == [0, 3]
    assert _rows(days, "in", ["2030-01-01"]) == []


def test_an_exploration_filter_keeps_its_other_list_results() -> None:
    names = pd.Series(["a", None, "b", "c"])
    assert _rows(names, "in", ["a", "z"]) == [0]
    assert _rows(names, "not_in", ["a", "z"]) == [2, 3]
    assert _rows(pd.Series([1, None, 3], dtype="Int64"), "not_in", [1]) == [2]


def test_the_exploration_sum_of_large_integers_is_exact() -> None:
    identifiers = pd.Series([1_700_000_000_000_000_000 + step for step in range(9)])
    assert _stata_moments(identifiers)["sum"] == sum(identifiers.tolist()) > 2**63
    assert _stata_moments(pd.Series([1, 2, 4]))["sum"] == 7
    assert _stata_moments(pd.Series([0.5, 1.0]))["sum"] == 1.5


def _run_script(frame, operation, parameters, language, fmt="csv"):
    directory = fresh_directory()
    path = directory / f"data.{fmt}"
    frame.to_parquet(path, index=False) if fmt == "parquet" else frame.to_csv(path, index=False)
    expected = get_data_operation(operation).run(frame, parameters, None)
    source = ScriptSource("source", fmt, path.name, hashlib.sha256(path.read_bytes()).hexdigest())
    step = ScriptStep("step", "data_operation", "data." + operation, parameters, ("source",),
                      expected={"nrows": len(expected), "columns": list(expected.columns)})
    plan = ScriptPlan("exact", operation, (source,), (step,), "1.9.2", "6" * 64)
    export = renderer()(plan, language)
    tail = {"python": "data['step'].to_csv('result.csv', index=False)",
            "r": 'write.csv(data[["step"]], "result.csv", row.names=FALSE, na="")'}[language]
    code, output = execute(replace(export, text=f"{export.text}\n{tail}\n"), directory, plan)
    assert code == 0, output
    return pd.read_csv(directory / "result.csv", dtype=str), expected


@pytest.mark.parametrize("operator, kept", [("in", ["2"]), ("not_in", ["1", "4"])])
def test_an_exported_python_filter_reads_a_list_of_dates(operator, kept) -> None:
    frame = pd.DataFrame({"day": DAYS, "row": [1, 2, 3, 4]})
    parameters = {"filters": [{"column": "day", "op": operator, "value": ["2026-01-02"]}]}
    actual, expected = _run_script(frame, "subset", parameters, "python", "parquet")
    assert actual["row"].tolist() == kept == expected["row"].astype(str).tolist()


@pytest.mark.parametrize("language", ["python", "r"])
@pytest.mark.parametrize("values, rules, made", [
    (["007", "12", "x"], [{"from": "x", "to": 9}, {"from": "else", "to": "copy"}], ["007", "12", "9"]),
    (["a", "b", "b"], [{"from": "a", "to": "001"}, {"from": "b", "to": "2"}], ["001", "2", "2"]),
])
def test_an_exported_recode_keeps_codes_as_text(language, values, rules, made) -> None:
    actual, expected = _run_script(pd.DataFrame({"v": values}), "recode", {"column": "v", "output": "n", "rules": rules}, language)
    assert actual["n"].tolist() == made == expected["n"].tolist()


@pytest.mark.parametrize("language", ["python", "r"])
def test_an_exported_recode_still_makes_plain_numbers_numeric(language) -> None:
    rules = [{"from": "x", "to": None}, {"from": "else", "to": "copy"}]
    frame = pd.DataFrame({"v": ["1", "2.50", "x"]})
    actual, expected = _run_script(frame, "recode", {"column": "v", "output": "n", "rules": rules}, language)
    assert expected["n"].dtype == "float64" and actual["n"].astype(float).tolist()[:2] == [1.0, 2.5]
    assert actual["n"][1] == "2.5"


def test_an_exported_difference_of_unsigned_integers_can_be_negative() -> None:
    frame = pd.DataFrame({"v": pd.Series([5, 3, 9], dtype="uint8")})
    parameters = {"columns": ["v"], "lags": [1], "difference": 1}
    actual, expected = _run_script(frame, "lag", parameters, "python", "parquet")
    assert float(actual["v_lag1"][2]) == expected["v_lag1"][2] == -2


def test_a_converted_date_column_is_filtered_by_a_list_and_exported_as_saved(tmp_path) -> None:
    count = 40
    frame = pd.DataFrame({"y": [i % 7 + .5 for i in range(count)], "x": [i % 5 + .1 * i for i in range(count)],
                          "note": ["n"] * (count - 1) + ["m"], "site": [f"{i % 9:03d}" for i in range(count)],
                          "day": pd.date_range("2026-01-01", periods=count).strftime("%Y-%m-%d")})
    source = tmp_path / "d.csv"
    frame.to_csv(source, index=False)
    root = create_project(tmp_path, "p").root
    run = run_workflow(root, [source], mode="auto", model_type="ols", y="y", x=["x"])["run_id"]
    client, params = TestClient(app), {"project_root": str(root)}

    cast = DataColumnCastSpecV1(source_run_id=run, source_node_id="stage:raw", source_artifact_id="raw_d.csv",
                                column="day", target_dtype="datetime")
    dated = apply_data_column_cast(root, cast, preview_data_column_cast(root, cast))
    subset = DataTransformSpecV1(
        source_run_id=run, source_node_id=dated.child_node_id, source_artifact_id=dated.artifact_id, operation="subset",
        parameters={"filters": [{"column": "day", "op": "not_in", "value": ["2026-01-03", "2026-01-04"]}]})
    kept = apply_data_transform(root, subset, preview_data_transform(root, subset))
    shown = client.get(f"/runs/{run}/datasets/rows", params={**params, "node_id": kept.child_node_id, "limit": count}).json()["rows"]
    assert [row["day"][:10] for row in shown] == [day for i, day in enumerate(frame["day"]) if i not in (2, 3)]
    builder = _Builder(root, run)
    saved = builder.frames[builder.dataset(run, kept.child_node_id)]
    assert saved["site"].tolist() == [site for i, site in enumerate(frame["site"]) if i not in (2, 3)]

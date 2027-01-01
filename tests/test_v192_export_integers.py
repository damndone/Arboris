"""Run exported data steps and compare integers without passing either side through a float."""

import hashlib
import runpy

import pandas as pd
import pytest

from workbench.data_operation_registry import get_data_operation
from workbench.script_export.plan import ScriptPlan, ScriptSource, ScriptStep
from workbench.script_export.render import export_script


def _steps(path, operation, parameters, left, right=None):
    sources = []
    for name, frame in (("left", left), ("right", right)):
        if frame is None:
            continue
        file = path / (name + ".csv")
        frame.to_csv(file, index=False)
        options = {"exact_decimals": True}
        kinds = {c: str(frame[c].dtype) for c in frame if str(frame[c].dtype) in {"Int64", "UInt64"}}
        if kinds:
            options["integer_columns"] = kinds
        sources.append(ScriptSource(name, "csv", file.name, hashlib.sha256(file.read_bytes()).hexdigest(), options))
    result = get_data_operation(operation).run(left, parameters, right)
    step = ScriptStep("changed", "data_operation", "data." + operation, parameters,
                      tuple(x.source_id for x in sources), expected={"nrows": len(result), "columns": list(result)})
    return ScriptPlan("data", "run", tuple(sources), (step,), "1.9.2", "b" * 64), result


def _run(path, plan):
    script = export_script(plan, "python", require_native=True)
    file = path / script.filename
    file.write_text(script.text)
    return runpy.run_path(str(file))["data"]


def _whole(column):
    return [None if pd.isna(v) else int(v) for v in column]


def _compare(path, operation, parameters, left, right=None):
    plan, expected = _steps(path, operation, parameters, left, right)
    frames = _run(path, plan)
    for column in expected:
        if pd.api.types.is_integer_dtype(expected[column].dtype):
            assert _whole(frames["changed"][column]) == _whole(expected[column]), (
                f"Keep {column} exact before {operation} introduces a blank or chooses a common type"
            )
    return frames, expected


@pytest.mark.parametrize("wide", [2**53 - 1, 2**53 + 1, -(2**53 + 3), 2**63 - 1, 2**63 + 3, 2**64 - 1])
@pytest.mark.parametrize("operation", ["merge", "append"])
def test_integer_survives_a_missing_row_or_column(tmp_path, wide, operation):
    left = pd.DataFrame({"sample": [1, 2]})
    right = pd.DataFrame({"sample": [1], "number": [wide]})
    settings = {"keys": ["sample"], "how": "left"} if operation == "merge" else {"schema_policy": "union"}
    tables, result = _compare(tmp_path, operation, settings, left, right)
    assert _whole(tables["changed"]["number"]) == ([wide, None] if operation == "merge" else [None, None, wide])
    assert _whole(tables["right"]["number"]) == [wide]
    if wide > 2**53:
        assert pd.api.types.is_integer_dtype(tables["changed"]["number"])
    else:
        assert tables["changed"]["number"].dtype == result["number"].dtype


@pytest.mark.parametrize("how", ["left", "outer", "right", "inner"])
def test_merge_keys_do_not_match_the_nearest_double_and_duplicate_labels_stay_distinct(tmp_path, how):
    power = 2**53
    left = pd.DataFrame({"key": [power + 1, power + 2], "serial": [power + 3, power + 5]})
    right = pd.DataFrame({"key": [float(power), float(power + 2)], "serial": [power + 7, power + 9]})
    frames, expected = _compare(tmp_path, "merge", {"keys": ["key"], "how": how}, left, right)
    assert _whole(frames["changed"]["serial_right"]) == _whole(expected["serial_right"])
    assert frames["right"]["key"].dtype == "float64"


def test_appending_a_whole_number_stored_as_a_decimal_uses_one_exact_type(tmp_path):
    a = pd.DataFrame({"n": [2**63 + 3]})
    b = pd.DataFrame({"n": [5., None]})
    _compare(tmp_path, "append", {"schema_policy": "union"}, a, b)


def test_wide_to_long_shares_an_integer_type_with_an_integral_double(tmp_path):
    frame = pd.DataFrame({"case": [8, 9], "before": [2**53 + 3, 4], "after": [2., None]})
    _compare(tmp_path, "reshape", {"direction": "wide_to_long", "id_columns": ["case"],
                                   "value_columns": ["before", "after"]}, frame)


def test_pivot_preserves_large_cells_next_to_empty_cells(tmp_path):
    frame = pd.DataFrame({"row": [1, 1, 2], "time": ["a", "b", "a"], "n": [3, 2**63 - 1, 4]})
    _compare(tmp_path, "reshape", {"direction": "long_to_wide", "index": ["row"], "columns": "time", "values": "n"}, frame)


@pytest.mark.parametrize("difference", [0, 1, 2])
@pytest.mark.parametrize("start", [2**53 + 1, 2**63 + 5, -(2**63) + 8])
def test_subtract_before_any_conversion_and_then_shift(tmp_path, start, difference):
    frame = pd.DataFrame({"stamp": [start, start - 3, start + 2, start + 3, start + 4]})
    settings = {"columns": ["stamp"], "lags": [1, 2, 8], "difference": difference}
    tables, _ = _compare(tmp_path, "lag", settings, frame)
    lagged = _whole(tables["changed"]["stamp_lag1"])
    assert lagged == [None] * (difference + 1) + [
        v if not difference else v - int(frame["stamp"].iloc[i - difference])
        for i, v in enumerate([start, start - 3, start + 2, start + 3]) if i >= difference
    ], "Subtract as integers before the shift so adjacent large integers remain distinct"


def test_a_difference_can_itself_be_too_wide_even_with_ordinary_inputs(tmp_path):
    frame = pd.DataFrame({"n": [-2**53, 1, 0]})
    _compare(tmp_path, "lag", {"columns": ["n"], "lags": [1], "difference": 1}, frame)


def test_ordinary_differences_keep_the_usable_decimal_type(tmp_path):
    frame = pd.DataFrame({"n": [5, 3, 9]})
    tables, expected = _compare(tmp_path, "lag", {"columns": ["n"], "lags": [1], "difference": 1}, frame)
    pd.testing.assert_series_equal(tables["changed"]["n_lag1"], expected["n_lag1"])


def test_invalid_combination_names_the_column_and_an_alternative(tmp_path):
    from dataclasses import replace

    frame = pd.DataFrame({"record": [2**53 + 1]})
    plan, _ = _steps(tmp_path, "append", {"schema_policy": "union"}, frame, pd.DataFrame({"record": [4.]}))
    path = tmp_path / "right.csv"
    path.write_text("record\n1.5\n")
    other = replace(plan.sources[1], sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    with pytest.raises(ValueError, match="record.*text"):
        _run(tmp_path, replace(plan, sources=(plan.sources[0], other)))


@pytest.mark.parametrize("missing", [[], [None, None], [None, 2**64 - 1]])
def test_empty_and_nullable_inputs_do_not_change_a_lag(tmp_path, missing):
    frame = pd.DataFrame({"n": pd.array(missing, dtype="UInt64")})
    _compare(tmp_path, "lag", {"columns": ["n"], "lags": [1, 4], "difference": 1}, frame)


def test_file_identity_and_the_legacy_reading_of_decimal_columns_still_apply(tmp_path):
    raw = b"n,x\n9007199254740993,1\n,2\n"
    path = tmp_path / "old.csv"
    path.write_bytes(raw)
    source = ScriptSource("source", "csv", path.name, hashlib.sha256(raw).hexdigest())
    plan = ScriptPlan("past", "run", (source,), (), "1.9.1", "1" * 64)
    assert _run(tmp_path, plan)["source"]["n"].iloc[0].hex() == float(2**53).hex()
    path.write_bytes(raw.replace(b"993", b"992"))
    with pytest.raises(AssertionError, match="SHA256 mismatch"):
        _run(tmp_path, plan)


@pytest.fixture(scope="module")
def completed_merge(tmp_path_factory):
    import numpy as np
    from fastapi.testclient import TestClient
    from test_script_export_lineage_builder import finished
    from workbench.api import app
    from workbench.data_operations import DataTransformSpecV1, apply_data_transform, preview_data_transform
    from workbench.orchestrator import run_workflow
    from workbench.projects import create_project

    tmp = tmp_path_factory.mktemp("exported-merge")
    root = create_project(tmp, "synthetic").root
    ids = np.arange(160)
    data = pd.DataFrame({"rowid": ids, "x": np.sin(ids), "y": np.cos(ids) + np.sin(ids)})
    secondary = pd.DataFrame({"rowid": ids[::2], "parcel": 2**53 + 1 + ids[::2],
                              "z": np.sin(ids[::2]), "v": np.cos(ids[::2])})
    sources = []
    for name, frame in (("a", data), ("b", secondary)):
        path = tmp / (name + ".csv")
        frame.to_csv(path, index=False)
        y, x = ("y", "x") if name == "a" else ("z", "v")
        run = run_workflow(root, [path], mode="auto", model_type="ols", y=y, x=[x])
        assert run["status"] == "completed"
        sources.append(run["run_id"])
    spec = DataTransformSpecV1(sources[0], "stage:raw", "raw_a.csv", "merge", {"keys": ["rowid"]},
                               sources[1], "stage:raw", "raw_b.csv")
    merged = apply_data_transform(root, spec, preview_data_transform(root, spec))
    with TestClient(app) as client:
        response = client.post("/data-operations/model-run", params={"project_root": str(root)}, json={
            "source_run_id": sources[0], "source_node_id": merged.child_node_id, "source_artifact_id": merged.artifact_id,
            "model_type": "ols", "y": "y", "x": ["x"]})
        assert response.status_code == 200, response.text
        run_id = response.json()["run_id"]
        finished(client, root, run_id)
    return root, run_id


@pytest.mark.parametrize("language", ["python", "r", "stata"])
def test_completed_model_package_keeps_the_unused_identifier_from_the_secondary_source(completed_merge, language):
    import json
    from dataclasses import replace
    from test_script_export_data_oracles import execute, fresh_directory
    from workbench.services.script_export import _prepare

    directory = fresh_directory()
    files, _, _ = _prepare(*completed_merge, "model:ols_1", language, False)
    for name, raw in files.items():
        (directory / name).write_bytes(raw)
    plan = ScriptPlan.from_dict(json.loads(files["plan.json"]))
    exported = export_script(plan, language)
    assert files[exported.filename] == exported.text.encode()
    step = next(step for step in plan.steps if step.operation == "data.merge")
    index = plan.steps.index(step) + 1
    tail = {
        "python": f"data[{step.step_id!r}].to_csv('output.csv', index=False)",
        "r": f'write.csv(data[["{step.step_id}"]], "output.csv", row.names=FALSE, na="")',
        "stata": f'frame wb{index}: export delimited using "output.csv", replace',
    }
    exit_code, _ = execute(replace(exported, text=exported.text + tail[language] + "\n"), directory, plan)
    assert exit_code == 0, f"Check the generated {language} package in {directory}"
    output = pd.read_csv(directory / "output.csv", dtype=str, keep_default_na=False)
    assert list(output["parcel"]) == [str(2**53 + 1 + i) if i % 2 == 0 else "" for i in range(160)]
    assert "Integer preservation v2" in exported.text
    if language != "python":
        assert "parcel" in exported.text and "as text" in exported.text


@pytest.mark.parametrize("language", ["r", "stata"])
def test_using_a_wide_identifier_in_arithmetic_refuses_before_export(completed_merge, language):
    from dataclasses import replace
    from workbench.script_export.builder import build_script_plan
    from workbench.script_export.plan import ScriptExportRefusal

    plan = build_script_plan(*completed_merge, "model:ols_1").plan
    step = next(step for step in plan.steps if step.operation == "data.merge")
    lag = ScriptStep("delta", "data_operation", "data.lag", {"columns": ["parcel"], "lags": [1], "difference": 1},
                     (step.step_id,))
    with pytest.raises(ScriptExportRefusal, match="parcel.*Python") as refused:
        export_script(replace(plan, steps=plan.steps[:plan.steps.index(step) + 1] + (lag,)), language)
    assert refused.value.code == "INEXACT_INTEGER" and language in str(refused.value).lower()


def test_a_verified_csv_step_snapshot_preserves_nullable_integer_digits(tmp_path):
    from workbench.script_export.plan import ScriptSnapshot

    path = tmp_path / "evidence.csv"
    raw = b"n,rowid\n9223372036854775807,1\n,2\n"
    path.write_bytes(raw)
    digest = hashlib.sha256(raw).hexdigest()
    source = ScriptSource("source", "csv", path.name, digest, {"integer_columns": {"n": "Int64"}})
    snap = ScriptSnapshot(path.name, "csv", digest, 2, ("n", "rowid"), exact_decimals=True)
    step = ScriptStep("normalized", "data_operation", "data.cleaning", {"identity": False}, ("source",),
                      expected={"nrows": 2, "columns": snap.columns, "integer_columns": {"n": "Int64"}}, snapshot=snap)
    plan = ScriptPlan("snapshot", "run", (source,), (step,), "1.9.2", "3" * 64)
    file = tmp_path / "script.py"
    file.write_text(export_script(plan, "python").text)
    assert _whole(runpy.run_path(str(file))["data"]["normalized"]["n"]) == [2**63-1, None]


def test_export_records_extreme_values_even_if_a_host_saturates_integer_casts(monkeypatch):
    from workbench.data_v2 import bitmaps
    from workbench.script_export.builder import _wide_columns

    frame = pd.DataFrame({"signed": pd.array([-(2**63), None], "Int64"),
                          "large": [2**63 - 1, 0], "unsigned": pd.array([2**64 - 1, None], "UInt64"),
                          "small": [1, 2]})
    monkeypatch.setattr(bitmaps, "library", lambda: None)
    assert _wide_columns(frame) == {"signed": "Int64", "large": "int64", "unsigned": "UInt64"}


@pytest.mark.parametrize("bad", [{"n": True}, {"n": 0}, {"n": 1, "k": 1}, {"missing": 1}, {"n": "1"}])
def test_only_bound_distinct_integer_positions_can_enter_a_reader(bad):
    from workbench.script_export.plan import ScriptExportRefusal

    source = ScriptSource("s", "csv", "cells.csv", "a" * 64,
                          {"wide_integers": bad, "integer_columns": {"n": "Int64", "k": "uint64"}})
    plan = ScriptPlan("synthetic", "reader", (source,), (), "1.9.2", "b" * 64)
    for language in ("python", "r", "stata"):
        with pytest.raises(ScriptExportRefusal) as refused:
            export_script(plan, language)
        assert refused.value.code == "UNSUPPORTED_READ_OPTIONS"


@pytest.mark.parametrize("language", ["python", "r", "stata"])
def test_coverage_tells_the_user_how_a_long_integer_is_preserved(completed_merge, language):
    from workbench.services.script_export import _prepare

    _, summary, _ = _prepare(*completed_merge, "model:ols_1", language, False)
    notes = [entry["note"] for entry in summary["coverage"] if "parcel" in entry["note"]]
    assert len(notes) == 1, "Describe the protected column once in the export dialog"
    assert ("as text" if language != "python" else "as integers") in notes[0]


def test_subtraction_outside_int64_is_explicit_even_when_the_lag_hides_a_row(tmp_path):
    from dataclasses import replace

    frame = pd.DataFrame({"counter": [0, 1, 3]})
    plan, _ = _steps(tmp_path, "lag", {"columns": ["counter"], "lags": [1], "difference": 1}, frame)
    path = tmp_path / "left.csv"
    path.write_text(f"counter\n0\n1\n{2**64 - 1}\n")
    source = replace(plan.sources[0], sha256=hashlib.sha256(path.read_bytes()).hexdigest())
    with pytest.raises(ValueError, match="signed integer range in counter.*Rescale"):
        _run(tmp_path, replace(plan, sources=(source,)))


@pytest.mark.parametrize("value", [2**53 + 3, 2**54 + 7])
def test_remaining_audit_examples_survive_both_shapes_of_gap(tmp_path, value):
    other = pd.DataFrame({"k": [1], "val": [value]})
    for operation, args in (("append", {"schema_policy": "union"}), ("merge", {"keys": ["k"]})):
        folder = tmp_path / operation
        folder.mkdir()
        _compare(folder, operation, args, pd.DataFrame({"k": [1, 2]}), other)


@pytest.mark.parametrize("language", ["r", "stata"])
def test_unpositioned_integer_metadata_never_falls_back_to_a_lossy_reader(language):
    from workbench.script_export.plan import ScriptExportRefusal

    source = ScriptSource("source", "csv", "source.csv", "1" * 64, {"integer_columns": {"invoice": "UInt64"}})
    plan = ScriptPlan("example", "run", (source,), (), "1.9.2", "0" * 64)
    with pytest.raises(ScriptExportRefusal, match="invoice.*Python"):
        export_script(plan, language)


def test_preserved_identifiers_are_also_checked_through_a_padded_code_and_an_empty_left_side(tmp_path):
    from dataclasses import replace

    left = pd.DataFrame({"k": pd.Series([], dtype="int64")})
    right = pd.DataFrame({"k": [2, 3], "region": ["007", "000"], "n": [2**63 + 5, 2**64 - 1]})
    plan, _ = _steps(tmp_path, "merge", {"keys": ["k"], "how": "right"}, left, right)
    lhs, rhs = plan.sources
    rhs = replace(rhs, read_options={"text_columns": {"region": 2}})
    actual = _run(tmp_path, replace(plan, sources=(lhs, rhs)))["changed"]
    assert actual["region"].tolist() == ["007", "000"]
    assert _whole(actual["n"]) == [2**63 + 5, 2**64 - 1]

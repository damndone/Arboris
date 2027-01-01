"""Uploaded Parquet and SQLite files are read exactly, by every entrance, and never confused with internal snapshots."""
from __future__ import annotations

import datetime as dt
import decimal
import io
import json
import sqlite3
import zipfile

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from workbench.tabular_io import read_upload, table_names, upload_row_count


def database(path, script="", rows=(), *, journal=None):
    with sqlite3.connect(path) as connection:
        if journal:
            connection.execute(f"PRAGMA journal_mode={journal}")
        connection.executescript(script)
        for statement, values in rows:
            connection.executemany(statement, values)
    connection.close()
    return path


def parquet(path, **columns):
    pq.write_table(pa.table(columns), path)
    return path


@pytest.fixture
def study():
    rng = np.random.default_rng(7)
    age = rng.integers(20, 60, 80)
    training = rng.integers(0, 2, 80)
    return pd.DataFrame({"wage": (5 + .3 * age + 2 * training + rng.normal(0, 1, 80)).round(2), "age": age, "training": training,
                         "region": np.where(age > 40, "north", "south")})


@pytest.fixture
def files(tmp_path, study):
    study.to_csv(tmp_path / "study.csv", index=False)
    study.to_parquet(tmp_path / "study.parquet")
    with sqlite3.connect(tmp_path / "study.sqlite") as connection:
        pd.DataFrame({"note": ["first table"]}).to_sql("notes", connection, index=False)
        study.to_sql("study", connection, index=False)
    connection.close()
    return tmp_path


def test_both_formats_hold_the_same_table_as_the_csv(files, study):
    pd.testing.assert_frame_equal(read_upload(files / "study.parquet"), study, check_exact=True)
    pd.testing.assert_frame_equal(read_upload(files / "study.sqlite", sheet_name="study"), study, check_exact=True)
    assert table_names(files / "study.sqlite") == ["notes", "study"]
    assert list(read_upload(files / "study.sqlite")) == ["note"]
    assert table_names(files / "study.parquet") == table_names(files / "study.csv") == []


@pytest.mark.parametrize("name", ["study.parquet", "study.sqlite"])
def test_partial_reads_agree_with_the_full_read(files, study, name):
    sheet = "study" if name.endswith("sqlite") else None
    assert upload_row_count(files / name, sheet_name=sheet) == 80
    pd.testing.assert_frame_equal(read_upload(files / name, nrows=3, sheet_name=sheet), study.head(3))
    assert list(read_upload(files / name, nrows=0, sheet_name=sheet)) == list(study)
    pd.testing.assert_frame_equal(read_upload(files / name, usecols=["age", "wage"], sheet_name=sheet)[["wage", "age"]],
                                  study[["wage", "age"]])
    blob = files / "blob"
    blob.write_bytes((files / name).read_bytes())
    suffix = (files / name).suffix
    pd.testing.assert_frame_equal(read_upload(blob, suffix=suffix, sheet_name=sheet), study)
    pd.testing.assert_frame_equal(read_upload(io.BytesIO(blob.read_bytes()), suffix=suffix, sheet_name=sheet), study)
    with pytest.raises(ValueError, match="absent"):
        read_upload(files / name, usecols=["absent"], sheet_name=sheet)


def test_parquet_types_become_the_plain_types_an_analysis_uses(tmp_path):
    path = parquet(
        tmp_path / "typed.parquet",
        small=pa.array([100, 101], pa.int8()), gap=pa.array([1, None], pa.int32()), half=pa.array([.5, .25], pa.float32()),
        money=pa.array([decimal.Decimal("0.10"), decimal.Decimal("12345678901234567.89")], pa.decimal128(20, 2)),
        day=pa.array([dt.date(2024, 2, 29), None]), clock=pa.array([dt.time(9, 30), None]),
        group=pa.array(["b", "a"]).dictionary_encode(), code=pa.array(["007", None]), empty=pa.nulls(2),
        flag=pa.array([True, False]), when=pa.array([dt.datetime(2024, 1, 1, 5), None]),
    )
    frame = read_upload(path)
    assert {name: str(kind) for name, kind in frame.dtypes.items()} == {
        "small": "int64", "gap": "float64", "half": "float64", "money": "float64", "day": "datetime64[us]", "clock": "str",
        "group": "str", "code": "str", "empty": "float64", "flag": "bool", "when": "datetime64[us]"}
    assert list(frame["money"]) == [float("0.10"), float("12345678901234567.89")]
    assert frame["day"][0] == pd.Timestamp("2024-02-29") and frame["clock"][0].startswith("09:30:00")
    assert frame["code"][0] == "007" and frame.iloc[1][["gap", "day", "clock", "code", "empty", "when"]].isna().all()


def test_a_saved_pandas_index_stays_visible_as_a_column(tmp_path):
    pd.DataFrame({"x": [1, 2]}, index=pd.Index([10, 20], name="person")).to_parquet(tmp_path / "indexed.parquet")
    assert read_upload(tmp_path / "indexed.parquet").to_dict("list") == {"x": [1, 2], "person": [10, 20]}


@pytest.mark.parametrize("values", [
    pa.array([[1], [2]]), pa.array([{"a": 1}, {"a": 2}]), pa.array([b"\x00", b"\x01"]),
    pa.array([dt.timedelta(1), None]), pa.array([2**63, 1], pa.uint64()), pa.array([2**53 + 1, None], pa.int64()),
], ids=["list", "struct", "binary", "duration", "uint64", "inexact"])
def test_a_parquet_column_that_cannot_be_kept_exactly_is_refused_by_name(tmp_path, values):
    with pytest.raises(ValueError, match="odd"):
        read_upload(parquet(tmp_path / "odd.parquet", ok=pa.array([1, 2]), odd=values))


def test_sqlite_columns_keep_every_value_whatever_their_declared_type(tmp_path):
    path = database(tmp_path / "loose.db", "CREATE TABLE t(whole, gap, real_, mixed, words, blank);", [
        ("INSERT INTO t VALUES (?,?,?,?,?,?)", [(2**60 + 1, 1, 1, 7, "a", None), (2, None, .1, "7a", "", None),
                                                (3, 3, None, .1, None, None)])])
    frame = read_upload(path)
    assert {name: str(kind) for name, kind in frame.dtypes.items()} == {
        "whole": "int64", "gap": "float64", "real_": "float64", "mixed": "str", "words": "str", "blank": "float64"}
    assert list(frame["whole"]) == [2**60 + 1, 2, 3] and list(frame["mixed"]) == ["7", "7a", "0.1"]
    assert frame["words"][1] == "" and pd.isna(frame["words"][2])


@pytest.mark.parametrize("value", [b"\x00\x01", 2**53 + 1], ids=["blob", "inexact"])
def test_a_sqlite_column_that_cannot_be_kept_exactly_is_refused_by_name(tmp_path, value):
    path = database(tmp_path / "odd.db", "CREATE TABLE t(ok, odd);", [("INSERT INTO t VALUES (?,?)", [(1, value), (2, None)])])
    with pytest.raises(ValueError, match="odd"):
        read_upload(path)


def test_a_covering_index_never_reorders_the_rows(tmp_path):
    path = database(tmp_path / "indexed.db", "CREATE TABLE t(x, y); CREATE INDEX by_x ON t(x);",
                    [("INSERT INTO t VALUES (?,?)", [(3, "c"), (1, "a"), (2, "b")])])
    assert list(read_upload(path, usecols=["x"])["x"]) == list(read_upload(path)["x"]) == [3, 1, 2]


def test_only_real_tables_are_offered_and_odd_names_are_quoted(tmp_path):
    path = database(tmp_path / "names.db", '''CREATE TABLE "a ""b"""(id INTEGER PRIMARY KEY AUTOINCREMENT, "select" TEXT,
        twice AS (id * 2)); INSERT INTO "a ""b"""("select") VALUES ('v'); CREATE VIEW seen AS SELECT 1 AS one;''')
    assert table_names(path) == ['a "b"']
    assert read_upload(path).to_dict("list") == {"id": [1], "select": ["v"], "twice": [2]}
    with pytest.raises(ValueError, match="seen"):
        read_upload(path, sheet_name="seen")


def test_a_database_that_may_be_missing_rows_or_is_not_one_is_refused(tmp_path):
    with pytest.raises(ValueError, match="journal_mode=DELETE"):
        read_upload(database(tmp_path / "wal.db", "CREATE TABLE t(x); INSERT INTO t VALUES (1);", journal="WAL"))
    (tmp_path / "text.db").write_text("x,y\n1,2\n")
    with pytest.raises(ValueError, match="not a readable SQLite database"):
        read_upload(tmp_path / "text.db")
    with pytest.raises(ValueError, match="no tables"):
        read_upload(database(tmp_path / "none.db", "CREATE VIEW v AS SELECT 1 AS x;"))
    (tmp_path / "broken.parquet").write_bytes(b"PAR1 broken PAR1")
    with pytest.raises(ValueError, match="could not be read"):
        read_upload(tmp_path / "broken.parquet")


def test_reading_a_database_leaves_no_trace(files):
    before = {item.name: item.read_bytes() for item in files.iterdir()}
    read_upload(files / "study.sqlite", sheet_name="study")
    assert {item.name: item.read_bytes() for item in files.iterdir()} == before


@pytest.fixture
def client():
    from workbench.api_errors import register_error_handlers
    from workbench.http import data_operation_routes, operation_routes, projects_routes, runs_routes

    app = FastAPI()
    register_error_handlers(app)
    for module in (projects_routes, operation_routes, runs_routes, data_operation_routes):
        app.include_router(module.router)
    return TestClient(app)


def project(tmp_path):
    from workbench.projects import create_project

    return create_project(tmp_path, "project").root


def submit(root, path, sheet="", x="age,training"):
    from workbench.events import get_event_manager
    from workbench.services.run_service import _submit_run

    events = get_event_manager()
    assert events.try_acquire_slot()
    run = _submit_run(root, form={"model_type": "ols", "y": "wage", "x": x, "sheet_name": sheet},
                      upload_bytes=path.read_bytes(), upload_filename=path.name, started_at="2026-12-25T00:00:00+00:00")
    return finished(root, run["run_id"])


def finished(root, run_id):
    import time

    manifest = root / "runs" / run_id / "run_manifest.json"
    for _ in range(600):
        state = json.loads(manifest.read_text())
        if state["status"] not in ("running", "queued"):
            break
        time.sleep(.1)
    assert state["status"] == "completed", state
    return run_id


def coefficients(root, run_id):
    from workbench.services.results_service import read_model_results

    [model] = read_model_results(root / "runs" / run_id)
    return model["nobs"], model["coefficients"]


FORMATS = [("study.parquet", ""), ("study.sqlite", "study")]


@pytest.mark.parametrize("name,sheet", FORMATS)
def test_the_preview_shows_the_rows_and_the_tables(client, files, study, tmp_path, name, sheet):
    root = project(tmp_path)
    shown = client.post("/uploads/preview", data={"project_root": str(root), "sheet_name": sheet},
                        files={"file": (name, (files / name).read_bytes())})
    assert shown.status_code == 200, shown.text
    shown = shown.json()
    assert shown["columns"] == list(study) and shown["total_rows"] == 80 and len(shown["rows"]) == 80
    assert shown["rows"][0]["region"] == study["region"][0]
    assert shown["sheet_names"] == (["notes", "study"] if sheet else []) and (shown["selected_sheet"] or "") == sheet
    refused = client.post("/uploads/preview", data={"project_root": str(root), "sheet_name": sheet, "transpose": "true"},
                          files={"file": (name, (files / name).read_bytes())})
    assert refused.status_code == 422 and "transpos" in refused.text


@pytest.mark.parametrize("name,sheet", FORMATS)
def test_a_run_its_rerun_and_the_data_view_use_the_uploaded_table(client, files, study, tmp_path, name, sheet):
    from workbench.data_operations.casts import dataset_node_artifact_id, read_verified_table
    from workbench.data_operations.graph import locate_source
    from workbench.services.rerun_service import RerunService, RerunSubmissionRequest

    root = project(tmp_path)
    expected = coefficients(root, submit(root, files / "study.csv"))
    run = submit(root, files / name, sheet)
    assert coefficients(root, run) == expected
    *_, artifact, stored = locate_source(root, run, "stage:raw")
    assert stored.read_bytes() == (files / name).read_bytes()
    pd.testing.assert_frame_equal(read_verified_table(stored, artifact["sha256"])[1], study)
    child = RerunService(root).submit(RerunSubmissionRequest(run, "model:ols_1", {"covariance": "unadjusted"}))
    finished(root, child.run_id)
    assert coefficients(root, child.run_id)[0] == 80
    dispatched = client.post("/data-operations/model-run", params={"project_root": str(root)}, json={
        "source_run_id": run, "source_node_id": "stage:raw", "source_artifact_id": dataset_node_artifact_id(root, run, "stage:raw"),
        "model_type": "ols", "y": "wage", "x": ["age", "training"], "covariance": ""})
    assert dispatched.status_code < 300, dispatched.text
    assert coefficients(root, finished(root, dispatched.json()["run_id"])) == expected


@pytest.mark.parametrize("name,sheet", FORMATS)
def test_a_workflow_starts_from_the_uploaded_table(client, files, tmp_path, name, sheet):
    from tests.workflow_fixtures import workflow_step
    from workbench.lineage.recorded_inputs import holds_uploaded_file

    root = project(tmp_path)
    stored = client.post("/uploads", data={"project_root": str(root)}, files={"file": (name, (files / name).read_bytes())}).json()
    body = {"mode": "preview", "request_id": "from-upload", "target": {
        "kind": "upload", "filename": name, "upload_sha256": stored["sha256"], "sheet_names": [sheet] if sheet else []},
        "steps": [workflow_step("fit", "model.genesis", {"model_family": "ols", "branches": [
            {"branch_id": "base", "outcome": "wage", "predictors": ["age", "training"]}]})]}
    preview = client.post("/operations/run", params={"project_root": str(root)}, json=body)
    assert preview.status_code == 200, preview.text
    done = client.post("/operations/run", params={"project_root": str(root)}, json={"mode": "confirm", **{
        key: preview.json()[key] for key in ("request_id", "preview_id", "fingerprint")}})
    assert done.status_code == 200 and done.json()["status"] == "completed", done.text
    source = root / "runs" / preview.json()["target"]["run_id"]
    assert holds_uploaded_file(source)
    saved = json.loads((source / "run_inputs.json").read_text())
    (source / "run_inputs.json").write_text(json.dumps({**saved, "upload": {**saved["upload"], "filename": "other.parquet"}}))
    assert not holds_uploaded_file(source)


def test_an_uploaded_parquet_never_stands_in_for_an_internal_snapshot(files, tmp_path):
    from workbench.lineage.recorded_inputs import holds_uploaded_file

    root = project(tmp_path)
    run = root / "runs" / submit(root, files / "study.parquet")
    saved = json.loads((run / "run_inputs.json").read_text())
    assert holds_uploaded_file(run)
    bridge = {"source_run_id": "r", "op_node_id": "stage:cleaned", "source_artifact_id": "cleaned_dataset"}
    for change in ({"dataset_source": bridge}, {"source_lineage": {"dataset_source": bridge}}, {"rerun_from": bridge},
                   {"rerun_reason": "workflow_dataset_model"}, {"rerun_of": "missing"}, {"from_node": "stage:cleaned"},
                   {"upload": {**saved["upload"], "sha256": "0" * 64}}):
        (run / "run_inputs.json").write_text(json.dumps({**saved, **change}))
        assert not holds_uploaded_file(run), change
    (run / "run_inputs.json").unlink()
    assert not holds_uploaded_file(run)


@pytest.mark.parametrize("name,sheet", FORMATS)
def test_an_exported_python_script_reproduces_the_run(files, tmp_path, name, sheet):
    import subprocess
    import sys

    from workbench.script_export.plan import ScriptExportRefusal
    from workbench.services.script_export import export_analysis_script

    root = project(tmp_path)
    run = submit(root, files / name, sheet)
    exported = export_analysis_script(root, run, "model:ols_1", "python", require_native=True)
    [archive] = (root / "runs" / run).rglob(f"*{exported['sha256'][:24]}*.zip")
    bundle = tmp_path / "bundle"
    zipfile.ZipFile(archive).extractall(bundle)
    done = subprocess.run([sys.executable, *map(str, bundle.rglob("*.py"))], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    if sheet:
        with pytest.raises(ScriptExportRefusal, match="Python script"):
            export_analysis_script(root, run, "model:ols_1", "stata", require_native=True)


@pytest.mark.parametrize("name,sheet", FORMATS)
def test_code_and_comparison_evidence_read_the_uploaded_table(files, study, tmp_path, name, sheet):
    from workbench.code_execution import _run_code
    from workbench.data_operations.graph import locate_source
    from workbench.notebook.evidence import InspectionRequest, RunSource, compile_evidence_pack

    root = project(tmp_path)
    run = submit(root, files / name, sheet)
    *_, stored = locate_source(root, run, "stage:raw")
    pack = compile_evidence_pack(root, source=RunSource(run), requests=(InspectionRequest("profile.v1", "run:active", {}),))
    assert pack.records[0].status == "completed", pack.records[0]
    assert pack.records[0].observations["row_count"] == 80
    from types import SimpleNamespace

    outcome = _run_code(stored, SimpleNamespace(code="result = df[['wage', 'region']]"))
    assert outcome.ok, outcome.error
    assert list(outcome.frame["region"]) == list(study["region"])


def test_workbook_and_database_reads_name_the_same_worksheet(tmp_path, files):
    from workbench.notebook.evidence import RunSource, _source_identity

    with pd.ExcelWriter(tmp_path / "two.xlsx") as writer:
        pd.DataFrame({"note": ["a"]}).to_excel(writer, sheet_name="notes", index=False)
        pd.read_csv(files / "study.csv").to_excel(writer, sheet_name="study", index=False)
    root = project(tmp_path)
    for path in (tmp_path / "two.xlsx", files / "study.sqlite"):
        assert _source_identity(root, RunSource(submit(root, path, "study")), ()).sheet_name == "study"


def test_a_run_accepts_every_column_type_the_reader_keeps(client, study, tmp_path):
    from workbench.data_operations.casts import read_verified_table
    from workbench.data_operations.graph import locate_source

    n = len(study)
    path = parquet(
        tmp_path / "wide.parquet", wage=pa.array([decimal.Decimal(str(v)) for v in study["wage"]], pa.decimal128(8, 2)),
        age=pa.array(study["age"], pa.int8()), training=pa.array(study["training"].astype(bool)),
        day=pa.array([dt.date(2024, 1, 1) + dt.timedelta(i) for i in range(n)]), clock=pa.array([dt.time(1, i % 60) for i in range(n)]),
        seen=pa.array([dt.datetime(2024, 1, 1, i % 24) for i in range(n)], pa.timestamp("ns", tz="Asia/Shanghai")),
        maybe=pa.array([None if i % 9 == 0 else i % 2 == 0 for i in range(n)]), region=pa.array(study["region"]).dictionary_encode())
    root = project(tmp_path)
    preview = client.post("/uploads/preview", data={"project_root": str(root)}, files={"file": (path.name, path.read_bytes())})
    assert preview.status_code == 200, preview.text
    run = submit(root, path)
    assert coefficients(root, run)[0] == n
    *_, artifact, stored = locate_source(root, run, "stage:raw")
    pd.testing.assert_frame_equal(read_verified_table(stored, artifact["sha256"])[1], read_upload(path))


@pytest.mark.parametrize("name,sheet", FORMATS)
def test_the_command_line_runs_on_the_uploaded_table(files, tmp_path, name, sheet):
    from typer.testing import CliRunner

    from workbench.cli import app

    root = project(tmp_path)
    done = CliRunner().invoke(app, ["run", str(root), str(files / name), "wage", "--x", "age", "--model-type", "ols",
                                    *(["--sheet-name", sheet] if sheet else [])])
    assert done.exit_code == 0, done.output
    [run] = (root / "runs").iterdir()
    assert coefficients(root, run.name)[0] == 80

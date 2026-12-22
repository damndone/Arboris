"""Two exports of one node at once each publish the bytes they wrote.

2026-11-06 risk review, finding 3 (rechecked at 9e09502e): the staging file was named by node
and format only. With A writing column a, then B writing column b, then A publishing, A
reported column a while its file held column b, and B failed with FileNotFoundError.
The real writer runs unchanged; only the order of its returns is arranged.
"""

from __future__ import annotations

import os
import threading
from concurrent.futures import ThreadPoolExecutor

import pandas as pd
import pytest

from tests.test_data_column_cast import _source_project
from workbench.artifacts import read_json, sha256_file, write_json
from workbench.services import data_export


@pytest.fixture
def project(tmp_path):
    root, run_id, _ = _source_project(tmp_path, pd.DataFrame({"a": range(20), "b": range(100, 120)}))
    (root / "runs" / run_id / "run_inputs.json").write_text("{}")
    return root, run_id


def _exported(root, run_id, result):
    path = root / "runs" / run_id / "exports" / "data" / result["download_url"].rsplit("_", 1)[-1] / result["filename"]
    return path.read_text().splitlines()


def test_interleaved_exports_each_publish_their_own_columns(project, monkeypatch):
    root, run_id = project
    real = data_export.write_prepared
    a_written, b_written = threading.Event(), threading.Event()

    def arranged(prepared, path):
        report = real(prepared, path)
        if list(prepared.data.columns) == ["a"]:
            a_written.set()
            assert b_written.wait(10)  # B writes before A publishes
        else:
            b_written.set()
        return report

    monkeypatch.setattr(data_export, "write_prepared", arranged)

    def export(column):
        return data_export.export_dataset(root, run_id, "stage:source",
                                          {"format": "csv", "columns": [column], "filename": column})

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(export, "a")
        assert a_written.wait(10)
        second = pool.submit(export, "b")
        results = {"a": first.result(timeout=20), "b": second.result(timeout=20)}

    for column, result in results.items():
        assert result["report"]["column_names"] == [column]
        lines = _exported(root, run_id, result)
        assert lines[0] == column and lines[1] == ("0" if column == "a" else "100")
    directory = root / "runs" / run_id / "exports" / "data"
    assert not [path for path in directory.iterdir() if path.name.startswith(".staging")]


def test_the_same_export_twice_at_once_registers_one_artifact(project):
    root, run_id = project
    options = {"format": "csv", "columns": ["a"], "filename": "same"}
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: data_export.export_dataset(root, run_id, "stage:source", options), range(4)))
    assert len({result["artifact_id"] for result in results}) == 1
    index = read_json(root / "runs" / run_id / "artifacts_index.json")
    assert [record["artifact_id"] for record in index["artifacts"]].count(results[0]["artifact_id"]) == 1


def test_a_failed_write_leaves_no_staging_behind(project, monkeypatch):
    root, run_id = project

    def failing(prepared, path):
        path.write_text("half")
        raise OSError("disk full")

    monkeypatch.setattr(data_export, "write_prepared", failing)
    with pytest.raises(OSError):
        data_export.export_dataset(root, run_id, "stage:source", {"format": "csv", "columns": ["a"]})
    directory = root / "runs" / run_id / "exports" / "data"
    assert not [path for path in directory.iterdir() if path.name.startswith(".staging")]


def _published(run, result):
    index = read_json(run / "artifacts_index.json")
    record, = [item for item in index["artifacts"] if item["artifact_id"] == result["artifact_id"]]
    output = run / record["path"]
    return index, record, output, output.with_name(output.name + ".report.json")


@pytest.mark.parametrize("change", ["data", "digest", "report", "missing", "input", "id", "path", "link", "alias"])
def test_existing_export_requires_one_intact_file_receipt_and_source(project, change):
    root, run_id = project
    run = root / "runs" / run_id
    args = root, run_id, "stage:source", "csv"
    index, item, output, report = _published(run, data_export.export_dataset(*args))
    if change in ("data", "digest"):
        output.write_bytes(b"different")
        if change == "digest":
            item["sha256"] = sha256_file(output)
    elif change == "report":
        write_json(report, {**read_json(report), "rows": 999})
    elif change == "missing":
        output.unlink()
    elif change == "input":
        item["inputs"] = ["another-source"]
    elif change in ("id", "path"):
        index["artifacts"].append({**item, **({"artifact_id": "also"} if change == "path" else {})})
    elif change == "link":
        os.link(output, run / "alias")
    else:
        original = output.rename(run / "alias")
        output.symlink_to(original)
    path = run / "artifacts_index.json"
    write_json(path, index)
    before = path.read_bytes()
    with pytest.raises(ValueError, match="export"):
        data_export.export_dataset(*args)
    assert path.read_bytes() == before
    assert change != "missing" or not output.exists()


@pytest.mark.parametrize("part", ["exports", "exports/data"])
def test_staging_never_follows_an_export_directory_alias(project, tmp_path, part):
    root, run_id = project
    directory = root / "runs" / run_id / part
    directory.parent.mkdir(exist_ok=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    directory.symlink_to(outside, target_is_directory=True)
    with pytest.raises(ValueError, match="export"):
        data_export.export_dataset(root, run_id, "stage:source", "csv")
    assert not list(outside.iterdir()), "Refuse aliases before writing any dataset bytes"


def test_equal_output_with_distinct_selections_keeps_each_receipt(project):
    root, run_id = project
    run = root / "runs" / run_id

    def export(columns):
        result = data_export.export_dataset(root, run_id, "stage:source", {"format": "csv", "columns": columns})
        _, item, output, report = _published(run, result)
        assert result["report"] == read_json(report)
        return item["artifact_id"], output.read_bytes()

    first, second = export(None), export(["a", "b"])
    assert first[0] != second[0] and first[1] == second[1]
    assert export(None) == first and export(["a", "b"]) == second


def _other_process(root, run_id, ready, resume):
    from workbench.artifact_index import artifact_index_transaction

    with artifact_index_transaction(root / "runs" / run_id) as index:
        ready.set()
        assert resume.wait(30)
        index["artifacts"][-1]["inputs"] = ["changed-during-another-write"]


def test_reuse_checks_the_committed_index_after_another_process(project, monkeypatch):
    import fcntl
    import multiprocessing

    root, run_id = project
    args = root, run_id, "stage:source", "csv"
    data_export.export_dataset(*args)
    context = multiprocessing.get_context("spawn")
    ready, resume = context.Event(), context.Event()
    process = context.Process(target=_other_process, args=(root, run_id, ready, resume))
    lock = fcntl.flock

    def release_writer(fd, mode):
        if mode == fcntl.LOCK_EX and os.path.samestat(os.fstat(fd), (root / "runs" / run_id).stat()):
            resume.set()
        return lock(fd, mode)

    process.start()
    try:
        assert ready.wait(30)
        monkeypatch.setattr(fcntl, "flock", release_writer)
        with pytest.raises(ValueError, match="export"):
            data_export.export_dataset(*args)
        assert resume.is_set(), "Serialize artifact lookup and publication across processes"
    finally:
        resume.set()
        process.join(timeout=35)
        assert process.exitcode == 0


def test_never_publish_a_replaced_staging_file(project, monkeypatch):
    root, run_id = project
    original = data_export.write_prepared

    def replaced(prepared, path):
        report = original(prepared, path)
        path.unlink()
        path.symlink_to(root / "runs" / run_id / "data.csv")
        return report

    monkeypatch.setattr(data_export, "write_prepared", replaced)
    with pytest.raises(ValueError, match="export"):
        data_export.export_dataset(root, run_id, "stage:source", "csv")


def test_retry_after_interrupted_index_commit_checks_the_staged_pair(project, monkeypatch):
    root, run_id = project
    args = root, run_id, "stage:source", "csv"
    rename = os.rename

    def interrupted(src, dst, **kwargs):
        if dst == "artifacts_index.json":
            raise OSError("disk full")
        return rename(src, dst, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(os, "rename", interrupted)
        with pytest.raises(OSError, match="disk full"):
            data_export.export_dataset(*args)
    run = root / "runs" / run_id
    result = data_export.export_dataset(*args)
    _, item, output, report = _published(run, result)
    assert item["sha256"] == sha256_file(output) and read_json(report) == result["report"]
    assert not list(run.glob(".artifacts-index-*.tmp"))


@pytest.mark.parametrize("legacy", [False, True])
def test_filter_key_order_preserves_the_first_export(project, legacy):
    root, run = project
    args = root, run, "stage:source"
    where = {"column": "a", "op": "ge", "value": 1}
    options = {"format": "csv", "filters": [where]}
    first = data_export.export_dataset(*args, options)
    owner = root / "runs" / run
    index, item, _, _ = _published(owner, first)
    if legacy:
        item.pop("report_sha256")
        write_json(owner / "artifacts_index.json", index)
    options["filters"] = [dict(reversed(where.items()))]
    assert data_export.export_dataset(*args, options) == first


def test_a_csv_column_starting_like_an_spss_header_keeps_its_full_identity(tmp_path):
    column = "$FL2" + "a" * 100
    root, run, _ = _source_project(tmp_path, pd.DataFrame({column: [1, 2, 3]}))
    (root / "runs" / run / "run_inputs.json").write_text("{}")
    result = data_export.export_dataset(root, run, "stage:source", "csv")
    _, item, output, _ = _published(root / "runs" / run, result)
    assert item["artifact_id"] == "data_export_csv_" + sha256_file(output)[:16]

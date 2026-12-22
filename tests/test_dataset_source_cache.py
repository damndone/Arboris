"""Paging a verified dataset decodes it once; a changed file is still caught; memory stays bounded.

2026-11-06 risk review, finding 6: every page resolved the cast context, which hashed and decoded
the whole table and dropped it, before the page cache was consulted: three 5-row pages of a 20-row
CSV cost four full decodes, and the page cache kept up to eight whole tables regardless of size.
"""
from __future__ import annotations

import json
import os
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from threading import Barrier, Event

import pandas as pd
import pytest

from tests.test_data_column_cast import _source_project
from workbench.artifacts import sha256_file
from workbench.data_operations import casts, source_cache
from workbench.data_operations.specs import DataColumnCastValidationError
from workbench.services import dataset_view
from workbench.statistical_exploration import resolve_statistical_source


@pytest.fixture
def project(tmp_path):
    source_cache.clear()
    root, run_id, _ = _source_project(tmp_path, pd.DataFrame({"a": range(20), "b": range(100, 120)}))
    yield root, run_id
    source_cache.clear()


@pytest.fixture
def decodes(monkeypatch):
    calls = []
    original = casts._read_frame

    def counted(path, *args, **kwargs):
        calls.append(path)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(casts, "_read_frame", counted)
    return calls


def _statistical_table(root, run_id):
    return resolve_statistical_source(
        root, source_run_id=run_id, source_node_id="stage:source", source_artifact_id="source_data",
    )


def _source_file(root, run_id):
    context, _ = dataset_view.load_dataset(root, run_id, "stage:source")
    return root / "runs" / run_id / context["source_artifact_path"]


def test_paging_decodes_the_table_once(project, decodes):
    root, run_id = project
    pages = [dataset_view.dataset_page(root, run_id, "stage:source", offset=offset, limit=5) for offset in (0, 5, 10)]
    assert [page["rows"][0]["a"] for page in pages] == [0, 5, 10]
    assert len(decodes) == 1


def test_a_changed_source_is_refused_even_with_size_and_mtime_restored(project):
    root, run_id = project
    path = _source_file(root, run_id)
    original = path.read_bytes()
    stat = path.stat()
    changed = original.replace(b"100", b"999", 1)
    assert len(changed) == len(original)
    path.write_bytes(changed)
    os.utime(path, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    with pytest.raises(DataColumnCastValidationError, match="fingerprint changed"):
        dataset_view.dataset_page(root, run_id, "stage:source", offset=0, limit=5)


@pytest.mark.parametrize("resolver", ["paging", "statistical"])
@pytest.mark.parametrize("replace", [True, False], ids=["replacement", "in-place"])
def test_source_change_during_decode_never_publishes_a_frame(project, monkeypatch, replace, resolver):
    root, run_id = project
    path = _source_file(root, run_id)
    original = path.read_bytes()
    changed = original.replace(b"100", b"999", 1)
    source_cache.clear()
    read_frame = casts._read_frame

    def load_source():
        if resolver == "statistical":
            return _statistical_table(root, run_id)
        return dataset_view.load_dataset(root, run_id, "stage:source")

    def change_then_read(source_path, *args, **kwargs):
        if replace:
            replacement = path.with_suffix(".replacement")
            replacement.write_bytes(changed)
            replacement.replace(path)
        else:
            path.write_bytes(changed)
        return read_frame(source_path, *args, **kwargs)

    with monkeypatch.context() as during_decode:
        during_decode.setattr(casts, "_read_frame", change_then_read)
        with pytest.raises(DataColumnCastValidationError, match="fingerprint changed"):
            load_source()
    assert source_cache.cached_bytes() == 0

    with pytest.raises(DataColumnCastValidationError, match="fingerprint changed"):
        load_source()
    path.write_bytes(original)
    context, frame = load_source()
    assert frame.loc[0, "b"] == 100
    assert context["source_sha256"] == sha256_file(path)
    if resolver == "statistical":
        assert source_cache.cached_bytes() == 0


def test_compilation_shares_metadata_only_while_unchanged_and_isolates_graph_nodes(project):
    from unittest.mock import patch
    from workbench.graph_store import GraphStore
    from workbench.research_contracts import workflow_compilation

    root, run = project
    directory = root / "runs" / run
    sidecar = directory / "data.schema.json"
    sidecar.write_bytes(b"{}")
    with (patch.object(GraphStore, "read", autospec=True, side_effect=GraphStore.read) as read,
          patch.object(source_cache, "open_source", wraps=source_cache.open_source) as opened):
        with workflow_compilation():
            inherited = copy_context()
            source_cache.dataset_graph(directory).nodes.clear()
            assert "stage:source" in source_cache.dataset_graph(directory).nodes
            digest, _ = source_cache.schema_snapshot(sidecar)
            assert source_cache.schema_snapshot(sidecar, include_bytes=True) == (digest, b"{}")
            assert read.call_count == opened.call_count == 1
            sidecar.write_bytes(b"[]")
            graph = directory / "graph.json"
            graph.write_bytes(graph.read_bytes() + b" ")
            assert source_cache.schema_snapshot(sidecar)[0] != digest
            assert "stage:source" in source_cache.dataset_graph(directory).nodes
            assert read.call_count == opened.call_count == 2
        inherited.run(source_cache.dataset_graph, directory)
        inherited.run(source_cache.schema_snapshot, sidecar)
        assert read.call_count == opened.call_count == 3


def test_cached_paging_reloads_a_changed_dtype_sidecar(project):
    root, run_id = project
    path = _source_file(root, run_id)
    assert dataset_view.dataset_page(root, run_id, "stage:source")["rows"][0]["b"] == 100

    path.with_suffix(".schema.json").write_text(json.dumps({"dtypes": {"b": "string"}}))
    assert dataset_view.dataset_page(root, run_id, "stage:source")["rows"][0]["b"] == "100"


@pytest.mark.parametrize("fmt", ["csv", "xlsx"])
@pytest.mark.parametrize("dtype", ["str", "string"])
def test_preserve_declared_text_before_inference_on_every_cache_path(tmp_path, decodes, fmt, dtype):
    from workbench.data_operations.frames import write_frame_artifact

    values = ["0001", "1", "1e3", "+2", None]
    frame = pd.DataFrame({"group": pd.Series(values, dtype=dtype), "value": [0.5, 1.25, 3.5, 4.25, 8.0]})
    path = tmp_path / f"source.{fmt}"
    write_frame_artifact(path, frame, fmt)
    digest = sha256_file(path)
    for cached in (False, True, True):
        actual, table = casts.read_verified_table(path, digest, cached=cached)
        assert actual == digest
        pd.testing.assert_frame_equal(table, frame, check_exact=True)
    assert decodes == [path, path], "Reuse the verified page while preserving text and missing values"
    write_frame_artifact(path, frame, fmt)
    assert sha256_file(path) == digest


def test_schema_change_restores_distinct_identifiers_after_cached_numeric_inference(tmp_path, decodes):
    root, run, _ = _source_project(tmp_path, pd.DataFrame({"id": ["001", "1"], "amount": [1.25, 3.5]}))
    path = root / "runs" / run / "data.csv"

    def ids():
        return [row["id"] for row in dataset_view.dataset_page(root, run, "stage:source")["rows"]]

    assert ids() == [1, 1]
    path.with_suffix(".schema.json").write_text(json.dumps({"dtypes": {"id": "string"}}))
    assert ids() == ids() == ["001", "1"], "Apply the new schema before inferring raw numbers on the next page"
    assert decodes == [path, path]
    with source_cache.workflow_source_scope():
        _, frame = _statistical_table(root, run)
        assert frame["id"].tolist() == ids()
        assert frame.groupby("id").amount.sum().to_dict() == {"001": 1.25, "1": 3.5}


def test_a_caller_changing_its_frame_leaves_the_cached_frame_alone(project):
    root, run_id = project
    _, first = dataset_view.load_dataset(root, run_id, "stage:source")
    first.loc[0, "a"] = -1
    first["new"] = 1
    _, second = dataset_view.load_dataset(root, run_id, "stage:source")
    assert second.loc[0, "a"] == 0 and "new" not in second.columns


def test_cached_frames_stay_within_the_byte_budget(project, decodes, monkeypatch):
    root, run_id = project
    monkeypatch.setattr(source_cache, "MAX_CACHED_BYTES", 1)
    dataset_view.dataset_page(root, run_id, "stage:source", offset=0, limit=5)
    dataset_view.dataset_page(root, run_id, "stage:source", offset=5, limit=5)
    assert source_cache.cached_bytes() == 0 and len(decodes) == 2


def test_exports_and_previews_keep_nothing_between_requests(project):
    from workbench.services import data_export

    root, run_id = project
    (root / "runs" / run_id / "run_inputs.json").write_text("{}")
    data_export.preview_export(root, run_id, "stage:source", "csv")
    assert source_cache.cached_bytes() == 0


def test_confirmed_sources_recheck_data_and_types_and_release_at_exit(project, decodes):
    root, run_id = project
    path = _source_file(root, run_id)
    decodes.clear()

    def load():
        return _statistical_table(root, run_id)[1]

    with source_cache.workflow_source_scope():
        first = load()
        first.loc[0, "a"] = -9
        assert load().loc[0, "a"] == 0
        shareable = int(pd.__version__.split(".")[0]) >= 3 or pd.options.mode.copy_on_write is True
        assert len(decodes) == (1 if shareable else 2)
        path.with_suffix(".schema.json").write_text(json.dumps({"dtypes": {"b": "string"}}))
        assert load().loc[0, "b"] == "100"
    before = len(decodes)
    with source_cache.workflow_source_scope():
        load()
        assert len(decodes) == before + 1
        previous = path.stat()
        path.write_bytes(path.read_bytes().replace(b"100", b"900", 1))
        os.utime(path, ns=(previous.st_atime_ns, previous.st_mtime_ns))
        with pytest.raises(DataColumnCastValidationError, match="fingerprint changed"):
            load()


def test_confirmed_source_slot_obeys_budget(project, decodes, monkeypatch):
    root, run_id = project
    monkeypatch.setattr(source_cache, "MAX_CACHED_BYTES", 1)
    with source_cache.workflow_source_scope():
        for _ in range(2):
            _statistical_table(root, run_id)
    assert len(decodes) == 2 and source_cache.cached_bytes() == 0



def test_pages_and_running_confirmations_share_one_frame_budget(project, decodes, monkeypatch):
    root, run = project
    path = _source_file(root, run)
    frame_bytes = source_cache.cached_bytes()
    assert frame_bytes > 0
    monkeypatch.setattr(source_cache, "MAX_CACHED_BYTES", 2 * frame_bytes)
    with source_cache.workflow_source_scope():
        first = casts.read_verified_table(path, None)[1]
        assert source_cache.cached_bytes() == 2 * frame_bytes, "Account for private confirmations as well as pages"
        with source_cache.workflow_source_scope():
            second = casts.read_verified_table(path, None)[1]
            second.iloc[0, 0] = -99
            assert first.iloc[0, 0] == 0 and source_cache.cached_bytes() == 2 * frame_bytes
        assert source_cache.cached_bytes() == frame_bytes
        assert casts.read_verified_table(path, None)[1].iloc[0, 0] == 0
    assert not source_cache.cached_bytes(), "Release the last private frame and evict the oldest page first"
    assert len(decodes) == 3


@pytest.mark.parametrize("cached, close", [(True, False), (False, False), (False, True)])
def test_late_read_cannot_repopulate_a_cleared_or_closed_scope(project, cached, close):
    root, run = project
    path = root / "runs" / run / "data.csv"
    started, release = Event(), Event()
    reads = []

    def decode(stream):
        reads.append(1)
        started.set()
        assert release.wait(10)
        return pd.read_csv(stream)

    def load():
        return source_cache.load_verified_frame(path, path.with_suffix(".schema.json"), None, decode, cached=cached)[1]

    with ThreadPoolExecutor(max_workers=1) as pool:
        try:
            with source_cache.workflow_source_scope():
                context = copy_context()
                pending = pool.submit(context.run, load)
                assert started.wait(10)
                if not close:
                    source_cache.clear()
                    release.set()
                    assert pending.result(10).iloc[0, 0] == 0
                    assert source_cache.cached_bytes() == 0, "Reject late cache writes after clear"
                    assert context.run(load).iloc[0, 0] == 0
        finally:
            release.set()
        if close:
            assert pending.result(10).iloc[0, 0] == 0
            assert context.run(load).iloc[0, 0] == 0
    assert len(reads) == 2, "Invalidate copied workflow slots when the parent leaves or clears the cache"


def test_simultaneous_pages_decode_one_private_copy_per_verified_source(project):
    root, run = project
    path = root / "runs" / run / "data.csv"
    ready = Barrier(4)
    reads = []

    def decode(stream):
        reads.append(1)
        return pd.read_csv(stream)

    def load():
        ready.wait(timeout=10)
        return source_cache.load_verified_frame(path, path.with_suffix(".schema.json"), None, decode, cached=True)[1]

    with ThreadPoolExecutor(max_workers=4) as pool:
        frames = [work.result(timeout=10) for work in [pool.submit(load) for _ in range(4)]]
    frames[0].iloc[0, 0] = -7
    assert all(frame.iloc[0, 0] == 0 for frame in frames[1:])
    assert len(reads) == 1, "Serialize misses for one page source without locking other datasets"


def test_unrelated_pages_can_decode_concurrently(tmp_path):
    ready = Barrier(2)

    def decode(stream):
        ready.wait(timeout=10)
        return pd.read_csv(stream)

    def page(value):
        path = tmp_path / f"data-{value}.csv"
        path.write_text(f"n\n{value}\n")
        return source_cache.load_verified_frame(path, path.with_suffix(".schema.json"), None, decode, cached=True)[1]

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            assert [frame.iloc[0, 0] for frame in pool.map(page, [1, 2])] == [1, 2]
    finally:
        source_cache.clear()


def test_disable_frame_sharing_when_writes_can_mutate_a_view(project, decodes, monkeypatch):
    root, run = project
    monkeypatch.setattr(source_cache, "_copy_on_write", lambda: False)
    first = dataset_view.load_dataset(root, run, "stage:source")[1]
    first.loc[0, "a"] = -7
    second = dataset_view.load_dataset(root, run, "stage:source")[1]
    assert second.loc[0, "a"] == 0 and len(decodes) == 2 and source_cache.cached_bytes() == 0


@pytest.mark.parametrize("sidecar", [False, True])
def test_verified_read_rejects_a_link_even_after_resolution(project, sidecar):
    root, run = project
    path = root / "runs" / run / "data.csv"
    leaf = path.with_suffix(".schema.json") if sidecar else path
    if sidecar:
        leaf.write_text("{}")
    target = leaf.rename(leaf.with_suffix(".old"))
    leaf.symlink_to(target)
    with pytest.raises(DataColumnCastValidationError, match="fingerprint changed"):
        casts.read_verified_table(path, None, cached=True)
    assert source_cache.cached_bytes() == 0

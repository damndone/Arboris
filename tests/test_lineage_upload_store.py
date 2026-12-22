from pathlib import Path

import pytest

from workbench.lineage.upload_store import (
    UploadBlobMissing,
    UploadHashMismatch,
    resolve_upload,
    store_upload_bytes,
    verify_upload,
)


def test_store_returns_sha256_and_writes_blob(tmp_path: Path):
    sha = store_upload_bytes(tmp_path, b"col\n1\n2\n", filename="d.csv")
    blob = tmp_path / "data" / "uploads" / sha
    assert blob.is_file()
    assert blob.read_bytes() == b"col\n1\n2\n"
    assert len(sha) == 64  # hex sha256


def test_store_is_content_addressed_idempotent(tmp_path: Path):
    a = store_upload_bytes(tmp_path, b"same", filename="a.csv")
    b = store_upload_bytes(tmp_path, b"same", filename="b.csv")
    assert a == b  # same content -> same key, stored once


def test_resolve_returns_path(tmp_path: Path):
    sha = store_upload_bytes(tmp_path, b"x", filename="x.csv")
    assert resolve_upload(tmp_path, sha).read_bytes() == b"x"


def test_resolve_missing_blob_raises(tmp_path: Path):
    with pytest.raises(UploadBlobMissing):
        resolve_upload(tmp_path, "0" * 64)


def test_verify_detects_corruption(tmp_path: Path):
    sha = store_upload_bytes(tmp_path, b"original", filename="x.csv")
    (tmp_path / "data" / "uploads" / sha).write_bytes(b"tampered")
    with pytest.raises(UploadHashMismatch):
        verify_upload(tmp_path, sha)


def test_verified_source_is_independent_and_never_publishes_a_stale_copy(tmp_path):
    from workbench.lineage.upload_store import sha256_bytes, store_verified_source

    path = tmp_path / "source.csv"
    contents = b"g,x\r\n1,3.0\r\n"
    path.write_bytes(contents)
    digest = sha256_bytes(contents)
    with pytest.raises(UploadHashMismatch):
        store_verified_source(tmp_path, path, expected_sha256="0" * 64)
    assert not list((tmp_path / "data/uploads").iterdir())
    assert store_verified_source(tmp_path, path, expected_sha256=digest) == digest
    path.write_bytes(b"changed")
    blob = verify_upload(tmp_path, digest)
    assert blob.read_bytes() == contents and not path.samefile(blob)
    blob.write_bytes(b"corrupt")
    with pytest.raises(UploadHashMismatch):
        store_verified_source(tmp_path, path, expected_sha256=digest)
    assert blob.read_bytes() == b"corrupt"


def test_streamed_csv_and_uploads_converge_on_the_same_blob(tmp_path):
    import pandas as pd
    from concurrent.futures import ThreadPoolExecutor
    from workbench.lineage.upload_store import store_upload_csv

    frame = pd.DataFrame({"name": ["a,b", 'line\n"two"', "é"], "x": [None, -0.0, 1.2]})
    contents = frame.to_csv(index=False).encode()
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(store_upload_csv, tmp_path, frame)
        second = pool.submit(store_upload_bytes, tmp_path, contents, filename="data.csv")
        digest = first.result()
        assert second.result() == digest
    blob = verify_upload(tmp_path, digest)
    assert list(blob.parent.iterdir()) == [blob] and blob.read_bytes() == contents


@pytest.mark.parametrize("fallback", [True, False])
def test_store_file_uses_independent_private_snapshot_without_full_read(tmp_path, monkeypatch, fallback):
    from workbench.lineage import upload_store

    source = tmp_path / "in.csv"
    source.write_bytes(b"key\n2\n")
    source.chmod(0o644)
    if fallback:
        monkeypatch.setattr(upload_store, "clone_private_file", lambda *args: False)
    with monkeypatch.context() as guard:
        guard.setattr(Path, "read_bytes", lambda path: pytest.fail("Stream or clone the upload"))
        digest = upload_store.store_upload_file(tmp_path, source)
        blob = verify_upload(tmp_path, digest)
    assert not source.samefile(blob)
    assert blob.stat().st_mode & 0o777 == 0o600
    assert source.stat().st_mode & 0o777 == 0o644
    source.write_bytes(b"changed")
    assert blob.read_bytes() == b"key\n2\n"
    with pytest.raises(UploadHashMismatch):
        verify_upload(tmp_path, "../../in.csv")


@pytest.mark.parametrize("link", ["data", "data/uploads"])
def test_reject_redirected_upload_store(tmp_path, link):
    outside = tmp_path / "other"
    outside.mkdir()
    redirected = tmp_path / "project" / link
    redirected.parent.mkdir(parents=True)
    redirected.symlink_to(outside, target_is_directory=True)
    with pytest.raises(UploadHashMismatch):
        store_upload_bytes(tmp_path / "project", b"sample", filename="data.csv")
    assert not list(outside.iterdir())


@pytest.mark.parametrize("offset", [0, 65530, 65537])
def test_inspection_only_notebook_also_keeps_the_upload(tmp_path, offset):
    from workbench.lineage.upload_store import delete_upload_if_unreferenced

    sha = store_upload_bytes(tmp_path, b"selected", filename="study.csv")
    notebook = tmp_path / "notebooks" / "sample" / "notebook.jsonl"
    notebook.parent.mkdir(parents=True)
    notebook.write_text(" " * offset + '{"upload_sha256":"' + sha + '"}')
    assert not delete_upload_if_unreferenced(tmp_path, sha)
    assert verify_upload(tmp_path, sha).is_file()

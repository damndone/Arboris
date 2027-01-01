"""Evidence repacked into the archive store keeps every byte, and an original goes only after the check."""
from __future__ import annotations

from importlib import util
import hashlib
import json
import os
from pathlib import Path

import pytest

spec = util.spec_from_file_location("archive_store", Path(__file__).parents[1] / "scripts/archive_store.py")
store = util.module_from_spec(spec)
spec.loader.exec_module(store)


def _tree(root: Path) -> dict[str, str]:
    found = {}
    for path in sorted(root.rglob("*")):
        name = path.relative_to(root).as_posix()
        if path.is_symlink():
            found[name] = "->" + os.readlink(path)
        elif path.is_file():
            found[name] = hashlib.sha256(path.read_bytes()).hexdigest() + f":{oct(path.stat().st_mode & 0o777)}"
        else:
            found[name] = "dir"
    return found


@pytest.fixture
def evidence(tmp_path):
    local = tmp_path / "local"
    folder = local / "replay-check" / "old"
    (folder / "a" / "b").mkdir(parents=True)
    (folder / "empty").mkdir()
    (folder / "a" / "b" / "record.json").write_text(json.dumps({"x": list(range(1000))}))
    (folder / "a" / "big.bin").write_bytes(os.urandom(3 << 20))
    (folder / "run.log").write_text("ran 1.3s\n")
    os.chmod(folder / "run.log", 0o600)
    os.symlink("a/b/record.json", folder / "link")
    os.symlink("a", folder / "dirlink")
    os.link(folder / "a" / "big.bin", folder / "hardlink.bin")
    return local, folder


def test_pack_verify_remove_and_restore_round_trip_every_member(evidence, tmp_path):
    local, folder = evidence
    before = _tree(folder)
    assert store.main(["--local", str(local), "pack", str(folder), "--remove-originals"]) == 0
    assert not folder.exists()
    [manifest] = (local / "archive-store").glob("*.manifest.json")
    sha = manifest.name.split(".")[0]
    assert store.main(["--local", str(local), "verify", sha]) == 0
    journal = [json.loads(line) for line in (local / "archive-store/JOURNAL.jsonl").read_text().splitlines()]
    assert journal[0]["removed"] == "replay-check/old" and journal[0]["files"] == 4
    restored = tmp_path / "restored"
    store.main(["--local", str(local), "restore", sha, str(restored)])
    assert _tree(restored) == before


def test_an_original_that_changed_after_packing_is_kept(evidence):
    local, folder = evidence
    manifest = store.pack(folder, local)
    (folder / "run.log").write_text("edited later\n")
    with pytest.raises(SystemExit, match="kept"):
        store.remove_original(folder, manifest, local)
    assert folder.exists()


def test_a_corrupted_archive_fails_verification_and_restores_nothing(evidence, tmp_path):
    local, folder = evidence
    manifest = store.pack(folder, local)
    path = local / "archive-store" / manifest["archive"]
    data = bytearray(path.read_bytes())
    data[len(data) // 2] ^= 0xFF
    path.write_bytes(bytes(data))
    assert store.verify(manifest["sha256"], local)
    with pytest.raises(SystemExit):
        store.restore(manifest["sha256"], tmp_path / "out", local)
    assert folder.exists() and not (tmp_path / "out").exists()


def test_a_manifest_entry_missing_from_the_archive_is_reported(evidence):
    local, folder = evidence
    manifest = store.pack(folder, local)
    path = local / "archive-store" / f"{manifest['sha256']}.manifest.json"
    data = json.loads(path.read_text())
    data["members"].append({"name": "ghost.txt", "kind": "file", "size": 1, "sha256": "0" * 64})
    path.write_text(json.dumps(data))
    assert store.verify(manifest["sha256"], local) == ["ghost.txt: missing from the archive"]


@pytest.mark.parametrize("target", ["outside", "store", "local"])
def test_only_folders_inside_local_and_outside_the_store_are_packed(evidence, tmp_path, target):
    local, _ = evidence
    (local / "archive-store").mkdir(exist_ok=True)
    (tmp_path / "outside").mkdir()
    folder = {"outside": tmp_path / "outside", "store": local / "archive-store", "local": local}[target]
    with pytest.raises(SystemExit, match="refusing"):
        store.pack(folder, local)


def test_retirement_rechecks_bytes_even_when_size_and_timestamp_match(evidence):
    local, folder = evidence
    manifest = store.pack(folder, local)
    path = folder / "run.log"
    old = path.stat()
    path.write_bytes(b"x" * old.st_size)
    os.utime(path, ns=(old.st_atime_ns, old.st_mtime_ns))
    with pytest.raises(SystemExit, match="kept"):
        store.remove_original(folder, manifest, local)
    assert path.exists()
    with pytest.raises(SystemExit, match="empty"):
        store.restore(manifest["sha256"], folder, local)

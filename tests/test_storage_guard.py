"""scripts/storage_guard.py: the 2026-12-03 storage rules fail loudly and say the fix."""
from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import os
import tarfile
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location("storage_guard", Path(__file__).resolve().parents[1] / "scripts" / "storage_guard.py")
guard = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(guard)

INPUT = os.urandom(6 << 20)


def write_input(local: Path) -> None:
    (local / "perf-inputs" / "ols").mkdir(parents=True)
    (local / "perf-inputs" / "ols" / "ols.csv").write_bytes(INPUT)


def write_archive(path: Path, members: dict[str, bytes]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(path, "w:gz", compresslevel=1) as tf:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))


def run(tmp_path: Path, capsys, **kw) -> tuple[int, str]:
    code = guard.run(tmp_path, kw.get("estimate_gb", 0.0), kw.get("fix_clones", False))
    return code, capsys.readouterr().out


def test_clean_tree_passes(tmp_path, capsys):
    write_input(tmp_path / "local")
    code, out = run(tmp_path, capsys)
    assert code == 0, out
    assert "STORAGE_GUARD local=" in out


def test_second_archive_of_a_family_fails(tmp_path, capsys):
    local = tmp_path / "local"
    for run_dir in ("a", "b"):
        write_archive(local / run_dir / "representatives" / "v1.9.2-ols.tar.gz", {"result.json": os.urandom(3 << 20)})
    code, out = run(tmp_path, capsys)
    assert code == 1
    assert "[one-rep] 2 archives named v1.9.2-ols.tar.gz" in out and "keep one per family" in out


@pytest.mark.parametrize("store", ["archive-store", "archive"])
def test_archive_store_is_not_counted_as_a_representative(tmp_path, capsys, store):
    local = tmp_path / "local"
    write_archive(local / "a" / "v1.9.2-ols.tar.gz", {"x": os.urandom(3 << 20)})
    write_archive(local / store / "old" / "v1.9.2-ols.tar.gz", {"x": os.urandom(3 << 20)})
    code, out = run(tmp_path, capsys)
    assert "[one-rep]" not in out, out


def test_archive_packing_a_registered_input_fails(tmp_path, capsys):
    local = tmp_path / "local"
    write_input(local)
    write_archive(local / "run" / "v1.9.2-ols.tar.gz", {"raw_snapshot/ols.csv": INPUT, "result.json": b"{}"})
    code, out = run(tmp_path, capsys)
    assert code == 1
    assert "[no-inputs]" in out and "raw_snapshot/ols.csv" in out and "SHA-256" in out


def test_archives_before_the_rule_date_are_not_rescanned_for_inputs(tmp_path, capsys):
    local = tmp_path / "local"
    write_input(local)
    old = local / "run" / "v1.9.1-ols.tar.gz"
    write_archive(old, {"raw_snapshot/ols.csv": INPUT})
    os.utime(old, (guard.RULE_DATE - 86400, guard.RULE_DATE - 86400))
    code, out = run(tmp_path, capsys)
    assert "[no-inputs]" not in out, out


def test_uncloned_duplicates_fail_and_fix_clones_resolves_them(tmp_path, capsys):
    local = tmp_path / "local"
    data = os.urandom(6 << 20)
    for name in ("one", "two"):
        (local / name).mkdir(parents=True)
        (local / name / "copy.csv").write_bytes(data)
    code, out = run(tmp_path, capsys)
    assert code == 1 and "[dup]" in out and "--fix-clones" in out

    code, out = run(tmp_path, capsys, fix_clones=True)
    assert "[dup]" not in out, out
    digest = hashlib.sha256(data).hexdigest()
    assert all(hashlib.sha256((local / n / "copy.csv").read_bytes()).hexdigest() == digest for n in ("one", "two"))
    journal = next(local.glob("clone-dedup-*.jsonl"))
    assert json.loads(journal.read_text().splitlines()[0])["sha256"] == digest
    code, out = run(tmp_path, capsys)
    assert "[dup]" not in out, out


def test_budget_and_estimate(tmp_path, capsys):
    local = tmp_path / "local"
    local.mkdir()
    (local / "STORAGE_BUDGET.json").write_text(json.dumps({"budget_gb": 1, "approved_by": "user", "date": "2026-12-03"}))
    code, out = run(tmp_path, capsys, estimate_gb=2)
    assert code == 1
    assert "[budget]" in out and "user's written approval" in out


def test_free_space_floor(tmp_path, capsys, monkeypatch):
    (tmp_path / "local").mkdir()
    monkeypatch.setattr(guard.shutil, "disk_usage", lambda p: type("U", (), {"free": 6 * guard.GB})())
    code, out = run(tmp_path, capsys, estimate_gb=2)
    assert code == 1
    assert "[free-space]" in out and "never lower the floor" in out


def test_missing_local_is_fine(tmp_path, capsys):
    code, out = run(tmp_path, capsys)
    assert code == 0 and "does not exist" in out

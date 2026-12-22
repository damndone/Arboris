"""scripts/storage_guard.py: the 2026-12-03 storage rules fail loudly and say the fix."""
from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import os
import subprocess
import sys
import tarfile
import zipfile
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
    if sys.platform != "darwin":
        return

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


@pytest.mark.parametrize("free_gb,estimate_gb,reason", [(100, 11, "budget"), (6, 2, "free-space")])
def test_first_round_checks_storage_before_local_exists(tmp_path, capsys, monkeypatch, free_gb, estimate_gb, reason):
    monkeypatch.setattr(guard.shutil, "disk_usage", lambda p: type("U", (), {"free": free_gb * guard.GB})())
    code, out = run(tmp_path, capsys, estimate_gb=estimate_gb)
    assert code == 1 and f"FAIL [{reason}]" in out
    assert not (tmp_path / "local").exists()


@pytest.mark.parametrize("estimate", ["-1", "nan", "inf"])
def test_invalid_estimate_is_rejected(tmp_path, estimate):
    with pytest.raises(SystemExit) as exc:
        guard.main(["--checkout", str(tmp_path), "--estimate-gb", estimate])
    assert exc.value.code == 2


def test_canonical_launcher_checks_legacy_checkout_before_start(tmp_path, monkeypatch):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    monkeypatch.setattr(guard.shutil, "disk_usage", lambda p: type("U", (), {"free": 100 * guard.GB})())

    command = [sys.executable, "-c", "from pathlib import Path; Path('started').write_text('legacy')"]
    args = ["--checkout", str(tmp_path)]
    assert guard.main([*args, "--estimate-gb", "11", "--run", *command]) == 1
    assert not (tmp_path / "started").exists()
    nested = tmp_path / "nested"
    nested.mkdir()
    with pytest.raises(SystemExit) as exc:
        guard.main(["--checkout", str(nested), "--estimate-gb", "1", "--run", *command])
    assert exc.value.code == 2
    assert not (nested / "started").exists()
    assert guard.main([*args, "--estimate-gb", "1", "--run", *command]) == 0
    assert (tmp_path / "started").read_text() == "legacy"


def test_launcher_requires_positive_estimate(tmp_path):
    with pytest.raises(SystemExit) as exc:
        guard.main(["--checkout", str(tmp_path), "--run", sys.executable])
    assert exc.value.code == 2


def test_launcher_checks_storage_after_child_exits(tmp_path, capsys, monkeypatch):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    free_gb = iter([100, 4])
    monkeypatch.setattr(guard.shutil, "disk_usage", lambda p: type("U", (), {"free": next(free_gb) * guard.GB})())
    assert guard.main(["--checkout", str(tmp_path), "--estimate-gb", "1",
                       "--run", sys.executable, "-c", "pass"]) == 1
    assert "FAIL [free-space]" in capsys.readouterr().out


@pytest.mark.parametrize(("script", "flags"), [
    ("agent_eval_run.py", []),
    ("perf_1m.py", []),
    ("perf_agent_turn_ab.py", ["--provider", "tape.jsonl", "--a", "a=base", "--b", "b=next",
                              "--task", "case=case"]),
])
def test_main_round_commands_refuse_to_start_without_estimate(tmp_path, script, flags):
    command = Path(SPEC.origin).with_name(script)
    env = os.environ.copy()
    env.pop(guard.ESTIMATE_ENV, None)
    result = subprocess.run([sys.executable, str(command), "--out", str(tmp_path / "out"), *flags],
                            cwd=command.parents[1], env=env, capture_output=True, text=True, check=False)
    assert result.returncode == 2, result.stderr
    assert "starting a round requires a positive --estimate-gb" in result.stderr
    assert not (tmp_path / "out").exists()


def test_concurrent_guards_save_the_cache_without_colliding(tmp_path):
    """Parallel evaluation lanes each start a guard; one guard's rename must not take another's temp file."""
    from concurrent.futures import ThreadPoolExecutor
    path = tmp_path / ".storage-guard-cache.json"
    caches = [guard.Cache(path) for _ in range(8)]
    for index, cache in enumerate(caches):
        cache.data = {"lane": index}
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda cache: [cache.save() for _ in range(50)], caches))
    assert json.loads(path.read_text())["lane"] in range(8)
    assert sorted(p.name for p in tmp_path.iterdir()) == [path.name]


def test_small_replay_uploads_are_counted_by_allocation_and_verified(tmp_path, capsys, monkeypatch):
    data = b"same small registered input"
    name = hashlib.sha256(data).hexdigest()
    paths = []
    for task in ("first", "second"):
        root = tmp_path / "local/agent-eval" / task
        path = root / "tasks/item/project/data/uploads" / name
        path.parent.mkdir(parents=True)
        path.write_bytes(data)
        (root / "replay_report.json").write_text("{}")
        paths.append(path)
    monkeypatch.setattr(guard, "first_block", lambda p: paths.index(p) + 1)
    code, output = run(tmp_path, capsys)
    assert code == 0 and "WARNING [replay-inputs]" in output
    monkeypatch.setattr(guard, "first_block", lambda p: 42)
    assert "[replay-inputs]" not in run(tmp_path, capsys)[1]
    paths[0].write_bytes(b"corrupt")
    code, output = run(tmp_path, capsys)
    assert code == 1 and "FAIL [replay-inputs]" in output


@pytest.mark.parametrize("sub", ["flat", "batch/child"])
def test_registered_graded_replay_does_not_need_a_panel_report(tmp_path, capsys, sub):
    base = tmp_path / "local/agent-eval"
    folder = base / sub
    task = folder / "tasks/a.r1"
    upload = task / "project/data/uploads" / hashlib.sha256(b"input").hexdigest()
    upload.parent.mkdir(parents=True)
    upload.write_bytes(b"broken")
    registry = base / "ROUND_REGISTRY.jsonl"
    registry.write_text(json.dumps({"route": "replay", "out": str(folder.relative_to(tmp_path))}))
    (task / "record.json").write_text("{}")
    assert run(tmp_path, capsys)[0] == 0
    (folder / "grades-v2.json").write_text("{}")
    code, output = run(tmp_path, capsys)
    assert code and "FAIL [replay-inputs]" in output, "Verify registered replay inputs even without a panel report"
    assert upload.read_bytes() == b"broken"
    registry.write_text(json.dumps({"route": "nvidia-free", "out": str(folder)}))
    assert run(tmp_path, capsys)[0] == 0


def test_compressed_clones_need_full_sharing_and_matching_content(tmp_path, monkeypatch):
    from types import SimpleNamespace

    left, right = tmp_path / "left.csv", tmp_path / "right.csv"
    left.write_bytes(b"same")
    right.write_bytes(b"same")
    st = SimpleNamespace(st_dev=10, st_size=4, st_blocks=8, st_flags=guard.stat.UF_COMPRESSED, st_nlink=1)
    monkeypatch.setattr(guard, "first_block", lambda _: None)
    for info in (None, (0, 0x40), (8, 0x01)):
        monkeypatch.setattr(guard, "apfs_clone_info", lambda _: info)
        assert guard.allocation_key(left, st) is None
    monkeypatch.setattr(guard, "apfs_clone_info", lambda _: (8, 0x41))
    shared = guard.allocation_key(left, st)
    assert shared is not None and shared == guard.allocation_key(right, st)
    right.write_bytes(b"edit")
    assert shared != guard.allocation_key(right, st)
    right.write_bytes(b"same")
    monkeypatch.setattr(guard, "apfs_clone_info", lambda _: (9, 0x41))
    assert shared != guard.allocation_key(right, st)


def test_inventory_counts_shared_blocks_once_and_cannot_launch(tmp_path, monkeypatch, capsys):
    roots = [tmp_path / "first", tmp_path / "second"]
    for root in roots:
        (root / "local").mkdir(parents=True)
        (root / "local/sample.csv").write_bytes(b"sample")
    listing = b"".join(b"worktree " + os.fsencode(root) + b"\0\0" for root in roots)
    monkeypatch.setattr(guard.subprocess, "check_output", lambda cmd: listing)
    monkeypatch.setattr(guard, "first_block", lambda path: 123)
    pyc = roots[0] / "backend/__pycache__/example.pyc"
    pyc.parent.mkdir(parents=True)
    pyc.write_bytes(b"compiled")
    assert guard.inventory(tmp_path) == 0
    size = (roots[0] / "local/sample.csv").stat().st_blocks * 512
    output = capsys.readouterr().out
    assert f"physical_estimate={size} bytes" in output
    assert f"bytecode_and_pytest_indexes={pyc.stat().st_blocks * 512} bytes" in output
    with pytest.raises(SystemExit):
        guard.main(["--inventory", "--run", "false"])


def test_archive_membership_and_duplicate_hash_have_independent_cache_lifetimes(tmp_path, capsys):
    local = tmp_path / "local"
    registry = local / "perf-inputs" / "registered.json"
    registry.parent.mkdir(parents=True)
    registry.write_text(json.dumps([{"bytes": len(INPUT), "sha256": "a" * 64}]))
    archive = local / "run" / "results.tar.gz"
    write_archive(archive, {"input.csv": INPUT})
    (local / "copy.bin").write_bytes(archive.read_bytes())
    first, out = run(tmp_path, capsys)
    assert first and "[dup]" in out and "[no-inputs]" not in out
    registry.write_text(json.dumps([{"bytes": len(INPUT), "sha256": hashlib.sha256(INPUT).hexdigest()}]))
    second, out = run(tmp_path, capsys)
    assert second and "[no-inputs]" in out and "[dup]" in out
    current = json.loads((local / ".storage-guard-cache.json").read_text())
    assert len(current) == 3, "Keep only the two current file hashes and the current membership result."


def test_zip_representatives_use_the_same_registered_digest_check(tmp_path, capsys):
    local = tmp_path / "local"
    write_input(local)
    with zipfile.ZipFile(local / "run.zip", "w") as archive:
        archive.writestr("nested/raw.csv", INPUT)
    code, output = run(tmp_path, capsys)
    assert code and "[no-inputs]" in output and "nested/raw.csv" in output


@pytest.mark.parametrize("threads", [1, 3, 8])
def test_the_parallel_scan_yields_walk_files_exactly_in_its_order(tmp_path, threads):
    for name in ("a/b/c/x.txt", "a/b/y.csv", "a/z.json", "top.txt", "d/e/f/g/h.bin", "d/.git/objects/o",
                 "d/e/uploads/u", "w/1", "w/2", "w/3/4"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_bytes(name.encode())
    os.symlink(tmp_path / "a", tmp_path / "d/link-to-dir")
    os.symlink(tmp_path / "top.txt", tmp_path / "w/link-to-file")
    os.mkfifo(tmp_path / "w/pipe")
    expected = [(str(path), path.relative_to(tmp_path).parts, st.st_ino) for path, st in guard.walk_files(tmp_path)]
    scanned = [(path, tuple(parts), st.st_ino) for path, parts, st in guard._walk_relative(tmp_path, threads=threads)]
    assert scanned == expected and not any(".git" in parts for _, parts, _ in scanned)


@pytest.mark.parametrize("parts,size,links,expected", [
    (["r", "uploads", "f"], 10, 1, True), (["f.csv"], 10, 1, True), (["big"], 1 << 16, 1, True),
    (["linked"], 10, 2, True), (["r", "small.txt"], 10, 1, False), (["uploads"], 10, 1, False),
])
def test_the_allocation_precheck_skips_only_files_allocation_key_ignores(tmp_path, parts, size, links, expected):
    path = tmp_path.joinpath(*parts)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"0" * size)
    if links > 1:
        os.link(path, tmp_path / "second-link")
    st = path.lstat()
    assert guard._may_share_allocation(list(parts), tmp_path.name, st) is expected
    if not expected:
        assert guard.allocation_key(path, st) is None


def _receipt(checkout, monkeypatch, *, pid=None, age=0.0, where=None):
    folder = checkout / "local" / "replay-check" / "batch"
    monkeypatch.setattr(guard, "run", lambda *args, **kwargs: 0)
    path = guard.write_batch_receipt(checkout, folder, 0.3)
    data = json.loads(path.read_text())
    data.update({"pid": pid or data["pid"], "written": data["written"] - age})
    target = where or path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(data))
    monkeypatch.setenv(guard.BATCH_RECEIPT_ENV, str(target))
    return target


def test_the_batch_audits_before_and_after_and_its_tasks_see_the_receipt(tmp_path, monkeypatch):
    """A replay check audits storage once for the batch, hands its tasks the receipt, and audits again at the end."""
    monkeypatch.setattr(sys, "path", sys.path.copy())
    spec = importlib.util.spec_from_file_location("replay_check", Path(__file__).parents[1] / "scripts/agent_eval/replay_check.py")
    replay_check = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(replay_check)
    events = []
    guard = replay_check.storage_guard
    monkeypatch.setattr(replay_check, "CHECKS", tmp_path)
    monkeypatch.setattr(replay_check, "fix_clones", lambda: events.append("clones"))
    monkeypatch.setattr(guard, "run", lambda checkout, estimate, fix_clones: events.append(("audit", estimate)) or 0)
    monkeypatch.setattr(replay_check, "recorded_tasks", lambda round_folder: {"t": round_folder})
    monkeypatch.setattr(replay_check, "replay_tasks",
                        lambda *args: events.append(("task", os.environ.get(guard.BATCH_RECEIPT_ENV))))
    monkeypatch.setattr(replay_check, "missing", lambda out, tasks: [])
    monkeypatch.setattr(replay_check, "first_changes", lambda panel, out: {"t": None})
    monkeypatch.setattr(replay_check, "refusal_actions", lambda panel, out: {})
    result = replay_check.run_check([{"name": "p", "round": str(tmp_path)}], "state", 2)
    receipt = str(tmp_path / "state" / "storage-batch-receipt.json")
    assert events == ["clones", ("audit", replay_check.BATCH_ESTIMATE_GB), ("task", receipt), "clones",
                      ("audit", 0.0)]
    assert result["storage_after"] == 0 and guard.BATCH_RECEIPT_ENV not in os.environ


def test_a_batch_receipt_counts_only_for_descendants_of_its_batch(tmp_path, monkeypatch):
    (tmp_path / "local").mkdir()
    _receipt(tmp_path, monkeypatch, pid=os.getpid())
    monkeypatch.setattr(guard.os, "getppid", lambda: os.getpid())
    assert guard.batch_receipt(tmp_path)["estimate_gb"] == 0.3
    _receipt(tmp_path, monkeypatch, pid=os.getpid(), age=guard.BATCH_RECEIPT_HOURS * 3600 + 1)
    assert guard.batch_receipt(tmp_path) is None
    _receipt(tmp_path, monkeypatch, pid=2 ** 22 - 7)
    assert guard.batch_receipt(tmp_path) is None
    _receipt(tmp_path, monkeypatch, pid=os.getpid(), where=tmp_path / "elsewhere.json")
    assert guard.batch_receipt(tmp_path) is None
    monkeypatch.delenv(guard.BATCH_RECEIPT_ENV)
    assert guard.batch_receipt(tmp_path) is None


def test_a_round_under_a_receipt_keeps_the_floor_and_a_measurement_ignores_the_receipt(tmp_path, monkeypatch):
    (tmp_path / "local").mkdir()
    _receipt(tmp_path, monkeypatch, pid=os.getpid())
    monkeypatch.setattr(guard.os, "getppid", lambda: os.getpid())
    monkeypatch.setattr(guard, "behind_main", lambda checkout: None)
    audits = []
    monkeypatch.setattr(guard, "run", lambda *args, **kwargs: audits.append(args) or 0)
    monkeypatch.setattr(guard, "require_idle", lambda: None)
    parser = __import__("argparse").ArgumentParser()
    guard.require_round(parser, tmp_path, 0.05)
    assert audits == []
    guard.require_round(parser, tmp_path, 0.05, measurement=True)
    assert len(audits) == 1
    free = guard.shutil.disk_usage(tmp_path).free
    with pytest.raises(SystemExit):
        guard.require_round(parser, tmp_path, (free - guard.FLOOR_BYTES) / guard.GB + 1)


def test_a_failed_batch_audit_writes_no_receipt(tmp_path, monkeypatch):
    monkeypatch.setattr(guard, "run", lambda *args, **kwargs: 1)
    with pytest.raises(SystemExit):
        guard.write_batch_receipt(tmp_path, tmp_path / "local" / "b", 0.3)
    assert not (tmp_path / "local" / "b" / "storage-batch-receipt.json").exists()


def test_the_ancestor_chain_starts_at_the_given_process():
    chain = guard._ancestors(os.getpid())
    assert chain[0] == os.getpid() and os.getppid() in chain


def test_replay_inventory_separates_unknown_and_unfinished_uploads_and_verifies_nested_reports(tmp_path, capsys):
    base = tmp_path / "local/agent-eval"
    name = hashlib.sha256(b"input").hexdigest()
    uploads = [
        base / "one/tasks/case/project/data/uploads" / name,
        base / "batch/report/qrdata40/ask/name/tasks/case/project/data/uploads" / name,
        base / "future/bucket/opaque/uploads" / name,
        base / "running/tasks/case/project/data/uploads" / name,
        base / "future/uploads/noncanonical",
        base / "one/tasks/case/project/runs/recorded/_uploads/example.csv",
        base / "one/tasks/case/project/runs/recorded/raw_snapshot/source",
    ]
    for upload in uploads:
        upload.parent.mkdir(parents=True)
        upload.write_bytes(b"input")
    for sub in ["one", "batch/report"]:
        (base / sub / "replay_report.json").write_text("{}")
    (base / "ROUND_REGISTRY.jsonl").write_text("".join(
        json.dumps({"route": "replay", "out": str(base / folder)}) + "\n" for folder in ("running", "future")))
    for upload in uploads[2:]:
        upload.write_bytes(b"partial")
    code, output = run(tmp_path, capsys)
    assert code == 0
    counts = "flat=1 nested=1 pending=1 unknown=2 snapshots=2"
    assert counts in output, "List uncertain replay inputs without mutating them"
    uploads[1].write_bytes(b"corrupt")
    assert run(tmp_path, capsys)[0] == 1, "A nested report must protect the same digest as a flat round"
    assert all(p.read_bytes() == b"partial" for p in uploads[2:])


def test_inventory_covers_build_outputs_without_following_shared_dependencies(tmp_path, capsys, monkeypatch):
    root = tmp_path / "source"
    files = {"bytecode": "backend/__pycache__/module.pyc", "pytest": ".pytest_cache/v/cache/nodeids",
             "vite": "frontend/.vite/manifest.json", "dist": "frontend/dist/app.js",
             "native": "native/core/target/release/obj"}
    for name in files.values():
        p = root / name
        p.parent.mkdir(parents=True)
        p.write_bytes(b"cache")
    other = tmp_path / "shared"
    (other / ".vite").mkdir(parents=True)
    (other / ".vite/file").write_bytes(b"unrelated" * 4096)
    (root / "frontend/node_modules").symlink_to(other, target_is_directory=True)
    monkeypatch.setattr(guard.subprocess, "check_output", lambda cmd: b"worktree " + os.fsencode(root) + b"\0\0")
    assert guard.inventory(root) == 0
    output = capsys.readouterr().out
    for family, name in files.items():
        path = root / name
        assert f"{family}={path.stat().st_blocks * 512} " in output, "Attribute build caches to their owning tree once"
        assert path.read_bytes() == b"cache"

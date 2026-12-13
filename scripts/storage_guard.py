"""Storage guard for the ignored `local/` evidence tree (rule of 2026-12-03).

Why: v1.9.1's `local/` reached 27 GB physical (78 GB by `du`). 289 benchmark
"representative" tarballs held 15.6 GB but only 2.46 GB of distinct content:
each one packed the same registered 1M-row input again, and families kept up
to 27 representatives instead of one. Nothing stopped it, so this check does.

Run: `python3 scripts/storage_guard.py` from the checkout (the full gate runs
it). Before an evaluation round or a measurement, add `--estimate-gb N` with
the round's estimated size. Exit 1 on any failure; every message says the fix.
Use `--checkout PATH --estimate-gb N --run COMMAND ...` from the current main
script to guard an older checkout without changing its source.

Checks, on `<checkout>/local`:
  free-space   free disk minus the estimate stays above 5 GB (AGENTS.md floor)
  budget       physical size of local/ (APFS clones counted once) plus the
               estimate stays within the budget: 10 GB, or the value in
               local/STORAGE_BUDGET.json, which only the user may write
  one-rep      at most one archive per family (file name) outside archive/ and
               archive-store/ (retired worktrees and de-duplicated stores)
  no-inputs    archives written on/after 2026-12-03 contain no member whose
               bytes equal a registered input (local/perf-inputs)
  dup          no two files >= 5 MiB with equal bytes that do not share blocks
               (`--fix-clones` replaces them with verified APFS clones)
  replay-inputs verify small digest-named uploads in completed replays, report independent copies
  --inventory  read-only local totals and separate source cache estimates across worktrees
  compact      (warning) finished-round tapes or JSON >= 1 MiB left uncompressed
"""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import fcntl
import hashlib
import json
import math
import os
import re
import shutil
import stat
import struct
import subprocess
import sys
import tarfile
import time
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from agent_eval.compact_rounds import apfs_clone_info  # noqa: E402
from perf_host import require_idle  # noqa: E402
from rules_sync import behind_main  # noqa: E402

GB = 10**9
FLOOR_BYTES = 5 * GB
DEFAULT_BUDGET_GB = 10.0
DUP_MIN = 5 << 20
RULE_DATE = dt.datetime(2026, 12, 3).timestamp()
ARCHIVE_SUFFIXES = (".tar.gz", ".tgz", ".tar", ".zip")
F_LOG2PHYS_EXT = 65
ESTIMATE_ENV = "WORKBENCH_STORAGE_ESTIMATE_GB"


def first_block(path: Path) -> int | None:
    """Device offset of the file's first byte; equal for APFS clones. None if unknown."""
    if sys.platform != "darwin":
        return None
    try:
        with open(path, "rb") as f:
            out = fcntl.fcntl(f.fileno(), F_LOG2PHYS_EXT, struct.pack("=Iqq", 0, 1, 0))
        offset = struct.unpack("=Iqq", out)[2]
        return offset if offset > 0 else None
    except OSError:
        return None


class Cache:
    """Keep only live file identities, separating hashes from registry-specific archive checks."""

    def __init__(self, path: Path):
        self.path = path
        self.data = {}
        try:
            previous = json.loads(path.read_text())
        except (OSError, ValueError):
            previous = {}
        self.previous = previous if isinstance(previous, dict) else {}

    def get(self, p: Path, st: os.stat_result, compute, *, scope="sha256"):
        key = f"{scope}|{p}|{st.st_ino}|{st.st_size}|{st.st_mtime_ns}|{st.st_ctime_ns}"
        if key not in self.data:
            self.data[key] = self.previous.pop(key) if key in self.previous else compute()
        return self.data[key]

    def save(self) -> None:
        tmp = self.path.with_name(f"{self.path.stem}.{os.getpid()}.{time.monotonic_ns()}.tmp")
        try:
            tmp.write_text(json.dumps(self.data))
            os.replace(tmp, self.path)
        finally:
            tmp.unlink(missing_ok=True)


def sha_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(8 << 20), b""):
            h.update(b)
    return h.hexdigest()


def walk_files(root: Path):
    for d, dirs, files in os.walk(root):
        dirs[:] = [x for x in dirs if x != ".git"]
        for name in files:
            p = Path(d) / name
            try:
                st = p.lstat()
            except OSError:
                continue
            if stat.S_ISREG(st.st_mode):
                yield p, st


def registered_inputs(local: Path) -> dict[int, set[str]]:
    """Registered input digests by size, from local/perf-inputs."""
    found: dict[int, set[str]] = collections.defaultdict(set)
    base = local / "perf-inputs"
    if not base.exists():
        return found
    for p, st in walk_files(base):
        if p.suffix == ".json":
            try:
                entries = json.loads(p.read_text())
            except ValueError:
                continue
            for e in entries if isinstance(entries, list) else []:
                if isinstance(e, dict) and e.get("sha256") and e.get("bytes"):
                    found[int(e["bytes"])].add(e["sha256"])
        elif st.st_size >= DUP_MIN:
            found[st.st_size].add(sha_file(p))
    return found


def archive_members_matching(p: Path, inputs: dict[int, set[str]]) -> list[str]:
    hits = []

    def check(name, size, stream):
        with stream:
            h = hashlib.sha256()
            for chunk in iter(lambda: stream.read(8 << 20), b""):
                h.update(chunk)
            if h.hexdigest() in inputs[size]:
                hits.append(name)

    if p.name.endswith(".zip"):
        with zipfile.ZipFile(p) as archive:
            for item in archive.infolist():
                if not item.is_dir() and item.file_size in inputs:
                    check(item.filename, item.file_size, archive.open(item))
    else:
        with tarfile.open(p) as archive:
            for item in archive:
                if item.isfile() and item.size in inputs:
                    check(item.name, item.size, archive.extractfile(item))
    return hits


def clone_replace(src: Path, dst: Path, digest: str, journal: Path) -> None:
    before = dst.lstat()
    tmp = dst.with_name(dst.name + ".clone-tmp")
    subprocess.run(["cp", "-c", "-p", str(src), str(tmp)], check=True)
    if sha_file(tmp) != digest:
        tmp.unlink()
        raise SystemExit(f"clone verify failed: {dst}")
    os.utime(tmp, ns=(before.st_atime_ns, before.st_mtime_ns))
    os.chmod(tmp, before.st_mode & 0o7777)
    os.replace(tmp, dst)
    if sha_file(dst) != digest:
        raise SystemExit(f"post-replace mismatch: {dst}")
    with open(journal, "a") as out:
        out.write(json.dumps({"path": str(dst), "sha256": digest, "bytes": before.st_size,
                              "cloned_from": str(src), "at": time.time()}) + "\n")
        out.flush()
        os.fsync(out.fileno())


def allocation_key(path, st, *, cache=None):
    """Compressed clones can have no device offset. Only coalesce verified, fully shared extents."""
    if st.st_size >= 1 << 16 or path.parent.name in {"uploads", "_uploads", "raw_snapshot"} or path.suffix == ".csv":
        block = first_block(path)
        if block is not None:
            return st.st_dev, "block", block
        if getattr(st, "st_flags", 0) & stat.UF_COMPRESSED:
            info = apfs_clone_info(path)
            if info and info[0] and info[1] & 0x40:
                digest = cache.get(path, st, lambda: sha_file(path)) if cache is not None else sha_file(path)
                return st.st_dev, "compressed-clone", info[0], st.st_size, st.st_blocks, digest
    if st.st_nlink > 1:
        return st.st_dev, "inode", st.st_ino
    return None


def _registered_replays(checkout):
    """Index paths only. A registry entry alone never proves the worker has exited."""
    registry = checkout / "local/agent-eval/ROUND_REGISTRY.jsonl"
    folders = set()
    if registry.is_file():
        with registry.open(encoding="utf-8") as stream:
            for line in stream:
                if not line.strip():
                    continue
                entry = json.loads(line)
                if entry.get("route") == "replay" and entry.get("out"):
                    folders.add(checkout / entry["out"])
    return folders


def _source_caches(root):
    for sub in ("backend", "scripts", "tests", ".pytest_cache"):
        folder = root / sub
        if folder.is_symlink():
            continue
        for path, st in walk_files(folder):
            if (path.parent.name == "__pycache__" and path.suffix == ".pyc"
                    or sub == ".pytest_cache" and path.name in {"stepwise", "nodeids"}):
                yield path, st


def inventory(checkout):
    """Inventory regular files once, even when a linked checkout lives inside another local tree."""
    listing = subprocess.check_output(["git", "-C", str(checkout), "worktree", "list", "--porcelain", "-z"])
    roots = {Path(os.fsdecode(field[9:])) for field in listing.split(b"\0") if field.startswith(b"worktree ")}
    shared = set()
    total = cache_bytes = 0
    cache_blocks = set()
    for root in sorted(roots):
        if not any((parent / "local") in root.parents for parent in roots):
            for path, st in _source_caches(root):
                key = allocation_key(path, st)
                if key is not None:
                    if key in cache_blocks:
                        continue
                    cache_blocks.add(key)
                cache_bytes += st.st_blocks * 512
        local = root / "local"
        if local.is_symlink() or not local.is_dir():
            continue
        nested = tuple(other for other in roots if local in other.parents)
        size = unique = 0
        seen = set()
        for path, st in walk_files(local):
            if any(path.is_relative_to(child) for child in nested):
                continue
            key = allocation_key(path, st)
            if key is not None and key in seen:
                continue
            amount = st.st_blocks * 512
            size += amount
            if key is None or key not in shared:
                unique += amount
            if key is not None:
                seen.add(key)
                shared.add(key)
        total += unique
        print(f"{root} local={size} first_owner={unique}")
    print(f"SOURCE_CACHES bytecode_and_pytest_indexes={cache_bytes} bytes outside local/")
    print(f"INVENTORY worktrees={len(roots)} physical_estimate={total} bytes")
    return 0


def run(checkout: Path, estimate_gb: float, fix_clones: bool) -> int:
    local = checkout / "local"
    failures: list[str] = []
    warnings: list[str] = []
    if local.is_symlink() or (local.exists() and not local.is_dir()):
        print(f"FAIL [local-path] {local} must be a real directory in this checkout.")
        return 1
    estimate = estimate_gb * GB

    free = shutil.disk_usage(local if local.exists() else checkout).free
    if free - estimate < FLOOR_BYTES:
        failures.append(f"[free-space] free {free / GB:.1f} GB minus estimate {estimate_gb:.1f} GB is below the "
                        f"5 GB floor. Fix: compact or repack finished evidence (see below), or ask the user; never "
                        f"lower the floor.")

    budget_gb = DEFAULT_BUDGET_GB
    budget_file = local / "STORAGE_BUDGET.json"
    if budget_file.exists():
        try:
            budget_gb = float(json.loads(budget_file.read_text())["budget_gb"])
            if not math.isfinite(budget_gb) or budget_gb <= 0:
                raise ValueError("budget must be finite and positive")
        except (OSError, ValueError, KeyError, TypeError):
            print(f"FAIL [budget-file] Invalid {budget_file}. Ask the user to correct the approved budget.")
            return 1
    cache = Cache(local / ".storage-guard-cache.json")
    seen_blocks = set()
    uploads = {}
    repeated_inputs = bad_inputs = 0
    reports = {}
    try:
        replays = _registered_replays(checkout)
    except (OSError, ValueError, AttributeError, TypeError) as exc:
        print(f"FAIL [replay-inputs] Check the round registry before auditing replay uploads: {exc}")
        return 1
    physical = 0
    archives: dict[str, list[Path]] = collections.defaultdict(list)
    by_size: dict[int, list[tuple[Path, os.stat_result]]] = collections.defaultdict(list)
    uncompressed = 0
    for p, st in walk_files(local):
        if p.name.startswith(".storage-guard-cache"):
            continue
        rel = p.relative_to(local)
        compressed = bool(getattr(st, "st_flags", 0) & stat.UF_COMPRESSED)
        if st.st_size >= DUP_MIN and not compressed:  # compressed copies are already small
            by_size[st.st_size].append((p, st))
        block = allocation_key(p, st, cache=cache)
        if (rel.parts[0] == "agent-eval" and rel.parts[-4:-1] == ("project", "data", "uploads")
                and re.fullmatch("[0-9a-f]{64}", p.name) and "tasks" in rel.parts):
            folder = local / rel.parts[0] / rel.parts[1]
            if folder not in reports:
                reports[folder] = (folder / "replay_report.json").is_file()
            task = p.parents[3]
            run_root = task.parent.parent
            if reports[folder] or (run_root in replays and (run_root / "grades-v2.json").is_file()
                                   and (task / "record.json").is_file()):
                if cache.get(p, st, lambda: sha_file(p)) != p.name:
                    bad_inputs += 1
                else:
                    identity = block or (st.st_dev, "inode", st.st_ino)
                    copies = uploads.setdefault(p.name, set())
                    if copies and identity not in copies:
                        repeated_inputs += st.st_blocks * 512
                    copies.add(identity)
        counted = block is None or block not in seen_blocks
        if counted:
            physical += st.st_blocks * 512
            if block is not None:
                seen_blocks.add(block)
        if p.name.endswith(ARCHIVE_SUFFIXES) and rel.parts[0] not in ("archive", "archive-store") and st.st_size > 1 << 20:
            archives[p.name].append(p)
        if counted and not compressed and ((p.name == "provider_tape.jsonl" and st.st_size >= 1 << 16) or (
                p.suffix in (".json", ".jsonl") and st.st_size >= 1 << 20)):
            uncompressed += st.st_size
    if bad_inputs:
        failures.append(f"[replay-inputs] {bad_inputs} replay uploads differ from their registered digest. "
                        "Keep the evidence and recover from the registered input before replaying.")
    if repeated_inputs:
        warnings.append(f"[replay-inputs] {repeated_inputs} extra allocated bytes across closed replay uploads. "
                        "Use replay_retention.share_closed_inputs on closed tasks. Preserve unshareable originals.")
    if physical + estimate > budget_gb * GB:
        failures.append(f"[budget] local/ is {physical / GB:.1f} GB physical (+{estimate_gb:.1f} GB estimate), over "
                        f"the {budget_gb:.0f} GB budget. Fix: compact finished rounds "
                        f"(scripts/agent_eval/compact_rounds.py), clone duplicates, and repack superseded archives "
                        f"with verified checksums. Raising the budget needs the user's written approval in "
                        f"local/STORAGE_BUDGET.json.")

    for name, paths in sorted(archives.items()):
        if len(paths) > 1:
            listed = ", ".join(str(p.relative_to(local)) for p in sorted(paths)[:4])
            failures.append(f"[one-rep] {len(paths)} archives named {name}: {listed}{' …' if len(paths) > 4 else ''}. "
                            f"Fix: keep one per family and release. Journal and repack "
                            f"superseded evidence into local/archive-store/ with verified checksums.")

    inputs = registered_inputs(local)
    registered = sorted((size, sorted(values)) for size, values in inputs.items())
    archive_scope = "members:" + hashlib.sha256(json.dumps(registered).encode()).hexdigest()
    for paths in archives.values():
        for p in paths:
            st = p.stat()
            if st.st_mtime < RULE_DATE or not inputs:
                continue
            hits = cache.get(p, st, lambda: archive_members_matching(p, inputs), scope=archive_scope)
            if hits:
                failures.append(f"[no-inputs] {p.relative_to(local)} packs registered input bytes ({', '.join(hits[:3])}). "
                                f"Fix: leave inputs out of archives and record their SHA-256 from "
                                f"local/perf-inputs instead.")

    journal = local / f"clone-dedup-{dt.date.today():%Y%m%d}.jsonl"
    dup_bytes = 0
    for size, items in by_size.items():
        if len(items) < 2:
            continue
        groups: dict[str, list[Path]] = collections.defaultdict(list)
        for p, st in items:
            groups[cache.get(p, st, lambda p=p: sha_file(p))].append(p)
        for digest, same in groups.items():
            if len(same) < 2:
                continue
            src = same[0]
            src_block = first_block(src)
            for p in same[1:]:
                if src_block is not None and first_block(p) == src_block:
                    continue
                if fix_clones:
                    clone_replace(src, p, digest, journal)
                else:
                    dup_bytes += size
    if dup_bytes:
        failures.append(f"[dup] {dup_bytes / GB:.2f} GB of byte-identical files do not share blocks. Fix: "
                        f"`python3 scripts/storage_guard.py --fix-clones` (verified APFS clones, journaled), and "
                        f"clone inputs with `cp -c` instead of copying them.")
    if uncompressed > 256 << 20:
        warnings.append(f"[compact] {uncompressed / GB:.2f} GB of tapes/JSON records are uncompressed. Fix: after a "
                        f"round is graded, `python3 scripts/agent_eval/compact_rounds.py local/agent-eval <running rounds>`.")
    if local.exists():
        cache.save()
    elif not failures:
        print(f"STORAGE_GUARD ok: {local} does not exist")
        return 0

    print(f"STORAGE_GUARD local={physical / GB:.2f}GB budget={budget_gb:.0f}GB free={free / GB:.1f}GB "
          f"estimate={estimate_gb:.1f}GB archives={sum(map(len, archives.values()))}")
    for w in warnings:
        print("WARNING " + w)
    for f in failures:
        print("FAIL " + f)
    return 1 if failures else 0


def estimate_value(value: str) -> float:
    try:
        estimate = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("estimate must be a number in GB") from exc
    if not math.isfinite(estimate * GB) or estimate < 0:
        raise argparse.ArgumentTypeError("estimate must be finite and non-negative")
    return estimate


def add_round_estimate(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--estimate-gb", type=estimate_value, default=os.environ.get(ESTIMATE_ENV),
                        help="estimated storage growth in GB, required before starting a round")


def require_round(parser: argparse.ArgumentParser, checkout: Path, estimate_gb: float | None, *,
                  measurement: bool = False) -> None:
    if estimate_gb is None or estimate_gb <= 0:
        parser.error("starting a round requires a positive --estimate-gb, or the main storage_guard.py --run launcher")
    if message := behind_main(checkout):
        print("FAIL " + message)
        raise SystemExit(1)
    if run(checkout, estimate_gb, fix_clones=False):
        raise SystemExit(1)
    if measurement:
        try:
            require_idle()
        except RuntimeError as busy:
            print(f"FAIL [host] {busy}")
            raise SystemExit(75) from busy


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--checkout", type=Path, default=Path.cwd())
    parser.add_argument("--estimate-gb", type=estimate_value, default=0.0,
                        help="estimated size of the round or measurement about to start")
    parser.add_argument("--fix-clones", action="store_true")
    parser.add_argument("--inventory", action="store_true", help="read-only aggregate local storage report")
    parser.add_argument("--run", nargs=argparse.REMAINDER,
                        help="run a command in the checkout only if storage passes (requires a positive estimate)")
    args = parser.parse_args(argv)
    checkout = args.checkout.resolve()
    if not checkout.is_dir():
        parser.error("--checkout must point to an existing directory")
    if args.inventory:
        if args.run is not None or args.fix_clones:
            parser.error("--inventory is read-only and cannot launch a run or replace files")
        return inventory(checkout)
    if args.run is not None:
        if not args.run or args.estimate_gb <= 0 or args.fix_clones:
            parser.error("--run needs a command and a positive --estimate-gb, without --fix-clones")
        root = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=checkout,
                              capture_output=True, text=True, check=False)
        if root.returncode or Path(root.stdout.rstrip("\n")).resolve() != checkout:
            parser.error("--run requires --checkout to be the Git worktree root")
    if message := behind_main(checkout):
        print("FAIL " + message)
        return 1
    status = run(checkout, args.estimate_gb, args.fix_clones)
    if status or args.run is None:
        return status
    sys.stdout.flush()
    child_status = subprocess.call(args.run, cwd=checkout, env={
        **os.environ, ESTIMATE_ENV: str(args.estimate_gb),
    })
    postflight_status = run(checkout, 0, fix_clones=False)
    if child_status < 0:
        return 128 - child_status
    return child_status or postflight_status


if __name__ == "__main__":
    sys.exit(main())

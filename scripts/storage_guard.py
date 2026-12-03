"""Storage guard for the ignored `local/` evidence tree (rule of 2026-12-03).

Why: v1.9.1's `local/` reached 27 GB physical (78 GB by `du`). 289 benchmark
"representative" tarballs held 15.6 GB but only 2.46 GB of distinct content:
each one packed the same registered 1M-row input again, and families kept up
to 27 representatives instead of one. Nothing stopped it, so this check does.

Run: `python3 scripts/storage_guard.py` from the checkout (the full gate runs
it). Before an evaluation round or a measurement, add `--estimate-gb N` with
the round's estimated size. Exit 1 on any failure; every message says the fix.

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
  compact      (warning) finished-round tapes or JSON >= 1 MiB left uncompressed
"""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import fcntl
import hashlib
import json
import os
import shutil
import stat
import struct
import subprocess
import sys
import tarfile
import time
from pathlib import Path

GB = 10**9
FLOOR_BYTES = 5 * GB
DEFAULT_BUDGET_GB = 10.0
DUP_MIN = 5 << 20
RULE_DATE = dt.datetime(2026, 12, 3).timestamp()
ARCHIVE_SUFFIXES = (".tar.gz", ".tgz", ".tar", ".zip")
F_LOG2PHYS_EXT = 65


def first_block(path: Path) -> int | None:
    """Device offset of the file's first byte; equal for APFS clones. None if unknown."""
    try:
        with open(path, "rb") as f:
            out = fcntl.fcntl(f.fileno(), F_LOG2PHYS_EXT, struct.pack("=Iqq", 0, 1, 0))
        return struct.unpack("=Iqq", out)[2] or None
    except OSError:
        return None


class Cache:
    """SHA-256 by (path, size, mtime), so repeated runs only hash what changed."""

    def __init__(self, path: Path):
        self.path = path
        try:
            self.data = json.loads(path.read_text())
        except (OSError, ValueError):
            self.data = {}

    def key(self, p: Path, st: os.stat_result) -> str:
        return f"{p}|{st.st_size}|{st.st_mtime_ns}"

    def get(self, p: Path, st: os.stat_result, compute):
        k = self.key(p, st)
        if k not in self.data:
            self.data[k] = compute()
        return self.data[k]

    def save(self) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data))
        os.replace(tmp, self.path)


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
    if p.name.endswith(".zip"):
        return hits
    with tarfile.open(p) as tf:
        for m in tf:
            if m.isfile() and m.size in inputs:
                h = hashlib.sha256()
                f = tf.extractfile(m)
                for b in iter(lambda: f.read(8 << 20), b""):
                    h.update(b)
                if h.hexdigest() in inputs[m.size]:
                    hits.append(m.name)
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


def run(checkout: Path, estimate_gb: float, fix_clones: bool) -> int:
    local = checkout / "local"
    failures: list[str] = []
    warnings: list[str] = []
    if not local.exists():
        print(f"STORAGE_GUARD ok: {local} does not exist")
        return 0
    cache = Cache(local / ".storage-guard-cache.json")
    estimate = int(estimate_gb * GB)

    free = shutil.disk_usage(local).free
    if free - estimate < FLOOR_BYTES:
        failures.append(f"[free-space] free {free / GB:.1f} GB minus estimate {estimate_gb:.1f} GB is below the "
                        f"5 GB floor. Fix: compact or repack finished evidence (see below), or ask the user; never "
                        f"lower the floor.")

    budget_gb = DEFAULT_BUDGET_GB
    budget_file = local / "STORAGE_BUDGET.json"
    if budget_file.exists():
        budget_gb = float(json.loads(budget_file.read_text())["budget_gb"])
    seen_blocks: set[int] = set()
    physical = 0
    archives: dict[str, list[Path]] = collections.defaultdict(list)
    by_size: dict[int, list[tuple[Path, os.stat_result]]] = collections.defaultdict(list)
    uncompressed = 0
    for p, st in walk_files(local):
        if p.name.startswith(".storage-guard-cache"):
            continue
        rel = p.relative_to(local)
        compressed = bool(st.st_flags & stat.UF_COMPRESSED)
        if st.st_size >= DUP_MIN and not compressed:  # compressed copies are already small
            by_size[st.st_size].append((p, st))
        block = first_block(p) if st.st_size >= 1 << 16 else None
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
    if physical + estimate > budget_gb * GB:
        failures.append(f"[budget] local/ is {physical / GB:.1f} GB physical (+{estimate_gb:.1f} GB estimate), over "
                        f"the {budget_gb:.0f} GB budget. Fix: compact finished rounds "
                        f"(scripts/agent_eval/compact_rounds.py), repack or remove superseded run directories after "
                        f"journaling, `--fix-clones`; raising the budget needs the user's written approval in "
                        f"local/STORAGE_BUDGET.json.")

    for name, paths in sorted(archives.items()):
        if len(paths) > 1:
            listed = ", ".join(str(p.relative_to(local)) for p in sorted(paths)[:4])
            failures.append(f"[one-rep] {len(paths)} archives named {name}: {listed}{' …' if len(paths) > 4 else ''}. "
                            f"Fix: keep one per family and release (the newest); record the others' journals and "
                            f"remove them, or move their content into local/archive-store/ de-duplicated.")

    inputs = registered_inputs(local)
    for paths in archives.values():
        for p in paths:
            st = p.stat()
            if st.st_mtime < RULE_DATE or not inputs:
                continue
            hits = cache.get(p, st, lambda: archive_members_matching(p, inputs))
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
    cache.save()

    print(f"STORAGE_GUARD local={physical / GB:.2f}GB budget={budget_gb:.0f}GB free={free / GB:.1f}GB "
          f"estimate={estimate_gb:.1f}GB archives={sum(map(len, archives.values()))}")
    for w in warnings:
        print("WARNING " + w)
    for f in failures:
        print("FAIL " + f)
    return 1 if failures else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--checkout", type=Path, default=Path.cwd())
    parser.add_argument("--estimate-gb", type=float, default=0.0,
                        help="estimated size of the round or measurement about to start")
    parser.add_argument("--fix-clones", action="store_true")
    args = parser.parse_args(argv)
    return run(args.checkout.resolve(), args.estimate_gb, args.fix_clones)


if __name__ == "__main__":
    sys.exit(main())

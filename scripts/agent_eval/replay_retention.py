"""Share closed replay inputs by verified APFS clone, preserving each project's writable paths."""
from __future__ import annotations

import collections
import json
from itertools import islice
import os
from pathlib import Path
import re
import shutil
import threading
import time

if __package__:
    from . import compact_rounds as compact
else:
    import compact_rounds as compact


MAX_PRIOR_INPUTS = 4096


def _candidates(folder):
    def unreadable(error):
        raise error

    for directory, dirs, files in os.walk(folder, onerror=unreadable):
        dirs[:] = sorted(d for d in dirs if not d.startswith(".compact-"))
        for name in sorted(files):
            path = Path(directory) / name
            parts = path.relative_to(folder).parts
            if len(parts) < 3 or parts[0] != "tasks":
                continue
            upload = parts[2:-1] == ("project", "data", "uploads")
            if upload:
                if not re.fullmatch("[0-9a-f]{64}", name):
                    continue
            elif path.suffix.lower() != ".csv" and path.parent.name not in {"raw_snapshot", "_uploads"}:
                continue
            before = compact.snapshot(path)
            if before and before.st_size:
                yield path, before, upload


def _previous_tasks(out):
    """Seed once from the latest sibling replay's reported tasks. Never traverse active sibling trees."""
    reports = []
    for sibling in out.parent.iterdir():
        if sibling == out or sibling.is_symlink() or not sibling.is_dir():
            continue
        report = sibling / "replay_report.json"
        info = compact.snapshot(report)
        if info and info.st_size <= 4 << 20:
            reports.append((info.st_mtime_ns, report))
    if not reports:
        return
    reported_at, report = max(reports)
    try:
        result = json.loads(report.read_bytes())
    except (FileNotFoundError, ValueError):
        return
    if not isinstance(result, dict) or not isinstance(result.get("tasks"), list):
        return
    seen = set()
    for row in result["tasks"][:MAX_PRIOR_INPUTS]:
        task = row.get("task") if isinstance(row, dict) else None
        if not isinstance(task, str) or not task or task in {".", ".."} or Path(task).name != task:
            continue
        folder = report.parent / "qrdata40" / "ask" / task
        if folder not in seen and folder.resolve() == folder and folder.is_dir():
            seen.add(folder)
            log = compact.snapshot(folder / "run.log")
            if log is None or log.st_mtime_ns <= reported_at:
                yield folder


class ReplayInputs:
    def __init__(self, out: Path):
        self.out = out
        self.lock = threading.Lock()
        self.totals = collections.Counter()
        self.masters = {}
        self.previous = collections.defaultdict(list)
        previous = (entry for folder in _previous_tasks(out) for entry in _candidates(folder))
        for path, before, upload in islice(previous, MAX_PRIOR_INPUTS):
            self.previous[before.st_size].append((path, before, upload))

    def master(self, path, before, sha, shared):
        key = sha, before.st_dev, before.st_mode, before.st_uid, before.st_gid
        if shared:
            self.masters[key] = (path, before)
            return path
        while key not in self.masters and self.previous.get(before.st_size):
            prior, original, upload = self.previous[before.st_size].pop()
            if compact.identity(compact.snapshot(prior)) != compact.identity(original):
                continue
            digest = compact.digest(prior)
            if upload and digest != prior.name:
                continue
            compact.unchanged(prior, original)
            prior_key = digest, original.st_dev, original.st_mode, original.st_uid, original.st_gid
            self.masters.setdefault(prior_key, (prior, original))
        if key in self.masters:
            source, original = self.masters[key]
            compact.unchanged(source, original)
            return source
        self.masters[key] = (path, before)
        return path


def share_closed_inputs(folder: Path, inputs: ReplayInputs):
    """Only the just-closed task is writable. Other workers publish their sources after exit."""
    if folder.resolve() != folder or folder.parent != inputs.out / "qrdata40" / "ask":
        raise ValueError(f"unsafe replay task folder: {folder}")
    result = dict(cloned=0, already_shared=0, possibly_shared=0, masters=0, unavailable=0, skipped=0)
    journal = folder / f"compaction-{time.strftime('%Y%m%d')}.jsonl"
    with inputs.lock, compact.locked_root(folder):
        free = shutil.disk_usage(folder).free
        compact.note(journal, kind="inputs", status="started", volume_free_before=free)
        try:
            for path, before, upload in _candidates(folder):
                sha = compact.digest(path)
                compact.unchanged(path, before)
                if upload and sha != path.name:
                    raise ValueError(f"upload digest mismatch: {path}")
                info = compact.apfs_clone_info(path)
                if info is None:
                    result["unavailable"] += 1
                    continue
                master = inputs.master(path, before, sha, info[1] & (0x01 | 0x40))
                if info[1] & 0x40:
                    result["already_shared"] += 1
                elif info[1] & 0x01:
                    result["possibly_shared"] += 1
                elif master == path:
                    result["masters"] += 1
                elif compact.clone_file(folder, journal, master, path, before, sha,
                                        kind="input", source_root=inputs.out.parent):
                    result["cloned"] += 1
                else:
                    result["skipped"] += 1
        except BaseException as exc:
            compact.note(journal, kind="inputs", status="failed", error=type(exc).__name__,
                         volume_free_before=free, volume_free_after=shutil.disk_usage(folder).free, **result)
            raise
        compact.note(journal, kind="inputs", status="finished", volume_free_before=free,
                     volume_free_after=shutil.disk_usage(folder).free, **result)
        inputs.totals.update(result)
    return result

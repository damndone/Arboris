"""Lossless compaction for finished rounds. Usage: compact_rounds.py ROOT [ACTIVE_ROUND ...]."""
import collections
from contextlib import contextmanager
import ctypes
import fcntl
import gzip
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import time
import zlib


FLOOR = 5_000_000_000


def snapshot(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    return info if stat.S_ISREG(info.st_mode) and info.st_nlink == 1 else None


def identity(info):
    if info is not None:
        return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def unchanged(path, before):
    if before is None or identity(snapshot(path)) != identity(before):
        raise RuntimeError(f"source changed: {path}")


def digest(path, opener=open):
    h = hashlib.sha256()
    with opener(path, "rb") as src:
        for block in iter(lambda: src.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def sync_directory(directory):
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def note(journal, **record):
    fd = os.open(journal, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as out:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError(f"unsafe journal: {journal}")
        out.write(json.dumps(record, ensure_ascii=False) + "\n")
        out.flush()
        os.fsync(fd)
    sync_directory(journal.parent)


def require_staging_space(path, size):
    if shutil.disk_usage(path.parent).free < FLOOR + size + size // 100 + (1 << 20):
        raise OSError(f"insufficient staging reserve for {path}")


def apfs_clone_info(path):
    """Return (clone ID, extent flags), or None if sharing cannot be established."""
    if sys.platform != "darwin":
        return None
    attrs = struct.pack("=HH5I", 5, 0, 0, 0, 0, 0, 0x100 | 0x200)
    output = ctypes.create_string_buffer(20)
    getattrlist = ctypes.CDLL(None).getattrlist
    if getattrlist(os.fsencode(path), attrs, output, len(output), 0x20 | 0x01):
        return None
    length, clone_id, flags = struct.unpack("=IQQ", output.raw)
    return (clone_id, flags) if length == len(output) else None


def prepare(stage, before):
    os.utime(stage, ns=(before.st_atime_ns, before.st_mtime_ns))
    os.chmod(stage, stat.S_IMODE(before.st_mode))
    with stage.open("rb") as stream:
        os.fsync(stream.fileno())


def compact_tape(root, journal, path, before):
    target = path.with_suffix(".jsonl.gz")
    sha = digest(path)
    if os.path.lexists(target):
        original = snapshot(target)
        if original is None:
            return 0
        try:
            matches = digest(target, gzip.open) == sha
        except (EOFError, gzip.BadGzipFile, zlib.error):
            matches = False
        if not matches:
            note(journal, kind="tape", path=str(path.relative_to(root)), status="conflicting_gzip_kept")
            return 0
    else:
        require_staging_space(path, before.st_size)
        with tempfile.TemporaryDirectory(dir=path.parent, prefix=".compact-") as folder:
            stage = Path(folder) / "tape.gz"
            with gzip.GzipFile(stage, "wb", compresslevel=6, mtime=0) as out, path.open("rb") as src:
                shutil.copyfileobj(src, out, 1 << 20)
            if digest(stage, gzip.open) != sha:
                raise ValueError(f"gzip verification failed: {path}")
            prepare(stage, before)
            unchanged(path, before)
            os.link(stage, target)
        sync_directory(path.parent)
        original = snapshot(target)
    unchanged(target, original)
    unchanged(path, before)
    note(journal, kind="tape", path=str(path.relative_to(root)), status="verified_before_replace",
         sha256=sha, size=before.st_size, gz_size=original.st_size)
    unchanged(target, original)
    unchanged(path, before)
    path.unlink()
    sync_directory(path.parent)
    return before.st_size - original.st_size


def replace_verified(root, journal, kind, path, before, stage, sha, *, source=None, **details):
    staged = snapshot(stage)
    if staged is None or digest(stage) != sha:
        raise ValueError(f"staging verification failed: {path}")
    unchanged(stage, staged)
    prepare(stage, before)
    prepared = snapshot(stage)
    unchanged(path, before)
    note(journal, kind=kind, path=str(path.relative_to(root)), status="verified_before_replace",
         sha256=sha, size=before.st_size, **details)
    if source is not None:
        unchanged(*source)
    unchanged(stage, prepared)
    unchanged(path, before)
    os.replace(stage, path)
    sync_directory(path.parent)


def clone_metadata(path):
    info = path.lstat()
    acl = subprocess.run(["/bin/ls", "-lde", str(path)], capture_output=True, check=True).stdout
    attrs = subprocess.run(["/usr/bin/xattr", str(path)], capture_output=True, check=True).stdout
    if attrs.splitlines() not in ([], [b"com.apple.provenance"]) or len(acl.splitlines()) != 1 or info.st_flags:
        return None
    provenance = None
    if attrs:
        provenance = subprocess.check_output(["/usr/bin/xattr", "-px", "com.apple.provenance", str(path)])
    return info.st_mode, info.st_uid, info.st_gid, provenance


def preserve_clone_birthtime(path, stage):
    attrlist = struct.pack("=HH5I", 5, 0, 0x200, 0, 0, 0, 0)
    libc = ctypes.CDLL(None)
    def read(source):
        result = ctypes.create_string_buffer(20)
        if libc.getattrlist(os.fsencode(source), attrlist, result, len(result), 1):
            return None
        length = struct.unpack_from("=I", result.raw)[0]
        return result.raw[4:] if length == len(result) else None

    timestamp = read(path)
    return (timestamp is not None and not libc.setattrlist(os.fsencode(stage), attrlist, timestamp, len(timestamp), 1)
            and read(stage) == timestamp)


def clone_file(root, journal, master, path, before, sha, *, kind="csv", source_root=None):
    original = snapshot(master)
    source_info = apfs_clone_info(master)
    path_info = apfs_clone_info(path)
    if (source_info is None or path_info is None or path_info[1] & (0x01 | 0x40)
            or (source_info[0] and source_info[0] == path_info[0])):
        return 0
    metadata = clone_metadata(path)
    if metadata is None or clone_metadata(master) != metadata:
        return 0
    require_staging_space(path, before.st_size)
    with tempfile.TemporaryDirectory(dir=path.parent, prefix=".compact-") as folder:
        stage = Path(folder) / "clone"
        unchanged(master, original)
        subprocess.run(["cp", "-c", "-p", str(master), str(stage)], check=True)
        staged_info = apfs_clone_info(stage)
        master_info = apfs_clone_info(master)
        if not staged_info or not master_info or not staged_info[0] or staged_info[0] != master_info[0]:
            return 0
        if clone_metadata(stage) != metadata or not preserve_clone_birthtime(path, stage):
            return 0
        replace_verified(root, journal, kind, path, before, stage, sha, source=(master, original),
                         clone_of=str(master.relative_to(source_root or root)))
    return before.st_size


def compress_json(root, journal, path, before):
    if getattr(before, "st_flags", 0) & getattr(stat, "UF_COMPRESSED", 0):
        return 0
    info = apfs_clone_info(path)
    if info is None or info[1] & (0x01 | 0x40):
        return 0
    require_staging_space(path, before.st_size)
    sha = digest(path)
    with tempfile.TemporaryDirectory(dir=path.parent, prefix=".compact-") as folder:
        stage = Path(folder) / "record"
        subprocess.run(["ditto", "--hfsCompression", str(path), str(stage)], check=True)
        after = stage.stat()
        if not after.st_flags & stat.UF_COMPRESSED or after.st_blocks >= before.st_blocks:
            note(journal, kind="json", path=str(path.relative_to(root)),
                 status="verify_failed_or_uncompressed_kept")
            return 0
        replace_verified(root, journal, "json", path, before, stage, sha,
                         blocks_before=before.st_blocks * 512, blocks_after=after.st_blocks * 512)
    return (before.st_blocks - after.st_blocks) * 512


@contextmanager
def locked_root(root):
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def compact(root, skip):
    root = Path(root)
    with locked_root(root):
        return compact_locked(root, skip)


def compact_locked(root, skip):
    journal = root / f"compaction-{time.strftime('%Y%m%d')}.jsonl"
    volume_free_before = shutil.disk_usage(root).free
    note(journal, kind="round", status="started", volume_free_before=volume_free_before)
    try:
        result = compact_files(root, skip, journal)
    except BaseException as error:
        note(journal, kind="round", status="failed", error=type(error).__name__,
             volume_free_before=volume_free_before, volume_free_after=shutil.disk_usage(root).free)
        raise
    result.update(volume_free_before=volume_free_before, volume_free_after=shutil.disk_usage(root).free)
    note(journal, kind="round", status="finished", **result)
    return result


def _replay_transcript(path):
    """Identify overlapping transcript files within an offline task that has a final record."""
    if path.name in {"record.json", "conversation-progress.json"}:
        task = path.parent
    elif path.match("project/workbench/agent-sessions/agent_chain_*.jsonl"):
        task = path.parents[3]
    else:
        return False
    return (task.parent.name == "tasks" and snapshot(task / "replayed_requests.jsonl") is not None
            and snapshot(task / "record.json") is not None)


def compact_files(root, skip, journal):
    groups = collections.defaultdict(list)
    records = []
    tape_saved = cloned = json_saved = 0
    for folder, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if not d.startswith(".compact-") and
                         not (Path(folder) == root and d in skip))
        for name in sorted(files):
            path = Path(folder) / name
            before = snapshot(path)
            if before is None:
                continue
            if name == "provider_tape.jsonl":
                if before.st_size >= 1 << 16:
                    tape_saved += compact_tape(root, journal, path, before)
            elif path.suffix == ".csv" and before.st_size >= 1 << 18:
                groups[before.st_size].append((path, before))
            elif path.suffix in {".json", ".jsonl"} and before.st_size >= 1 << 16:
                if path.parent == root and name.startswith("compaction-"):
                    continue
                if before.st_size >= 1 << 20 or _replay_transcript(path):
                    records.append((path, before))
    for paths in groups.values():
        if len(paths) < 2 or all(
            (info := apfs_clone_info(path)) is None or info[1] & (0x01 | 0x40) for path, _ in paths
        ):
            continue
        masters = {}
        for path, before in paths:
            unchanged(path, before)
            sha = digest(path)
            if sha in masters:
                master, original = masters[sha]
                unchanged(master, original)
                cloned += clone_file(root, journal, master, path, before, sha)
            else:
                masters[sha] = (path, before)
    for path, before in records:
        unchanged(path, before)
        json_saved += compress_json(root, journal, path, before)
    return {"tape_bytes_saved": tape_saved, "csv_bytes_cloned": cloned, "json_bytes_saved": json_saved,
            "at": time.time()}


if __name__ == "__main__":
    print(json.dumps(compact(Path(sys.argv[1]), set(sys.argv[2:]))))

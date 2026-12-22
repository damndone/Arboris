"""Repack finished evidence folders under local/ into the content-addressed local/archive-store/.

`pack FOLDER ...` writes one zstd tar per folder, named by its SHA-256, with a manifest of every member
(path, kind, size, mode, mtime, SHA-256 of each file as it was read). It then reads the archive back and
checks every member against the manifest. Only `--remove-originals` deletes the folder, and only after that
check passed and every original still has the size and mtime it had when it was read; the removal is
journaled. A hard-linked file is stored whole under each of its names: the bytes restore, the link does not. `verify SHA` rechecks a stored archive; `restore SHA DEST` unpacks it.

This is the repack step of AGENTS section 10: lossless, every member verified. It exists because a guard
run audits every file under local/, and folders of finished evidence held most of them.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import sys
import tarfile
import time

from compression import zstd

ROOT = Path(__file__).resolve().parents[1]
CHUNK = 8 << 20
ZSTD_OPTIONS = {zstd.CompressionParameter.compression_level: 6,
                zstd.CompressionParameter.enable_long_distance_matching: 1,
                zstd.CompressionParameter.window_log: 27,
                zstd.CompressionParameter.checksum_flag: 1,
                zstd.CompressionParameter.nb_workers: 8}


class _HashingReader:
    def __init__(self, stream):
        self.stream = stream
        self.digest = hashlib.sha256()

    def read(self, size: int = -1) -> bytes:
        data = self.stream.read(size)
        self.digest.update(data)
        return data


def _members(folder: Path):
    """Every entry under folder in a fixed order: directories before their contents, names sorted."""
    for directory, dirs, files in os.walk(folder):
        dirs.sort()
        here = Path(directory)
        if here != folder:
            yield here
        for name in sorted(files):
            yield here / name
        for name in list(dirs):
            if (here / name).is_symlink():
                yield here / name
                dirs.remove(name)


def store_of(local: Path) -> Path:
    return local / "archive-store"


def pack(folder: Path, local: Path) -> dict:
    folder, local = folder.resolve(), local.resolve()
    store = store_of(local)
    if not folder.is_dir() or folder.is_symlink() or not folder.is_relative_to(local) or folder == local:
        raise SystemExit(f"refusing {folder}: pack a real folder inside {local}")
    if folder.is_relative_to(store):
        raise SystemExit(f"refusing {folder}: it is already in the archive store")
    store.mkdir(parents=True, exist_ok=True)
    partial = store / f".partial-{os.getpid()}.tar.zst"
    members = []
    with tarfile.open(partial, "w:zst", options=ZSTD_OPTIONS) as archive:
        for path in _members(folder):
            name = path.relative_to(folder).as_posix()
            archive.inodes.clear()
            info = archive.gettarinfo(str(path), arcname=name)
            st = path.lstat()
            entry = {"name": name, "mode": stat.S_IMODE(st.st_mode), "mtime_ns": st.st_mtime_ns}
            if info.isreg():
                with open(path, "rb") as stream:
                    reader = _HashingReader(stream)
                    archive.addfile(info, reader)
                entry.update(kind="file", size=info.size, sha256=reader.digest.hexdigest())
            elif info.issym():
                archive.addfile(info)
                entry.update(kind="symlink", target=info.linkname)
            elif info.isdir():
                archive.addfile(info)
                entry.update(kind="dir")
            else:
                partial.unlink()
                raise SystemExit(f"refusing {folder}: {name} is neither a file, a directory nor a link")
            members.append(entry)
    digest = hashlib.sha256()
    with open(partial, "rb") as stream:
        for chunk in iter(lambda: stream.read(CHUNK), b""):
            digest.update(chunk)
    sha = digest.hexdigest()
    target = store / f"{sha}.tar.zst"
    os.replace(partial, target)
    manifest = {"archive": target.name, "sha256": sha, "source": folder.relative_to(local).as_posix(),
                "archive_bytes": target.stat().st_size, "created": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                "files": sum(item["kind"] == "file" for item in members),
                "file_bytes": sum(item.get("size", 0) for item in members), "members": members}
    (store / f"{sha}.manifest.json").write_text(json.dumps(manifest, indent=0))
    return manifest


def verify(sha: str, local: Path) -> list[str]:
    """Problems found reading the archive back against its manifest; empty when every member matches."""
    store = store_of(local.resolve())
    manifest = json.loads((store / f"{sha}.manifest.json").read_text())
    expected = {item["name"]: item for item in manifest["members"]}
    problems, seen = [], set()
    archive_digest = hashlib.sha256()
    with open(store / manifest["archive"], "rb") as stream:
        for chunk in iter(lambda: stream.read(CHUNK), b""):
            archive_digest.update(chunk)
    if archive_digest.hexdigest() != sha:
        return [f"archive bytes do not hash to {sha}"]
    with tarfile.open(store / manifest["archive"], "r:zst") as archive:
        for info in archive:
            item = expected.get(info.name)
            seen.add(info.name)
            if item is None:
                problems.append(f"{info.name}: not in the manifest")
            elif item["kind"] == "file":
                digest = hashlib.sha256()
                stream = archive.extractfile(info)
                for chunk in iter(lambda: stream.read(CHUNK), b""):
                    digest.update(chunk)
                if not info.isreg() or info.size != item["size"] or digest.hexdigest() != item["sha256"]:
                    problems.append(f"{info.name}: content differs from the manifest")
            elif item["kind"] == "symlink" and (not info.issym() or info.linkname != item["target"]):
                problems.append(f"{info.name}: link differs from the manifest")
            elif item["kind"] == "dir" and not info.isdir():
                problems.append(f"{info.name}: not a directory")
    problems.extend(f"{name}: missing from the archive" for name in sorted(set(expected) - seen))
    return problems


def unchanged(folder: Path, manifest: dict) -> list[str]:
    """Originals whose size or mtime moved since they were read, or that appeared or vanished."""
    listed = {item["name"]: item for item in manifest["members"]}
    present = {path.relative_to(folder).as_posix(): path for path in _members(folder)}
    moved = sorted(set(listed) ^ set(present))
    for name, item in listed.items():
        if name in present and item["kind"] == "file":
            st = present[name].lstat()
            if st.st_size != item["size"] or st.st_mtime_ns != item["mtime_ns"]:
                moved.append(name)
    return moved


def remove_original(folder: Path, manifest: dict, local: Path) -> None:
    folder = folder.resolve()
    problems = verify(manifest["sha256"], local)
    moved = unchanged(folder, manifest)
    if problems or moved:
        raise SystemExit(f"kept {folder}: {(problems + moved)[:5]}")
    shutil.rmtree(folder)
    with open(store_of(local.resolve()) / "JOURNAL.jsonl", "a") as journal:
        journal.write(json.dumps({"removed": manifest["source"], "archive": manifest["archive"],
                                  "files": manifest["files"], "file_bytes": manifest["file_bytes"],
                                  "verified_members": len(manifest["members"]), "at": time.time()}) + "\n")
        journal.flush()
        os.fsync(journal.fileno())


def restore(sha: str, destination: Path, local: Path) -> None:
    if verify(sha, local):
        raise SystemExit(f"archive {sha} does not match its manifest; nothing restored")
    manifest = json.loads((store_of(local.resolve()) / f"{sha}.manifest.json").read_text())
    with tarfile.open(store_of(local.resolve()) / manifest["archive"], "r:zst") as archive:
        archive.extractall(destination, filter="tar")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--local", type=Path, default=ROOT / "local")
    commands = parser.add_subparsers(dest="command", required=True)
    packing = commands.add_parser("pack")
    packing.add_argument("folders", nargs="+", type=Path)
    packing.add_argument("--remove-originals", action="store_true")
    commands.add_parser("verify").add_argument("sha")
    restoring = commands.add_parser("restore")
    restoring.add_argument("sha")
    restoring.add_argument("destination", type=Path)
    args = parser.parse_args(argv)
    if args.command == "pack":
        for folder in args.folders:
            started = time.monotonic()
            manifest = pack(folder, args.local)
            problems = verify(manifest["sha256"], args.local)
            if problems:
                print(f"FAIL {folder}: {problems[:5]}; original kept")
                return 1
            if args.remove_originals:
                remove_original(folder, manifest, args.local)
            print(f"{manifest['source']}: {manifest['files']} files, {manifest['file_bytes'] / 2**30:.2f} GiB -> "
                  f"{manifest['archive_bytes'] / 2**30:.2f} GiB {manifest['archive']}, verified"
                  f"{', original removed' if args.remove_originals else ''} ({time.monotonic() - started:.0f}s)",
                  flush=True)
        return 0
    if args.command == "verify":
        problems = verify(args.sha, args.local)
        print("\n".join(problems) or f"{args.sha}: every member matches its manifest")
        return 1 if problems else 0
    restore(args.sha, args.destination, args.local)
    return 0


if __name__ == "__main__":
    sys.exit(main())

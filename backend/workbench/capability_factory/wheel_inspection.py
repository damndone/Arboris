"""Static, no-import inspection of wheel archive bytes."""

from __future__ import annotations

import base64
import csv
import hashlib
import os
import stat
import io
import re
import zipfile
from dataclasses import dataclass
from itertools import islice
from pathlib import Path

from .contracts import _digest, _text
from .dependency_contract import DependencyPreparationError


class WheelInspectionError(ValueError):
    """Raised when a wheel cannot enter offline quarantine."""


@dataclass(frozen=True, slots=True)
class WheelInspectionReport:
    status: str
    artifact_digest: str
    member_count: int
    distribution: str
    version: str


_METADATA_LINE = re.compile(rb"^Name: ([A-Za-z0-9][A-Za-z0-9._-]*)$", re.MULTILINE)
_VERSION_LINE = re.compile(rb"^Version: ([A-Za-z0-9][A-Za-z0-9._-]*)$", re.MULTILINE)
_FORBIDDEN_SUFFIXES = (".pth", "/entry_points.txt", "\\entry_points.txt", "/setup.py", "/setup.cfg", "/pyproject.toml")
_MAX_MEMBERS = 4096
_MAX_MEMBER_BYTES = 64 * 1024 * 1024


def _safe_name(name: str) -> bool:
    if not name or "\x00" in name or "\\" in name or name.startswith("/"):
        return False
    parts = name.split("/")
    return ".." not in parts and all(part for part in parts)


def inspect_wheel_bytes(raw: bytes, *, expected_digest: str) -> WheelInspectionReport:
    if not isinstance(raw, bytes) or not raw:
        raise WheelInspectionError("wheel bytes must be non-empty")
    actual = hashlib.sha256(raw).hexdigest()
    try:
        expected = _digest(expected_digest, "expected_digest")
    except ValueError as error:
        raise WheelInspectionError(str(error)) from error
    if actual != expected:
        raise WheelInspectionError("wheel digest does not match the lock")
    try:
        archive = zipfile.ZipFile(io.BytesIO(raw))
    except zipfile.BadZipFile as error:
        raise WheelInspectionError("wheel is not a valid zip archive") from error
    with archive:
        members = archive.infolist()
        if not members or len(members) > _MAX_MEMBERS:
            raise WheelInspectionError("wheel member count is outside the bound")
        metadata_members: list[zipfile.ZipInfo] = []
        wheel_members: list[zipfile.ZipInfo] = []
        for member in members:
            if not _safe_name(member.filename):
                raise WheelInspectionError("wheel contains a path escape or unsafe name")
            if member.file_size > _MAX_MEMBER_BYTES:
                raise WheelInspectionError("wheel member is too large")
            mode = (member.external_attr >> 16) & 0o170000
            if mode == 0o120000:
                raise WheelInspectionError("wheel contains a symlink")
            lowered = member.filename.lower()
            if lowered.endswith(_FORBIDDEN_SUFFIXES):
                raise WheelInspectionError("wheel contains an executable install hook")
            if lowered.endswith(".dist-info/metadata"):
                metadata_members.append(member)
            if lowered.endswith(".dist-info/wheel"):
                wheel_members.append(member)
        if len(metadata_members) != 1 or len(wheel_members) != 1:
            raise WheelInspectionError("wheel must contain exactly one METADATA and WHEEL file")
        metadata = archive.read(metadata_members[0])
        distribution, version = _identity(metadata)
        return WheelInspectionReport("safe", actual, len(members), distribution, version)


def _identity(metadata: bytes) -> tuple[str, str]:
    name = _METADATA_LINE.search(metadata)
    version = _VERSION_LINE.search(metadata)
    if not name or not version:
        raise WheelInspectionError("wheel metadata lacks a bounded Name or Version")
    return _text(name[1].decode("ascii"), "distribution"), _text(version[1].decode("ascii"), "version")


def _record_entries(record: str, raw: bytes) -> dict[str, tuple[str, int]]:
    try:
        rows = list(islice(csv.reader(io.StringIO(raw.decode("utf-8"), newline="")), _MAX_MEMBERS + 1))
    except (UnicodeDecodeError, csv.Error, zipfile.BadZipFile) as error:
        raise DependencyPreparationError("wheel RECORD is unreadable") from error
    if not 0 < len(rows) <= _MAX_MEMBERS:
        raise DependencyPreparationError("wheel RECORD size exceeds the policy")
    declared = {}
    for row in rows:
        if len(row) != 3:
            raise DependencyPreparationError("wheel RECORD has an invalid row")
        name, digest, size = row
        if not _safe_name(name) or name in declared:
            raise DependencyPreparationError("wheel RECORD does not match archive members")
        if name == record:
            if digest or size:
                raise DependencyPreparationError("wheel RECORD self-entry must be empty")
            declared[name] = hashlib.sha256(raw).hexdigest(), len(raw)
            continue
        if not digest.startswith("sha256=") or not size.isdecimal() or len(size) > 64:
            raise DependencyPreparationError("wheel RECORD has an unsupported digest")
        encoded = digest.removeprefix("sha256=")
        padding = "=" * ((4 - len(encoded) % 4) % 4)
        try:
            expected_digest = base64.b64decode(
                (encoded + padding).encode("ascii"),
                altchars=b"-_",
                validate=True,
            )
        except (ValueError, UnicodeEncodeError) as error:
            raise DependencyPreparationError("wheel RECORD has an invalid digest") from error
        if len(expected_digest) != hashlib.sha256().digest_size:
            raise DependencyPreparationError("wheel RECORD has an invalid digest")
        declared[name] = expected_digest.hex(), int(size)
    if record not in declared:
        raise DependencyPreparationError("wheel RECORD is missing its self-entry")
    return declared


def wheel_members(archive: zipfile.ZipFile) -> dict[str, tuple[str, int]]:
    names = [entry.filename for entry in archive.infolist() if not entry.is_dir()]
    records = [name for name in names if name.endswith(".dist-info/RECORD")]
    if len(records) != 1 or len(set(names)) != len(names):
        raise DependencyPreparationError("wheel RECORD is missing or duplicated")
    declared = _record_entries(records[0], archive.read(records[0]))
    if set(names) != declared.keys():
        raise DependencyPreparationError("wheel RECORD does not declare every archive member")
    return declared


def _walk_error(error: OSError) -> None:
    raise error


def _stamp(info: os.stat_result) -> tuple[int, ...]:
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def sealed_files(root: Path, *, max_bytes: int, packages: int):
    """Keep the file descriptors in the verified directory while inspecting the tree."""
    total = count = 0
    for path, directories, names, descriptor in os.fwalk(root, onerror=_walk_error):
        info = os.fstat(descriptor)
        if info.st_mode & 0o222 or any(
            not stat.S_ISDIR(os.stat(name, dir_fd=descriptor, follow_symlinks=False).st_mode)
            for name in directories
        ):
            raise DependencyPreparationError("dependency tree contains an unsealed directory or symlink")
        for name in names:
            info = os.stat(name, dir_fd=descriptor, follow_symlinks=False)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_mode & 0o222:
                raise DependencyPreparationError("dependency tree contains an unsealed or non-regular file")
            count += 1
            total += info.st_size
            if info.st_size > _MAX_MEMBER_BYTES or total > max_bytes or count > _MAX_MEMBERS * packages:
                raise DependencyPreparationError("dependency tree exceeds the policy size limit")
            yield (Path(path) / name).relative_to(root).as_posix(), _stamp(info), descriptor


def installed_members(files) -> list[dict]:
    actual, metadata, records = {}, {}, []
    for path, stamp, directory in files:
        fd = os.open(Path(path).name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        with os.fdopen(fd, "rb") as handle:
            if _stamp(os.fstat(fd)) != stamp:
                raise DependencyPreparationError("installation-tree member changed")
            if path.endswith(".dist-info/RECORD") or path.lower().endswith(".dist-info/metadata"):
                raw = handle.read(stamp[2] + 1)
                if path.endswith(".dist-info/RECORD"):
                    records.append(_record_entries(path, raw))
                else:
                    metadata[path] = _identity(raw)
                digest = hashlib.sha256(raw)
            else:
                digest = hashlib.file_digest(handle, "sha256")
            if _stamp(os.fstat(fd)) != stamp:
                raise DependencyPreparationError("installation-tree member changed")
        actual[path] = digest.hexdigest(), stamp[2]
    members = []
    for entries in records:
        identities = metadata.keys() & entries.keys()
        if len(identities) != 1:
            raise DependencyPreparationError("installation-tree manifest has ambiguous package ownership")
        distribution, version = metadata[identities.pop()]
        for path, (digest, size) in entries.items():
            if actual.pop(path, None) != (digest, size):
                raise DependencyPreparationError("installation-tree manifest does not match disk")
            members.append({"path": path, "digest": digest, "size": size, "distribution": distribution, "version": version})
    if actual or not members:
        raise DependencyPreparationError("installation-tree manifest contains missing or undeclared files")
    return sorted(members, key=lambda row: row["path"])


__all__ = [
    "WheelInspectionError", "WheelInspectionReport", "inspect_wheel_bytes", "installed_members", "sealed_files",
    "wheel_members",
]

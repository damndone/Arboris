"""Content-addressable upload store. Uploads are keyed by sha256 so their lifecycle
is decoupled from any single run: a rerun references a parent's upload by hash, never
by path. Blobs live at <project_root>/data/uploads/<sha256>."""
from __future__ import annotations

import hashlib
import os
import re
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING

from ..artifacts import sha256_file
from ..native_io import clone_private_file

if TYPE_CHECKING:
    import pandas as pd


class UploadBlobMissing(FileNotFoundError):
    """The content-addressed blob for a given sha256 does not exist."""


class UploadHashMismatch(ValueError):
    """A stored blob's content no longer hashes to its key (corruption/tamper)."""


def _uploads_dir(project_root: Path) -> Path:
    return project_root / "data" / "uploads"


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def store_upload_bytes(project_root: Path, data: bytes, *, filename: str) -> str:
    """Write `data` content-addressably; return its sha256. Idempotent: identical
    content stores once. `filename` is accepted for API symmetry but not used as the
    key (kept by callers in run_inputs for display only)."""
    sha = sha256_bytes(data)
    directory = _uploads_dir(project_root)
    directory.mkdir(parents=True, exist_ok=True)
    if (directory / sha).exists():
        verify_upload(project_root, sha)
        return sha
    with TemporaryDirectory(dir=directory) as scratch:
        staged = Path(scratch) / "upload"
        staged.write_bytes(data)
        return _publish(project_root, staged, sha)


def _publish(project_root: Path, staged: Path, digest: str) -> str:
    """Publish complete bytes without replacing a concurrent writer or a corrupt blob."""
    staged.chmod(0o600)
    try:
        os.link(staged, _uploads_dir(project_root) / digest)
    except FileExistsError:
        verify_upload(project_root, digest)
    return digest


def store_verified_source(project_root: Path, source: Path, *, expected_sha256: str) -> str:
    """Reuse the verified content key, or check an independent staged copy before publication."""
    _validate_digest(expected_sha256)
    return _store_file(project_root, source, expected_sha256)


def _validate_digest(sha256: str) -> None:
    if not isinstance(sha256, str) or not re.fullmatch(r"[0-9a-f]{64}", sha256):
        raise UploadHashMismatch("Invalid upload digest")


def copy_upload(source: Path, target: Path) -> None:
    """Create a private, independently writable snapshot in a fresh staging directory."""
    if not clone_private_file(source, target):
        shutil.copyfile(source, target)
    target.chmod(0o600)


def store_upload_file(project_root: Path, source: Path) -> str:
    """Hash the independent file that will be published, without materializing it in Python."""
    return _store_file(project_root, source, None)


def _store_file(project_root: Path, source: Path, expected_sha256: str | None) -> str:
    directory = _uploads_dir(project_root)
    directory.mkdir(parents=True, exist_ok=True)
    if expected_sha256 is not None and (directory / expected_sha256).exists():
        verify_upload(project_root, expected_sha256)
        return expected_sha256
    with TemporaryDirectory(dir=directory) as scratch:
        staged = Path(scratch) / "upload"
        copy_upload(source, staged)
        digest = sha256_file(staged)
        if expected_sha256 is not None and digest != expected_sha256:
            raise UploadHashMismatch("Selected source changed during read")
        return _publish(project_root, staged, digest)


def store_upload_csv(project_root: Path, frame: pd.DataFrame) -> str:
    """Write the same UTF-8 CSV directly to disk without a whole-table string and bytes pair."""
    directory = _uploads_dir(project_root)
    directory.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=directory) as scratch:
        staged = Path(scratch) / "upload"
        frame.to_csv(staged, index=False, encoding="utf-8")
        return _publish(project_root, staged, sha256_file(staged))


def resolve_upload(project_root: Path, sha256: str) -> Path:
    _validate_digest(sha256)
    path = _uploads_dir(project_root) / sha256
    if not path.is_file():
        raise UploadBlobMissing(f"No upload blob for sha256={sha256}")
    return path


def delete_upload_if_unreferenced(project_root: Path, sha256: str) -> bool:
    """Delete the blob unless any run_inputs.json or any (other) draft references it.

    v1.6.8 F6 — called on genesis draft discard only (AFTER the discarded draft's
    own json is deleted, so it no longer counts as a reference); full orphan GC is
    a followup. Substring scan over the small json files is conservative and
    unambiguous (a sha256 hex string has no partial-collision surface).

    Defensive reads: an unreadable json during the scan is treated as REFERENCED
    (return False, keep the blob) — losing a few KB of blob is better than
    deleting data a corrupt-but-recoverable run might still need.

    Returns True iff the blob existed and was deleted.
    """
    runs_dir = project_root / "runs"
    if runs_dir.is_dir():
        for run_dir in runs_dir.iterdir():
            ri = run_dir / "run_inputs.json"
            try:
                if ri.is_file() and sha256 in ri.read_text(encoding="utf-8"):
                    return False
            except OSError:
                return False  # unreadable -> treat as referenced
    drafts_dir = project_root / "data" / "pipeline_drafts"
    if drafts_dir.is_dir():
        for p in drafts_dir.glob("*.json"):
            try:
                if sha256 in p.read_text(encoding="utf-8"):
                    return False
            except OSError:
                return False  # unreadable -> treat as referenced
    path = _uploads_dir(project_root) / sha256
    if path.is_file():
        path.unlink()
        return True
    return False


def verify_upload(project_root: Path, sha256: str) -> Path:
    """Resolve and re-verify the blob hashes to its key; raise on mismatch."""
    path = resolve_upload(project_root, sha256)
    actual = sha256_file(path)
    if actual != sha256:
        raise UploadHashMismatch(
            f"Upload blob {sha256} content hashes to {actual}"
        )
    return path

"""Publish immutable stage snapshots atomically and serialize updates to the reference ledger."""
from __future__ import annotations

import fcntl
import os
from pathlib import Path
import stat
from tempfile import TemporaryDirectory

from ..artifacts import read_json, write_json
from .upload_store import copy_upload


def _child(parent, name):
    if not name or name in (".", "..") or Path(name).name != name:
        raise ValueError("Invalid node member name")
    path = parent / name
    if path.is_symlink():
        raise ValueError("Invalid node link")
    return path


def regular_node_file(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("Invalid node file")
    return True


def _node_results_dir(project_root: Path) -> Path:
    return _child(_child(project_root, "data"), "node_results")


def _node_dir(project_root: Path, node_hash: str) -> Path:
    return _child(_node_results_dir(project_root), node_hash)


def _refs_path(project_root: Path) -> Path:
    return _node_results_dir(project_root) / "_refs.json"


def node_result_exists(project_root: Path, node_hash: str) -> bool:
    return regular_node_file(_node_dir(project_root, node_hash) / "meta.json")


def write_node_result(
    project_root: Path,
    node_hash: str,
    *,
    meta: dict,
    artifacts: dict[str, bytes | Path],
) -> bool:
    """Return whether this call published the immutable snapshot."""
    target = _node_dir(project_root, node_hash)
    if regular_node_file(target / "meta.json"):
        return False
    target.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=target.parent) as scratch:
        staged = Path(scratch) / "node"
        directory = staged / "artifacts"
        directory.mkdir(parents=True, mode=0o700)
        for name, data in artifacts.items():
            path = _child(directory, name)
            if isinstance(data, Path):
                if not regular_node_file(data):
                    raise FileNotFoundError(data)
                copy_upload(data, path)
            else:
                path.write_bytes(data)
        write_json(staged / "meta.json", meta)
        try:
            staged.rename(target)
        except OSError:
            if not node_result_exists(project_root, node_hash):
                raise
            return False
        return True


def read_node_result(project_root: Path, node_hash: str, *, as_paths: bool = False) -> dict:
    node = _node_dir(project_root, node_hash)
    if not regular_node_file(node / "meta.json"):
        raise FileNotFoundError(node / "meta.json")
    meta = read_json(node / "meta.json")
    artifacts = {}
    directory = _child(node, "artifacts")
    if directory.is_dir():
        for child in sorted(directory.iterdir()):
            if not regular_node_file(child):
                raise ValueError("Invalid node member")
            artifacts[child.name] = child if as_paths else child.read_bytes()
    return {"meta": meta, "artifacts": artifacts}


def heads_for_node(project_root: Path, node_hash: str) -> list[str]:
    refs_path = _refs_path(project_root)
    if not regular_node_file(refs_path):
        return []
    refs = read_json(refs_path)
    return list(refs.get(node_hash, []))


def add_head_ref(
    project_root: Path,
    *,
    head_run_id: str,
    node_hash: str,
) -> None:
    refs_path = _refs_path(project_root)
    refs_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(refs_path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        refs = read_json(refs_path) if regular_node_file(refs_path) else {}
        heads = refs.setdefault(node_hash, [])
        if head_run_id not in heads:
            heads.append(head_run_id)
            write_json(refs_path, refs)
    finally:
        os.close(fd)

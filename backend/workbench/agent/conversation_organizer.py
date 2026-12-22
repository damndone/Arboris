"""Local list placement for conversations. Authority and history stay in the owning project."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import logging
import os
from pathlib import Path
import stat
from uuid import uuid4

from ..identity.root import open_validated_project_root, validate_project_root
from ..repository.sessions import JsonlSessionRepository
from .conversations import list_conversations, summary
from .startup_recovery import RecoveryProjectCatalog


def _key(owner, session_id):
    return hashlib.sha256((owner["binding_key"] + "\0" + session_id).encode()).hexdigest() + ".json"


def _directory():
    return RecoveryProjectCatalog().directory / "conversation-locations"


@contextmanager
def _open_index(directory):
    with open_validated_project_root(directory) as folder:
        info = directory.lstat()
        if (not stat.S_ISDIR(info.st_mode)
                or (info.st_dev, info.st_ino) != (folder.validated.device, folder.validated.inode)):
            raise ValueError("Conversation index directory changed")
        yield folder


def place_conversation(root: Path, session_id: str, destination: Path) -> None:
    """Register a local shortcut without modifying either project or copying conversation content."""
    directory = _directory()
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (open_validated_project_root(root) as owner, open_validated_project_root(destination) as target,
          _open_index(directory) as folder):
        binding = owner.validated.to_binding_dict()
        entry = {"owner": binding, "target": target.validated.to_binding_dict(), "session": session_id}
        name = _key(binding, session_id)
        temporary = "." + uuid4().hex
        fd = os.open(temporary, os.O_WRONLY | os.O_EXCL | os.O_CREAT | os.O_NOFOLLOW, 0o600, dir_fd=folder.fd)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as output:
                json.dump(entry, output, ensure_ascii=False)
                output.flush()
                os.fsync(output.fileno())
            owner.require_current()
            target.require_current()
            folder.require_current()
            os.replace(temporary, name, src_dir_fd=folder.fd, dst_dir_fd=folder.fd)
            os.fsync(folder.fd)
        finally:
            try:
                os.unlink(temporary, dir_fd=folder.fd)
            except FileNotFoundError:
                pass


def _entry(directory, name):
    fd = os.open(name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=directory)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > 16384:
            return None
        data = json.loads(os.read(fd, 16385))
    finally:
        os.close(fd)
    if (not isinstance(data, dict) or set(data) != {"owner", "session", "target"}
            or not isinstance(data["session"], str) or name != _key(data["owner"], data["session"])):
        return None
    return data


def _placements(root):
    directory = _directory()
    if not directory.is_dir():
        return
    current = validate_project_root(root).to_binding_dict()
    with _open_index(directory) as folder:
        for name in os.listdir(folder.fd):
            if not name.endswith(".json"):
                continue
            try:
                data = _entry(folder.fd, name)
                if not data or current not in (data["owner"], data["target"]) or data["owner"] == data["target"]:
                    continue
                other = data["target"] if data["owner"] == current else data["owner"]
                location = Path(other["canonical_path"])
                if not location.is_absolute() or validate_project_root(location).to_binding_dict() != other:
                    continue
                yield data["session"], location, data["owner"] == current
            except (KeyError, ValueError, TypeError, OSError):
                continue


def organized_conversations(root: Path, *, include_archived: bool):
    repository = JsonlSessionRepository(root / "workbench", create=False)
    items = list_conversations(repository, include_archived=include_archived)
    outgoing = set()
    incoming = []
    try:
        placements = list(_placements(root))
    except (OSError, ValueError):
        logging.getLogger(__name__).warning("Conversation index unavailable. Showing local sessions only.")
        return items
    for session_id, other, outbound in placements:
        if outbound:
            outgoing.add(session_id)
            continue
        try:
            source = JsonlSessionRepository(other / "workbench", create=False)
            metadata = source.get_metadata(session_id)
            if not include_archived and (metadata.get("archived") or metadata.get("trashed")):
                continue
            item = summary(source, metadata)
            if item:
                incoming.append(dict(item, origin_session_id=session_id, origin_root=str(other)))
        except (KeyError, ValueError, OSError):
            continue
    return sorted([item for item in items if item["session_id"] not in outgoing] + incoming,
                  key=lambda item: item["last_active"], reverse=True)

"""Append-only session trees used by the agent harness.

Sessions are local append-only logs. A new session can point at an entry in a
previous session instead of copying that history, which makes chat and graph
forks cheap and preserves a single provenance identity for every message.
"""

from __future__ import annotations

import json
import os
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from threading import RLock
from typing import Any
from uuid import uuid4

from ..canonical import load_request_json
from ..jsonl_store import (
    confirmed_log_removal, exclusive_jsonl_lock, journal_directory, journal_file, journal_generation,
    read_identified_document, replace_document,
)
from ..identity.business_identity import identity_value
from .session_log import (
    EntryRef,
    LogIndex,
    SessionAppendConflict,
    SessionAppendPendingError,
    SessionTreeEntry,
    append_identity,
    append_line,
    decode_append_identity,
    entry_at as _entry_at,
    forget_session_log,
    log_index as _log_index,
    session_payload_digest,
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value: dict[str, Any] = {}
    for key, item in pairs:
        if key in value:
            raise SessionAppendPendingError("pending append intent contains duplicate fields")
        value[key] = item
    return value


class AnalysisHistoryError(ValueError):
    """A branch cannot be restored without conflicting with live work."""


def require_active_session(repository, session_id):
    metadata = repository.get_metadata(session_id)
    leaf = repository.get_entry(EntryRef(session_id,metadata['leaf_entry_id'])) if metadata.get('leaf_entry_id') else None
    if metadata.get('analysis_rewind') or metadata.get('status') == 'restoring' or leaf and leaf.entry_type == 'analysis_rewind_intent':
        raise AnalysisHistoryError('This analysis was rewound; continue from its restored branch or finish the pending restore.')


class SessionHasBranchesError(ValueError):
    """Other conversations continue from this one; deleting it would cut them."""

    def __init__(self, branches: list[str]) -> None:
        super().__init__(f"{len(branches)} other conversation(s) continue from this one")
        self.branches = branches


@contextmanager
def session_tree_update(directory: Path, removing=()):
    """Serialize branch creation and both deletion paths, including interrupted publications."""
    with exclusive_jsonl_lock(directory / "session-tree"):
        if removing:
            for path in directory.glob("*.create.intent.json"):
                with journal_file(path) as source:
                    record = load_request_json(source.read())
                if not isinstance(record, dict):
                    raise ValueError("Check the pending session before removing history")
                ref = record.get("inherited_parent_ref")
                if ref is not None and (not isinstance(ref, dict) or ref.get("session_id") in removing):
                    raise SessionHasBranchesError([path.name.removesuffix(".create.intent.json")])
        yield


def _read_record(path, **options):
    with journal_file(path, mode="r") as stream:
        return json.load(stream, **options)


def _entry_header_at(index: LogIndex, position: int) -> SessionTreeEntry:
    header = index.header(position)
    return header.to_entry() if header is not None else _entry_at(index, position)


class JsonlSessionRepository:
    """Small file-backed repository with append-only entry semantics."""

    def __init__(self, root: Path | str, *, create: bool = True) -> None:
        self.root = Path(root)
        self.sessions_dir = self.root / "agent-sessions"
        if create:
            with journal_directory(self.sessions_dir, create=True):
                pass
        self._lock = RLock()

    def _validate_session_id(self, session_id: str) -> None:
        if not session_id or Path(session_id).name != session_id:
            raise ValueError("session_id must be a non-empty path-safe identifier")

    def _session_path(self, session_id: str) -> Path:
        self._validate_session_id(session_id)
        return self.sessions_dir / f"{session_id}.jsonl"

    def _metadata_path(self, session_id: str) -> Path:
        self._validate_session_id(session_id)
        return self.sessions_dir / f"{session_id}.meta.json"

    def _append_intent_path(self, session_id: str) -> Path:
        self._validate_session_id(session_id)
        return self.sessions_dir / f"{session_id}.append-once.intent.json"

    def _refuse_pending_append(self, session_id: str) -> None:
        path = self._append_intent_path(session_id)
        if path.exists() or path.is_symlink():
            raise SessionAppendPendingError("pending append requires explicit append-once recovery")

    @staticmethod
    def _pointer_state(metadata: dict[str, Any]) -> dict[str, Any]:
        return {key: metadata.get(key) for key in ("root_entry_id", "leaf_entry_id", "inherited_parent_ref")}

    @staticmethod
    def _parent_ref(metadata: dict[str, Any], session_id: str) -> EntryRef | None:
        leaf = metadata.get("leaf_entry_id")
        if leaf:
            return EntryRef(session_id, leaf)
        inherited = metadata.get("inherited_parent_ref")
        return EntryRef.from_dict(inherited) if inherited else None

    def _load_append_intent(self, session_id: str) -> dict[str, Any] | None:
        path = self._append_intent_path(session_id)
        if path.is_symlink():
            raise SessionAppendPendingError("pending append intent is not a regular document")
        try:
            value = _read_record(path, object_pairs_hook=_unique_object)
        except FileNotFoundError:
            return None
        except (ValueError, UnicodeError) as exc:
            raise SessionAppendPendingError("pending append intent is corrupt") from exc
        expected = {"schema_version", "session_id", "entry_id", "entry_type", "parent_ref", "created_at",
                    "idempotency", "base"}
        try:
            if not isinstance(value, dict) or set(value) != expected:
                raise ValueError
            if value["schema_version"] != "agent.session_append_intent.v1" or value["session_id"] != session_id:
                raise ValueError
            for key in ("entry_id", "entry_type", "created_at"):
                if not isinstance(value[key], str) or not value[key]:
                    raise ValueError
            decode_append_identity(value["idempotency"])
            base = value["base"]
            if not isinstance(base, dict) or set(base) != {"root_entry_id", "leaf_entry_id", "inherited_parent_ref"}:
                raise ValueError
            for key in ("root_entry_id", "leaf_entry_id"):
                if base[key] is not None and (not isinstance(base[key], str) or not base[key]):
                    raise ValueError
            for ref in (value["parent_ref"], base["inherited_parent_ref"]):
                if ref is not None and (not isinstance(ref, dict) or set(ref) != {"session_id", "entry_id"}
                                        or any(not isinstance(item, str) or not item for item in ref.values())):
                    raise ValueError
            parent = self._parent_ref(base, session_id)
            if value["parent_ref"] != (parent.to_dict() if parent else None):
                raise ValueError
        except (ValueError, TypeError, KeyError) as exc:
            raise SessionAppendPendingError("pending append intent is invalid") from exc
        return value

    def _clear_append_intent(self, session_id: str) -> None:
        with journal_directory(self.sessions_dir) as folder:
            os.unlink(self._append_intent_path(session_id).name, dir_fd=folder)
            os.fsync(folder)

    def _recorded_stage(self, session_id, index, key, stages):
        found = [(stage, pos) for stage in stages for pos in index.by_key.get((key, stage), ())]
        if not found:
            return None
        if len(found) != 1:
            raise SessionAppendConflict("append-once identity conflict: duplicate recorded entries")
        stage, pos = found[0]
        entry = _entry_at(index, pos)
        identity = append_identity(key, stage, entry.payload_digest())
        if entry.session_id != session_id or entry.idempotency != identity:
            raise SessionAppendConflict("append-once payload conflict")
        self._require_current(session_id, index, pos)
        return entry

    def _require_current(self, session_id, index, position):
        if not any(log is index and pos == position for log, pos in
                   self._branch_positions(session_id, None, local=index, unique=True)):
            raise SessionAppendConflict("Session record is on an off-branch historical entry or pending append")

    @contextmanager
    def locked_stage(self, session_id, key, stages, *, retry=None):
        """Read a unique local receipt, refusing stale branches and corrupted payloads."""
        with self._lock, exclusive_jsonl_lock(self._session_path(session_id)):
            intent = self._load_append_intent(session_id)
            if intent is not None:
                pending = intent["idempotency"]
                if retry != (pending["key"], pending["stage"]):
                    raise SessionAppendPendingError("pending append requires explicit append-once recovery")
            yield self._recorded_stage(session_id, _log_index(self._session_path(session_id)), key, stages)

    def append_once(self, session_id: str, entry_type: str, payload: dict[str, Any], *,
                    key: str, stage: str, expected_leaf: str | None = None,
                    closed_by: str | None = None) -> SessionTreeEntry:
        """Append one exact JSON message per session/key/stage, or return it.

        A compact write-ahead intent fixes identity and parent before the log
        write. An off-branch historical key is refused, never made active again.
        Idempotency metadata stays outside the model-visible payload.
        """
        identity = append_identity(key, stage, session_payload_digest(entry_type, payload))
        payload = json.loads(json.dumps(payload, ensure_ascii=False, allow_nan=False))
        with self._lock, exclusive_jsonl_lock(self._session_path(session_id)):
            intent = self._load_append_intent(session_id)
            if intent is not None:
                if intent["idempotency"] != identity:
                    raise SessionAppendPendingError("pending append belongs to a different key, stage or payload")
                return self._finish_append_intent(session_id, intent, payload=payload)
            index = _log_index(self._session_path(session_id))
            if closed_by is not None and (key, closed_by) in index.by_key:
                raise SessionAppendConflict("cannot publish progress after its terminal receipt")
            existing = self._recorded_stage(session_id, index, key, (stage,))
            if existing is not None:
                if existing.idempotency != identity:
                    raise SessionAppendConflict("append-once payload conflict")
                return existing
            metadata = self.get_metadata(session_id)
            if expected_leaf is not None and metadata.get("leaf_entry_id") != expected_leaf:
                raise SessionAppendConflict("session branch changed before append")
            parent = self._parent_ref(metadata, session_id)
            intent = {"schema_version": "agent.session_append_intent.v1", "session_id": session_id,
                      "entry_id": identity_value(owner="agent.session.append_once", slot="entry_id",
                          inputs={"session_id": session_id, "entry_type": entry_type,
                                  "parent_ref": parent.to_dict() if parent else None,
                                  "key": key, "stage": stage}, create=lambda: uuid4().hex),
                      "entry_type": entry_type,
                      "parent_ref": parent.to_dict() if parent else None, "created_at": _now(),
                      "idempotency": identity, "base": self._pointer_state(metadata)}
            self._atomic_write_json(self._append_intent_path(session_id), intent)
            return self._finish_append_intent(session_id, intent, payload=payload)

    def recover_append_once(self, session_id: str) -> SessionTreeEntry | None:
        """Complete only the exact logged entry named by a verified intent.

        If no entry was written, the compact intent cannot reconstruct content:
        retry append_once with the original complete payload instead.
        """
        with self._lock, exclusive_jsonl_lock(self._session_path(session_id)):
            intent = self._load_append_intent(session_id)
            return self._finish_append_intent(session_id, intent) if intent is not None else None

    def _finish_append_intent(self, session_id: str, intent: dict[str, Any], *,
                              payload: dict[str, Any] | None = None) -> SessionTreeEntry:
        """Caller owns the session file lock; do not acquire a nested flock."""
        metadata = self.get_metadata(session_id)
        base = intent["base"]
        committed = {**base, "root_entry_id": base["root_entry_id"] or intent["entry_id"],
                     "leaf_entry_id": intent["entry_id"]}
        current = self._pointer_state(metadata)
        if current != base and current != committed:
            raise SessionAppendPendingError("pending append does not match the current metadata branch")
        index = _log_index(self._session_path(session_id))
        matches = [_entry_at(index, position) for position in index.by_id.get(intent["entry_id"], ())]
        same_keys = [_entry_at(index, position) for position in index.by_key.get(
            (intent["idempotency"]["key"], intent["idempotency"]["stage"]), ())]
        if len(matches) > 1 or any(entry.entry_id != intent["entry_id"] for entry in same_keys):
            raise SessionAppendPendingError("pending append identity conflicts with the recorded log")
        if matches:
            entry = matches[0]
            if (entry.session_id != session_id or entry.entry_type != intent["entry_type"]
                    or entry.created_at != intent["created_at"] or entry.idempotency != intent["idempotency"]
                    or (entry.parent_ref.to_dict() if entry.parent_ref else None) != intent["parent_ref"]
                    or entry.payload_digest() != intent["idempotency"]["payload_sha256"]):
                raise SessionAppendPendingError("pending append content conflicts with the exact recorded entry")
        else:
            if payload is None:
                raise SessionAppendPendingError("pending append requires the original matching payload")
            if current != base or session_payload_digest(intent["entry_type"], payload) != intent["idempotency"]["payload_sha256"]:
                raise SessionAppendPendingError("pending append cannot reconstruct an unknown log state")
            parent = EntryRef.from_dict(intent["parent_ref"]) if intent["parent_ref"] else None
            entry = SessionTreeEntry(entry_id=intent["entry_id"], session_id=session_id,
                                     entry_type=intent["entry_type"], payload=payload, parent_ref=parent,
                                     created_at=intent["created_at"], idempotency=dict(intent["idempotency"]))
            self._atomic_append(self._session_path(session_id), entry.to_dict())
        metadata.update(committed)
        self._atomic_write_json(self._metadata_path(session_id), metadata)
        self._clear_append_intent(session_id)
        return entry

    def create_session(
        self,
        session_id: str,
        *,
        chain_id: str,
        role: str,
        inherited_parent_ref: EntryRef | None = None,
        status: str = "idle",
    ) -> dict[str, Any]:
        """Create an empty local log, optionally rooted at another entry."""

        path = self._session_path(session_id)
        with self._lock, session_tree_update(self.sessions_dir), exclusive_jsonl_lock(path):
            metadata_path = self._metadata_path(session_id)
            pending = path.with_suffix(".create.intent.json")
            if metadata_path.exists() or metadata_path.is_symlink() or path.exists() and not pending.exists():
                raise ValueError(f"session already exists: {session_id}")
            if inherited_parent_ref is not None:
                try:
                    parent = inherited_parent_ref.session_id
                    self.get_metadata(parent)
                    _log_index(self._session_path(parent)).position(inherited_parent_ref, unique=True)
                except (KeyError, ValueError) as exc:
                    raise ValueError("A session needs a unique existing parent entry") from exc
            metadata = {
                "schema_version": "agent.session.v1",
                "session_id": session_id,
                "chain_id": chain_id,
                "role": role,
                "status": status,
                "root_entry_id": None,
                "leaf_entry_id": None,
                "inherited_parent_ref": (
                    inherited_parent_ref.to_dict() if inherited_parent_ref else None
                ),
                "created_at": _now(),
            }
            self._refuse_pending_append(session_id)
            if pending.is_symlink():
                raise ValueError("Session creation needs a private intent")
            if pending.exists():
                journal_generation(pending.lstat())
                previous = _read_record(pending, object_pairs_hook=_unique_object)
                if not isinstance(previous, dict) or not isinstance(previous.get("created_at"), str):
                    raise ValueError("Invalid session creation intent")
                metadata["created_at"] = previous["created_at"]
                if metadata != previous or path.exists() and journal_generation(path.lstat())[2]:
                    raise ValueError("Resume the original session creation before changing its identity")
            else:
                self._atomic_write_json(pending, metadata)
            with journal_directory(self.sessions_dir) as folder:
                if not path.exists():
                    fd = os.open(path.name, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=folder)
                    try:
                        os.fsync(fd)
                    finally:
                        os.close(fd)
                os.replace(pending.name, metadata_path.name, src_dir_fd=folder, dst_dir_fd=folder)
                os.fsync(folder)
            return metadata.copy()

    def get_metadata(self, session_id: str) -> dict[str, Any]:
        with self._lock:
            path = self._metadata_path(session_id)
            try:
                return read_identified_document(path, "session_id", session_id)
            except FileNotFoundError as exc:
                raise KeyError(f"unknown session: {session_id}") from exc

    def list_metadata(self) -> list[dict[str, Any]]:
        """Return session metadata without creating the sessions directory."""

        with self._lock:
            return [self.get_metadata(path.name.removesuffix(".meta.json"))
                    for path in sorted(self.sessions_dir.glob("*.meta.json"))]

    def update_status(self, session_id: str, status: str) -> dict[str, Any]:
        """Persist session lifecycle state without appending a message entry."""

        if not isinstance(status, str) or not status:
            raise ValueError("status must be a non-empty string")
        with self._lock, exclusive_jsonl_lock(self._session_path(session_id)):
            metadata = self.get_metadata(session_id)
            metadata["status"] = status
            self._atomic_write_json(self._metadata_path(session_id), metadata)
            return metadata.copy()

    def append(
        self,
        session_id: str,
        entry_type: str,
        payload: dict[str, Any],
    ) -> SessionTreeEntry:
        """Append exactly one entry and advance the local leaf pointer."""

        if not entry_type:
            raise ValueError("entry_type must not be empty")
        with self._lock, exclusive_jsonl_lock(self._session_path(session_id)):
            self._refuse_pending_append(session_id)
            metadata = self.get_metadata(session_id)
            previous = metadata.get("leaf_entry_id")
            parent_ref = EntryRef(session_id, previous) if previous else None
            if parent_ref is None and metadata.get("inherited_parent_ref"):
                parent_ref = EntryRef.from_dict(metadata["inherited_parent_ref"])
            entry = SessionTreeEntry(
                entry_id=identity_value(owner="agent.session.append", slot="entry_id",
                    inputs={"session_id": session_id, "entry_type": entry_type,
                            "parent_ref": parent_ref.to_dict() if parent_ref else None},
                    create=lambda: uuid4().hex),
                session_id=session_id,
                entry_type=entry_type,
                payload=dict(payload),
                parent_ref=parent_ref,
                created_at=_now(),
            )
            self._atomic_append(self._session_path(session_id), entry.to_dict())
            metadata["root_entry_id"] = metadata["root_entry_id"] or entry.entry_id
            metadata["leaf_entry_id"] = entry.entry_id
            self._atomic_write_json(self._metadata_path(session_id), metadata)
            return entry

    def rewind(self, session_id: str, to_entry: EntryRef) -> dict[str, Any]:
        """Make an earlier entry of the current branch the session's leaf.

        Nothing is deleted: entries after it stay in the log and the next
        append branches from here. An entry before a fork point re-anchors
        the session's inheritance at that entry. Refused while a turn runs.
        """

        with self._lock, exclusive_jsonl_lock(self._session_path(session_id)):
            self._refuse_pending_append(session_id)
            metadata = self.get_metadata(session_id)
            if metadata.get("status") == "running":
                raise ValueError("a turn is running; wait for it or stop it before rewinding")
            branch = self.get_branch(session_id, payload_entry_types=frozenset())
            on_branch = set()
            for entry in branch:
                on_branch.add(entry.entry_id)
                if entry.entry_id == to_entry.entry_id and entry.session_id == to_entry.session_id:
                    break
            else:
                raise KeyError(f"entry is not on this session's branch: {to_entry.entry_id}")
            if to_entry.session_id == session_id:
                metadata["leaf_entry_id"] = to_entry.entry_id
            else:
                metadata["leaf_entry_id"] = None
                metadata["root_entry_id"] = None
                metadata["inherited_parent_ref"] = to_entry.to_dict()
                on_branch = {to_entry.entry_id}
            chapters = metadata.get("chapters") or []
            metadata["chapters"] = [chapter for chapter in chapters if chapter.get("entry_id") in on_branch]
            self._atomic_write_json(self._metadata_path(session_id), metadata)
            return metadata.copy()

    def set_chapters(self, session_id: str, chapters: list[dict[str, Any]]) -> dict[str, Any]:
        """Replace the session's pinned chapters (entry id, title, time)."""

        with self._lock, exclusive_jsonl_lock(self._session_path(session_id)):
            metadata = self.get_metadata(session_id)
            metadata["chapters"] = [dict(chapter) for chapter in chapters]
            self._atomic_write_json(self._metadata_path(session_id), metadata)
            return metadata.copy()

    def update_metadata(self, session_id: str, **fields: Any) -> dict[str, Any]:
        """Set display fields (title, archived) and the conversation's permission
        grants (v1.9.1 "don't ask again"); the log itself is untouched."""

        allowed = {"title", "archived", "trashed", "permission_grants", "execution_mode", "execution_policy", "analysis_rewind",
                   "desktop_notifications"}
        unknown = set(fields) - allowed
        if unknown:
            raise ValueError(f"not editable: {sorted(unknown)}")
        with self._lock, exclusive_jsonl_lock(self._session_path(session_id)):
            metadata = self.get_metadata(session_id)
            for key, value in fields.items():
                if value is None:
                    metadata.pop(key, None)
                else:
                    metadata[key] = value
            self._atomic_write_json(self._metadata_path(session_id), metadata)
            return metadata.copy()

    def add_permission_grant(self, session_id: str, permission_class: str) -> None:
        with self._lock, exclusive_jsonl_lock(self._session_path(session_id)):
            metadata = self.get_metadata(session_id)
            grants = metadata.get("permission_grants") or []
            entry = {"class": permission_class}
            if entry not in grants:
                metadata["permission_grants"] = [*grants, entry]
                self._atomic_write_json(self._metadata_path(session_id), metadata)

    def branches_of(self, session_id: str) -> list[str]:
        """Sessions that continue from an entry of this one (fork children)."""

        return [
            str(metadata["session_id"])
            for metadata in self.list_metadata()
            if (metadata.get("inherited_parent_ref") or {}).get("session_id") == session_id
            and metadata.get("session_id") != session_id
        ]

    def delete_session(self, session_id: str) -> None:
        """Remove a conversation's log. Refused while a turn runs or while
        another conversation continues from it (it would lose its start)."""

        with (self._lock, session_tree_update(self.sessions_dir, (session_id,)),
              confirmed_log_removal(self._session_path(session_id), metadata=True)):
            self._refuse_pending_append(session_id)
            metadata = self.get_metadata(session_id)
            if metadata.get("status") == "running":
                raise ValueError("a turn is running; stop it before deleting the conversation")
            branches = self.branches_of(session_id)
            if branches:
                raise SessionHasBranchesError(branches)
        forget_session_log(self._session_path(session_id))

    def verified_line(self, session_id, *, entry_id=None, receipt=None) -> str | None:
        """Read one unambiguous WAL source after checking the whole log and its current branch."""
        if (entry_id is None) == (receipt is None):
            raise ValueError("Choose exactly one session entry or receipt identity")
        path = self._session_path(session_id)
        with self._lock, exclusive_jsonl_lock(path):
            self.get_metadata(session_id)
            index = _log_index(path)
            index.verify_headers()
            if entry_id is not None:
                positions = index.by_id.get(entry_id, ())
            else:
                positions = {*index.receipts.get(receipt[0], ()), *index.by_key.get(receipt, ())}
            if not positions:
                return None
            if len(positions) != 1:
                raise SessionAppendConflict("duplicate session record identity")
            position, = positions
            entry = _entry_header_at(index, position)
            if entry.session_id != session_id or len(index.by_id[entry.entry_id]) != 1:
                raise SessionAppendConflict("duplicate or foreign session entry")
            self._require_current(session_id, index, position)
            return index.line(position)

    def get_entry(self, ref: EntryRef, *, unique=False) -> SessionTreeEntry:
        with self._lock:
            index = _log_index(self._session_path(ref.session_id))
            return _entry_at(index, index.position(ref, first=True, unique=unique))

    def get_branch(
        self,
        session_id: str,
        *,
        leaf_entry_id: str | None = None,
        payload_entry_types: frozenset[str] | None = None,
    ) -> list[SessionTreeEntry]:
        """Return the resolved branch without copying ancestor entries.

        By default every payload is materialized as before. An explicit payload
        selection retains every branch position and envelope, with fresh empty
        payloads for other types; compaction anchors still resolve identically.
        """

        with self._lock:
            return [(_entry_at(index, position) if payload_entry_types is None
                     or index.meta[position][0] in payload_entry_types else _entry_header_at(index, position))
                    for index, position in self._branch_positions(session_id, leaf_entry_id)]

    def branch_stages(self, session_id, key, stage, *, header_only=False, first=False, unique=False):
        """Resolve exact active-branch occurrences, without decoding unrelated history."""
        identity = (key, stage)
        read = _entry_header_at if header_only else _entry_at
        result = []
        with self._lock:
            for index, position in self._branch_positions(session_id, None, unique=unique):
                if position in index.by_key.get(identity, ()):
                    result.append(read(index, position))
                    if first:
                        break
        return result

    def branch_stage(self, session_id: str, key: str, stage: str, *, header_only=False) -> SessionTreeEntry | None:
        """Resolve an append-once stage on this branch, including inherited ancestors."""
        items = self.branch_stages(session_id, key, stage, header_only=header_only, first=True)
        return items[0] if items else None

    def count_on_branch(self, session_id: str, *, entry_type: str, key: str) -> int:
        """Entries of ``entry_type`` appended with idempotency ``key`` on the current branch.

        Walks the branch on the log index; no payload is parsed.
        """

        with self._lock:
            return sum(1 for index, position in self._branch_positions(session_id, None)
                       if index.meta[position][0] == entry_type and index.meta[position][2] == key)

    def last_user_text(self, session_id):
        entry = self.last_user_entry(session_id)
        return entry.payload.get("content") if entry else None

    def last_user_entry(self, session_id):
        with self._lock:
            latest = None
            for index, position in self._branch_positions(session_id, None):
                header = index.header(position)
                legacy = _entry_at(index, position) if header is None else None
                if position in index.person or legacy and legacy.entry_type == "message" and legacy.payload.get("role") == "user":
                    latest = index, position
            return _entry_at(*latest) if latest else None

    def turn_entries(self, session_id, command_id, *, required=()):
        """Resolve checkpoints and any named recovery inputs in one active-branch snapshot."""
        with self._lock:
            entries = []
            for index, pos in self._branch_positions(session_id, None):
                header = index.header(pos) or _entry_at(index, pos)
                kind, _, key = index.meta[pos]
                if kind == "turn_state":
                    owner = index.checkpoints[pos] if pos in index.checkpoints else header.payload.get("command_id")
                    if key == command_id or owner == command_id:
                        entries.append(_entry_at(index, pos))
                elif (kind in {"turn_input", "tool_intent"} and header.session_id == session_id
                      and header.entry_id in required):
                    if len(index.by_id[header.entry_id]) != 1:
                        raise ValueError("Duplicate turn input or tool intent on the active branch")
                    entries.append(_entry_at(index, pos))
                elif (kind == "custom_message" and key == command_id and header.session_id == session_id
                      and pos in index.by_key.get((command_id, "idle_wrap_up"), ())):
                    entries.append(_entry_header_at(index, pos))
            return entries

    def operation_confirmations(self, session_id, *, operation_id, exclude_prefix):
        """Resolve only matching confirmations on the active branch of this session."""
        with self._lock:
            index = _log_index(self._session_path(session_id))
            matches = {i for i, (op, pid) in index.confirmations.items()
                       if op == operation_id and not pid.startswith(exclude_prefix)}
            if not matches:
                return []
            branch = self._branch_positions(session_id, None, local=index)
            return [_entry_at(item, pos).payload for item, pos in reversed(branch)
                    if item is index and pos in matches]

    def _branch_positions(self, session_id: str, leaf_entry_id: str | None, *, local=None, unique=False) -> list[tuple[LogIndex, int]]:
        """(log, line) of every branch entry, root first; the caller holds the lock."""

        metadata = self.get_metadata(session_id)
        leaf = leaf_entry_id or metadata.get("leaf_entry_id")
        current = EntryRef(session_id, leaf) if leaf else None
        if current is None and metadata.get("inherited_parent_ref"):
            current = EntryRef.from_dict(metadata["inherited_parent_ref"])
        indexes = {} if local is None else {session_id: local}
        positions = [(index, pos) for _, index, pos in self._ancestors(current, indexes, unique=unique)]
        positions.reverse()
        return positions

    def _ancestors(self, current, indexes, *, unique=False):
        visited: set[EntryRef] = set()
        while current is not None:
            if current in visited:
                raise ValueError("cycle detected in agent session tree")
            visited.add(current)
            index = indexes.get(current.session_id)
            if index is None:
                index = _log_index(self._session_path(current.session_id))
                indexes[current.session_id] = index
            position = index.position(current, unique=unique)
            yield current, index, position
            parent = index.meta[position][1]
            current = EntryRef.from_dict(parent) if parent else None

    def user_messages_since(self, head, stop):
        """Read user payloads between two cursors, detecting rewinds and inherited branches."""
        start = EntryRef.from_dict(head) if head else None
        end = EntryRef.from_dict(stop) if stop else None
        messages = []
        with self._lock:
            for ref, index, pos in self._ancestors(start, {}, unique=True):
                if ref == end:
                    return messages, True
                if index.headers[pos] is not None and pos not in index.person:
                    continue
                entry = _entry_at(index, pos)
                if entry.entry_type == "message" and entry.payload.get("role") == "user":
                    messages.append(entry)
        return messages, end is None

    def _read_entries(self, session_id: str) -> list[SessionTreeEntry]:
        index = _log_index(self._session_path(session_id))
        return [_entry_at(index, position) for position in range(len(index.offsets))]

    _atomic_append = staticmethod(append_line)

    @staticmethod
    def _atomic_write_json(path: Path, value: dict[str, Any]) -> None:
        raw = json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
        with journal_directory(path.parent) as folder:
            replace_document(folder, path.name, raw.encode("utf-8"))

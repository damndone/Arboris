"""Admission-gated FD-only persistence for predictive-research packets."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from itertools import islice
import hashlib
import json
import os
from pathlib import Path
import stat
from typing import Any
from uuid import uuid4

from .. import __version__
from ..domain import ArtifactRecord
from ..native_io import json_bytes
from ..artifact_index import locked_owner_index
from .schema import PayloadContractError, default_v1_prediction_registry
from .contracts import ContractError

_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_O_DIRECTORY = getattr(os, "O_DIRECTORY", 0)
_O_CLOEXEC = getattr(os, "O_CLOEXEC", 0)


def _safe_part(part: str) -> str:
    if not isinstance(part, str) or not part or part in {".", ".."} or "/" in part or "\\" in part:
        raise ContractError("PREDICTION_PERSISTENCE_PATH_INVALID", "persistence path contains an unsafe component")
    return part


def _json_bytes(payload: Any) -> bytes:
    try:
        encoded = json_bytes(payload, indent=2, ensure_ascii=False)
        if encoded is not None:
            return encoded
        return json.dumps(payload, indent=2, ensure_ascii=False).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ContractError("PREDICTION_PERSISTENCE_JSON_INVALID", "packet is not JSON serializable") from exc


def _json_chunks(payload: dict, *, batch_size: int = 2048):
    """Preserve pretty JSON bytes while encoding wide packet fields in bounded batches."""
    if not any(type(v) in (list, dict) and len(v) > batch_size for v in payload.values()):
        yield _json_bytes(payload)
        return
    yield b"{"
    for index, (key, value) in enumerate(payload.items()):
        yield (b",\n  " if index else b"\n  ") + _json_bytes(key) + b": "
        if type(value) not in (list, dict) or len(value) <= batch_size:
            yield _json_bytes(value).replace(b"\n", b"\n  ")
            continue
        mapping = isinstance(value, dict)
        yield b"{" if mapping else b"["
        items = iter(value.items()) if mapping else iter(value)
        for start in range(0, len(value), batch_size):
            batch = islice(items, batch_size)
            encoded = _json_bytes(dict(batch) if mapping else list(batch))
            yield (b",\n  " if start else b"\n  ") + encoded[2:-2].replace(b"\n", b"\n  ")
        yield b"\n  }" if mapping else b"\n  ]"
    yield b"\n}"


@dataclass(frozen=True)
class PredictionPacket:
    artifact_id: str
    path: tuple[str, str]
    artifact_type: str
    schema: str
    payload: dict
    inputs: list[str]


@dataclass
class PredictionPersistenceAdmission:
    """A short-lived run-root capability with no raw-path writes."""

    _root_fd: int

    @classmethod
    def admit(cls, run_root: Path) -> "PredictionPersistenceAdmission":
        if os.name != "posix" or not _O_DIRECTORY or not _O_NOFOLLOW or os.open not in os.supports_dir_fd:
            raise ContractError(
                "PREDICTION_PERSISTENCE_ADMISSION_REQUIRED",
                "predictive evidence persistence requires POSIX directory-FD support",
            )
        try:
            fd = os.open(os.fspath(run_root), os.O_RDONLY | _O_DIRECTORY | _O_NOFOLLOW | _O_CLOEXEC)
            if not stat.S_ISDIR(os.fstat(fd).st_mode):
                raise OSError
        except (OSError, ValueError) as exc:
            raise ContractError(
                "PREDICTION_PERSISTENCE_ADMISSION_REQUIRED",
                "run root could not be admitted as a pinned directory",
            ) from exc
        return cls(fd)

    def __enter__(self) -> "PredictionPersistenceAdmission":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        fd, self._root_fd = self._root_fd, -1
        if fd >= 0:
            os.close(fd)

    def _require_open(self) -> int:
        if self._root_fd < 0:
            raise ContractError("PREDICTION_PERSISTENCE_ADMISSION_REQUIRED", "persistence admission is closed")
        return self._root_fd

    def _directory(self, parts: Sequence[str], *, create: bool) -> int:
        current = self._require_open()
        opened: list[int] = []
        try:
            for raw_part in parts:
                part = _safe_part(raw_part)
                try:
                    child = os.open(
                        part,
                        os.O_RDONLY | _O_DIRECTORY | _O_NOFOLLOW | _O_CLOEXEC,
                        dir_fd=current,
                    )
                except FileNotFoundError:
                    if not create:
                        raise
                    os.mkdir(part, 0o700, dir_fd=current)
                    child = os.open(
                        part,
                        os.O_RDONLY | _O_DIRECTORY | _O_NOFOLLOW | _O_CLOEXEC,
                        dir_fd=current,
                    )
                if not stat.S_ISDIR(os.fstat(child).st_mode):
                    os.close(child)
                    raise OSError
                opened.append(child)
                current = child
            for fd in opened[:-1]:
                os.close(fd)
            return opened[-1] if opened else self._root_fd
        except (OSError, ValueError) as exc:
            for fd in reversed(opened):
                os.close(fd)
            raise ContractError(
                "PREDICTION_PERSISTENCE_PATH_INVALID",
                "predictive evidence path is not a regular directory tree",
            ) from exc

    def _close_children(self, directory_fd: int) -> None:
        if directory_fd != self._root_fd:
            os.close(directory_fd)

    def _atomic_write(self, parts: Sequence[str], chunks: Iterable[bytes]) -> str:
        if not parts:
            raise ContractError("PREDICTION_PERSISTENCE_PATH_INVALID", "persistence path cannot be empty")
        checked = tuple(_safe_part(part) for part in parts)
        parent_fd = self._directory(checked[:-1], create=True)
        temporary = f".{checked[-1]}.{uuid4().hex}.tmp"
        temp_fd: int | None = None
        published = False
        try:
            temp_fd = os.open(
                temporary,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | _O_NOFOLLOW | _O_CLOEXEC,
                0o600,
                dir_fd=parent_fd,
            )
            digest = hashlib.sha256()
            for chunk in chunks:
                digest.update(chunk)
                pending = memoryview(chunk)
                while pending:
                    written = os.write(temp_fd, pending)
                    if not written:
                        raise OSError("short packet write")
                    pending = pending[written:]
            os.fsync(temp_fd)
            os.replace(temporary, checked[-1], src_dir_fd=parent_fd, dst_dir_fd=parent_fd)
            published = True
            os.fsync(parent_fd)
            if not os.path.samestat(os.fstat(temp_fd), os.stat(checked[-1], dir_fd=parent_fd, follow_symlinks=False)):
                raise OSError("published packet was replaced")
            return digest.hexdigest()
        except (OSError, ValueError) as exc:
            raise ContractError(
                "PREDICTION_PERSISTENCE_WRITE_FAILED",
                "predictive evidence packet could not be persisted",
            ) from exc
        finally:
            if temp_fd is not None:
                os.close(temp_fd)
                if not published:
                    try:
                        os.unlink(temporary, dir_fd=parent_fd)
                    except FileNotFoundError:
                        pass
            self._close_children(parent_fd)

    def _read_json(self, relative_parts: Sequence[str]) -> Any:
        checked = tuple(_safe_part(part) for part in relative_parts)
        parent_fd = self._directory(checked[:-1], create=False)
        fd: int | None = None
        try:
            fd = os.open(
                checked[-1],
                os.O_RDONLY | _O_NOFOLLOW | _O_CLOEXEC,
                dir_fd=parent_fd,
            )
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                raise OSError
            with os.fdopen(fd, "rb", closefd=True) as handle:
                fd = None
                return json.loads(handle.read().decode("utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError, TypeError, ValueError) as exc:
            raise ContractError("PREDICTION_PERSISTENCE_INDEX_INVALID", "artifact index is not a valid JSON object") from exc
        finally:
            if fd is not None:
                os.close(fd)
            self._close_children(parent_fd)

    def write_packets(self, packets: Sequence[PredictionPacket]) -> None:
        """Validate the exact packets before writing and register their file digests in one index update."""
        registry = default_v1_prediction_registry()
        for packet in packets:
            validated = registry.validate(packet.payload)
            if validated["payload_schema"] != packet.schema or validated["schema_version"] != 1:
                raise PayloadContractError("ARTIFACT_PAYLOAD_CONTRACT_MISMATCH", "record contract does not match packet")
        with locked_owner_index(self._require_open()):
            index = self._read_json(("artifacts_index.json",))
            if not isinstance(index, dict) or not isinstance(index.get("artifacts"), list):
                raise PayloadContractError("ARTIFACT_INDEX_INVALID", "artifacts_index.json has no artifact list")
            for packet in packets:
                digest = self._atomic_write(packet.path, _json_chunks(packet.payload))
                record = ArtifactRecord(
                    artifact_id=packet.artifact_id,
                    path="/".join(packet.path),
                    artifact_type=packet.artifact_type,
                    step="prediction",
                    sha256=digest,
                    inputs=packet.inputs,
                    code_version=__version__,
                    payload_contract={"payload_schema": packet.schema, "schema_version": 1},
                )
                index["artifacts"].append(record.to_dict())
            self._atomic_write(("artifacts_index.json",), _json_chunks(index))

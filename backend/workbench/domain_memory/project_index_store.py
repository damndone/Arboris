"""FD-bound append-only storage for rebuildable MEM1 index revisions."""

from __future__ import annotations

import os

from .project_index_contract import ProjectContextIndex, ProjectIndexError
from .store import RecordJournal


class ProjectIndexStoreError(ProjectIndexError):
    """The index store cannot safely be opened or parsed."""


class ProjectIndexStoreConflict(ProjectIndexStoreError):
    """An index revision or content-addressed identity was reused incorrectly."""


def _query_id(value: str, field: str) -> str:
    if not isinstance(value, str) or not value or value in {".", ".."} or "/" in value or "\\" in value:
        raise ProjectIndexStoreError(f"{field} must be a path-safe id")
    return value


class ProjectContextIndexStore(RecordJournal):
    """Persist rebuildable project indexes under an already scoped directory."""

    name = "project-context-index"
    error = ProjectIndexStoreError
    key = "index"
    limit = 8 * 1024 * 1024
    records = {"project_context_index": ProjectContextIndex}

    def append(self, index: ProjectContextIndex) -> ProjectContextIndex:
        if not isinstance(index, ProjectContextIndex):
            raise ProjectIndexStoreError("index must be a ProjectContextIndex")
        with self._locked_directory() as directory_fd:
            records = self._read_locked(directory_fd)
            same_id = [record for record in records if record.index_id == index.index_id]
            if same_id:
                current = max(same_id, key=lambda item: item.revision)
                if current.revision == index.revision:
                    if current.content_hash != index.content_hash:
                        raise ProjectIndexStoreConflict("index revision is bound to another content hash")
                    return current
                if index.revision != current.revision + 1:
                    raise ProjectIndexStoreConflict("index revisions must be contiguous")
                if index.previous_index_hash != current.content_hash:
                    raise ProjectIndexStoreConflict("previous_index_hash does not match the current revision")
            elif index.revision != 1:
                raise ProjectIndexStoreConflict("a new index id must start at revision one")
            self._append_locked(directory_fd, index)
            return index

    def read(self, index_id: str) -> ProjectContextIndex:
        identifier = _query_id(index_id, "index_id")
        history = self.history(identifier)
        if not history:
            raise KeyError(f"unknown project context index: {identifier}")
        return history[-1]

    def history(self, index_id: str) -> tuple[ProjectContextIndex, ...]:
        identifier = _query_id(index_id, "index_id")
        with self._locked_directory() as directory_fd:
            return tuple(record for record in self._read_locked(directory_fd) if record.index_id == identifier)

    def latest(self, *, project_id: str, run_family_id: str) -> ProjectContextIndex | None:
        project = _query_id(project_id, "project_id")
        family = _query_id(run_family_id, "run_family_id")
        with self._locked_directory() as directory_fd:
            matching = [
                record
                for record in self._read_locked(directory_fd)
                if record.project_id == project and record.run_family_id == family
            ]
        if not matching:
            return None
        return max(matching, key=lambda item: (item.revision, item.content_hash))

    def clear(self) -> None:
        """Delete this derived cache journal; canonical facts remain untouched."""
        with self._locked_directory() as directory_fd:
            try:
                os.unlink(self.journal_path.name, dir_fd=directory_fd)
            except FileNotFoundError:
                return
            os.fsync(directory_fd)


__all__ = [
    "ProjectContextIndexStore",
    "ProjectIndexStoreConflict",
    "ProjectIndexStoreError",
]

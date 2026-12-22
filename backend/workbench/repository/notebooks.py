"""Project-scoped records and immutable source ownership shared by the GUI, CLI and Agent."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, fields, replace
from datetime import datetime, timezone
from pathlib import Path
from threading import RLock
from typing import Any, Callable, Iterator, Mapping, Sequence
from uuid import uuid4
from weakref import WeakValueDictionary

from ..lineage.workflow_source import ProjectionSource, reserve_dataset_upload_workflow_source
from ..lineage.run_family import RunFamilyStore
from ..lineage.upload_store import verify_upload
from ..jsonl_store import append_jsonl_atomic, iter_jsonl, read_jsonl


class NotebookOptionError(RuntimeError):
    """Base class. Subclasses pin a machine-readable `code`."""

    code = "NOTEBOOK_ERROR"
    status_code = 400

    def __init__(self, message: str, **details: Any) -> None:
        super().__init__(message)
        self.details: dict[str, Any] = dict(details)

    def to_dict(self) -> dict[str, Any]:
        return {"code": self.code, "message": str(self), "details": dict(self.details)}


class NotebookNotFound(NotebookOptionError):
    code = "NOTEBOOK_NOT_FOUND"
    status_code = 404


NOTEBOOK_SCHEMA_VERSION = "notebook.v1"
NOTEBOOK_DIRNAME = "notebooks"
NOTEBOOK_FILENAME = "notebook.jsonl"
OPTIONS_DIRNAME = "options"

RECORD_NOTEBOOK = "notebook"
RECORD_NOTEBOOK_STATE = "notebook_state"
@dataclass
class _ProjectLockHolder:
    lock: Any = field(default_factory=RLock)


_PROJECT_LOCKS: WeakValueDictionary[Path, _ProjectLockHolder] = WeakValueDictionary()
_PROJECT_LOCKS_GUARD = RLock()


def notebook_timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def notebook_component(value: str, *, label: str) -> str:
    if not value or Path(value).name != value or value.startswith("."):
        raise ValueError(f"{label} is not a safe path component: {value!r}")
    return value


def _project_lock_holder(project_root: Path) -> _ProjectLockHolder:
    """Return the weakly registered lock holder for one resolved project root."""

    with _PROJECT_LOCKS_GUARD:
        resolved_root = project_root.resolve()
        holder = _PROJECT_LOCKS.get(resolved_root)
        if holder is None:
            holder = _ProjectLockHolder()
            _PROJECT_LOCKS[resolved_root] = holder
        return holder


@dataclass(frozen=True)
class Notebook:
    """The stable identity. Run pointers are three distinct fields on purpose.

    spec §9.1 criterion 4: `active_head_run_id` (the committed head),
    `focused_run_id` (what the user is looking at) and `last_attempt_run_id`
    (the run that failed) answer different questions. Collapsing them is how a
    failed attempt ends up cited as a result.
    """

    notebook_id: str
    project_id: str
    run_family_id: str
    title: str
    created_by: str
    created_at: str
    active_head_run_id: str | None = None
    focused_run_id: str | None = None
    last_attempt_run_id: str | None = None
    analysis_contract: dict[str, Any] = field(default_factory=dict)
    user_focus: dict[str, Any] = field(default_factory=dict)
    available_capabilities: tuple[str, ...] = ()
    projection_key: str | None = None
    projection_source: ProjectionSource | None = None
    supersedes_notebook_id: str | None = None
    trace_id: str | None = None
    schema_version: str = NOTEBOOK_SCHEMA_VERSION

    def __post_init__(self) -> None:
        if self.projection_key is not None and (
            not isinstance(self.projection_key, str) or not self.projection_key
        ):
            raise ValueError("projection_key must be a nonempty string when supplied")
        if self.projection_source is not None and not isinstance(
            self.projection_source, ProjectionSource
        ):
            raise ValueError("projection_source must be a ProjectionSource when supplied")
        if (self.projection_key is None) != (self.projection_source is None):
            raise ValueError(
                "projection_key and projection_source must be supplied together"
            )
        if self.projection_key is not None:
            expected_key = f"default-projection:{self.run_family_id}"
            if self.projection_key != expected_key:
                raise ValueError(
                    f"projection_key must be exactly {expected_key!r} for its run family"
                )
        if self.supersedes_notebook_id is not None and (
            not isinstance(self.supersedes_notebook_id, str)
            or not self.supersedes_notebook_id
        ):
            raise ValueError("supersedes_notebook_id must be a nonempty string when supplied")

    def to_dict(self) -> dict[str, Any]:
        return {
            "record_type": RECORD_NOTEBOOK,
            "schema_version": self.schema_version,
            "notebook_id": self.notebook_id,
            "project_id": self.project_id,
            "run_family_id": self.run_family_id,
            "title": self.title,
            "created_by": self.created_by,
            "created_at": self.created_at,
            "active_head_run_id": self.active_head_run_id,
            "focused_run_id": self.focused_run_id,
            "last_attempt_run_id": self.last_attempt_run_id,
            "analysis_contract": dict(self.analysis_contract),
            "user_focus": dict(self.user_focus),
            "available_capabilities": list(self.available_capabilities),
            "projection_key": self.projection_key,
            "projection_source": (
                self.projection_source.to_dict() if self.projection_source else None
            ),
            "supersedes_notebook_id": self.supersedes_notebook_id,
        }

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "Notebook":
        return cls(
            notebook_id=str(value["notebook_id"]),
            project_id=str(value["project_id"]),
            run_family_id=str(value["run_family_id"]),
            title=str(value.get("title", "")),
            created_by=str(value.get("created_by", "")),
            created_at=str(value["created_at"]),
            active_head_run_id=value.get("active_head_run_id"),
            focused_run_id=value.get("focused_run_id"),
            last_attempt_run_id=value.get("last_attempt_run_id"),
            analysis_contract=dict(value.get("analysis_contract") or {}),
            user_focus=dict(value.get("user_focus") or {}),
            available_capabilities=tuple(value.get("available_capabilities") or ()),
            projection_key=value.get("projection_key"),
            projection_source=(
                ProjectionSource.from_dict(value["projection_source"])
                if value.get("projection_source") is not None
                else None
            ),
            supersedes_notebook_id=value.get("supersedes_notebook_id"),
            schema_version=str(value.get("schema_version", NOTEBOOK_SCHEMA_VERSION)),
        )


class NotebookRepository:
    """Append-only reader/writer. Knows nothing about validation or agents."""

    def __init__(self, project_root: Path | str, *, create: bool = True) -> None:
        self.project_root = Path(project_root)
        self.directory = self.project_root / NOTEBOOK_DIRNAME
        if create:
            self.directory.mkdir(parents=True, exist_ok=True)
        self._lock_holder = _project_lock_holder(self.project_root)
        self._lock = self._lock_holder.lock


    def notebook_dir(self, notebook_id: str) -> Path:
        return self.directory / notebook_component(notebook_id, label="notebook_id")

    def _notebook_path(self, notebook_id: str) -> Path:
        return self.notebook_dir(notebook_id) / NOTEBOOK_FILENAME

    @contextmanager
    def project_lock(self) -> Iterator[None]:
        """Hold this project's shared, in-process reentrant store lock."""

        with self._lock:
            yield

    def create_notebook(self, notebook: Notebook) -> Notebook:
        with self._lock:
            path = self._notebook_path(notebook.notebook_id)
            if path.exists() and read_jsonl(path):
                raise ValueError(f"notebook already exists: {notebook.notebook_id}")
            (path.parent / OPTIONS_DIRNAME).mkdir(parents=True, exist_ok=True)
            append_jsonl_atomic(path, notebook.to_dict())
            return notebook

    def ensure_default_projection(self, notebook: Notebook) -> Notebook:
        """Read/create a key-bound projection while holding the store lock."""

        if notebook.projection_key is None or notebook.projection_source is None:
            raise ValueError("default projections require projection_key and projection_source")
        with self._lock:
            for existing in self.list_notebooks():
                if existing.projection_key != notebook.projection_key:
                    continue
                if existing.projection_source != notebook.projection_source:
                    raise ValueError(
                        f"projection key {notebook.projection_key!r} is already bound "
                        "to a different source"
                    )
                if existing.run_family_id != notebook.run_family_id:
                    raise ValueError(
                        f"projection key {notebook.projection_key!r} is already bound "
                        "to a different run family"
                    )
                return existing
            return self.create_notebook(notebook)

    def ensure_dataset_default_projection(
        self,
        source: ProjectionSource,
        create_notebook: Callable[[], Notebook],
    ) -> Notebook:
        """Find an existing Dataset default before creating its pre-run family."""

        if source.kind != "dataset":
            raise ValueError("dataset default projection requires a dataset source")
        with self._lock:
            for existing in self.list_notebooks():
                if (
                    existing.projection_key is not None
                    and existing.projection_source == source
                ):
                    return existing
            return self.ensure_default_projection(create_notebook())

    def get_notebook(self, notebook_id: str) -> Notebook:
        with self._lock:
            records = self._notebook_records(notebook_id)
            return self._fold_notebook(records)

    @staticmethod
    def _fold_notebook(records):
        notebook = Notebook.from_dict(records[0])
        for record in records[1:]:
            if record.get("record_type") != RECORD_NOTEBOOK_STATE:
                continue
            notebook = replace(
                notebook,
                active_head_run_id=record.get(
                    "active_head_run_id", notebook.active_head_run_id
                ),
                focused_run_id=record.get("focused_run_id", notebook.focused_run_id),
                last_attempt_run_id=record.get(
                    "last_attempt_run_id", notebook.last_attempt_run_id
                ),
                user_focus=dict(record["user_focus"])
                if "user_focus" in record
                else notebook.user_focus,
                trace_id=record.get("trace_id", notebook.trace_id),
            )
        return notebook

    def list_notebooks(self) -> list[Notebook]:
        with self._lock:
            if not self.directory.is_dir():
                return []
            notebooks: list[Notebook] = []
            for entry in sorted(self.directory.iterdir()):
                if (entry / NOTEBOOK_FILENAME).is_file():
                    notebooks.append(self.get_notebook(entry.name))
            return notebooks

    def append_notebook_state(self, notebook_id: str, payload: Mapping[str, Any]) -> None:
        with self._lock:
            record = {
                "record_type": RECORD_NOTEBOOK_STATE,
                "recorded_at": notebook_timestamp(),
                **dict(payload),
            }
            append_jsonl_atomic(self._notebook_path(notebook_id), record)

    def _notebook_records(self, notebook_id: str) -> list[dict[str, Any]]:
        records = list(iter_jsonl(self._notebook_path(notebook_id), strict=True))
        if not records:
            raise NotebookNotFound(
                f"unknown notebook: {notebook_id}", notebook_id=notebook_id
            )
        return records

    def project_dataset(
        self, dataset: Mapping[str, Any] | ProjectionSource, *, created_by: str,
        title: str = "Analysis Notebook", available_capabilities: Sequence[str] | None = None,
    ) -> Notebook:
        source = (
            dataset
            if isinstance(dataset, ProjectionSource)
            else ProjectionSource.from_dict(dataset)
        )
        if source.kind != "dataset":
            raise ValueError("projection_source must be a dataset source")
        verify_upload(self.project_root, source.upload_sha256)
        source = reserve_dataset_upload_workflow_source(source)

        def create_dataset_notebook() -> Notebook:
            family = RunFamilyStore(self.project_root).create_family(
                project_id=self.project_root.name,
                created_by=created_by,
                origin="notebook",
            )
            return Notebook(
                notebook_id=f"nb_{uuid4().hex}",
                project_id=self.project_root.name,
                run_family_id=family.run_family_id,
                title=title,
                created_by=created_by,
                created_at=notebook_timestamp(),
                projection_key=f"default-projection:{family.run_family_id}",
                projection_source=source,
                available_capabilities=tuple(available_capabilities or ()),
            )

        return self.ensure_dataset_default_projection(source, create_dataset_notebook)


@dataclass(frozen=True)
class NotebookNote:
    note_id: str
    notebook_id: str
    text: str
    source_ref: str
    source_label: str
    created_at: str

    def to_dict(self) -> dict[str, str]:
        return asdict(self)


_NOTE_FIELDS = frozenset(field.name for field in fields(NotebookNote))


def _notes_path(store: NotebookRepository, notebook_id: str) -> Path:
    path = store.notebook_dir(notebook_id) / "notes.jsonl"
    if not path.resolve().is_relative_to(store.project_root.resolve()):
        raise ValueError("Notebook notes must stay inside their project")
    return path


def list_notes(store: NotebookRepository, notebook_id: str) -> list[NotebookNote]:
    with store.project_lock():
        store.get_notebook(notebook_id)
        notes = []
        for number, record in enumerate(read_jsonl(_notes_path(store, notebook_id)), start=1):
            if record.keys() != _NOTE_FIELDS or any(not isinstance(value, str) for value in record.values()):
                raise ValueError(f"Malformed Notebook note record {number}")
            notes.append(NotebookNote(**record))
        return notes


def save_note(
    store: NotebookRepository, notebook_id: str, *, text: str, source_ref: str, source_label: str,
) -> NotebookNote:
    """Validate this explicit user save once, then append the original passage."""

    with store.project_lock():
        store.get_notebook(notebook_id)
        if not text.strip() or len(text) > 20_000:
            raise ValueError("Note text must contain 1 to 20000 characters")
        if not source_label.strip() or len(source_label) > 500:
            raise ValueError("Note source label must contain 1 to 500 characters")
        if source_ref not in {
            f"narrative:{notebook_id}:title", f"narrative:{notebook_id}:plan",
        }:
            raise ValueError("Note source must identify a narrative entry in this Notebook")
        note = NotebookNote(
            note_id=f"note_{uuid4().hex}", notebook_id=notebook_id,
            text=text, source_ref=source_ref, source_label=source_label,
            created_at=datetime.now(timezone.utc).isoformat(),
        )
        append_jsonl_atomic(_notes_path(store, notebook_id), note.to_dict())
        return note

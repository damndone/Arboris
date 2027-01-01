"""Server-owned workflow pins for persisted runs and verified dataset uploads."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any, Mapping

from ..canonical import sha256_canonical

UPLOAD_SOURCE_RUN_MODE = "notebook_source"


def _require_pathless_string(value: object, *, label: str) -> str:
    if (
        not isinstance(value, str)
        or not value
        or value in {".", ".."}
        or "/" in value
        or "\\" in value
    ):
        raise ValueError(f"{label} must be a nonempty pathless string")
    return value


@dataclass(frozen=True)
class WorkflowSource:
    """Server-resolved raw source identity for a dataset-rooted Notebook.

    A dataset projection normally has no active Run head.  When it was started
    from a persisted Run, this small immutable pin preserves the actual raw
    dataset node that the server resolved at creation time.  It is an artifact
    identity, never a filesystem path or a client-supplied execution target.
    """

    run_id: str
    node_ref: str
    artifact_id: str
    source_sha256: str
    source_kind: str = "run_artifact"

    def __post_init__(self) -> None:
        _require_pathless_string(self.run_id, label="workflow_source.run_id")
        _require_pathless_string(self.node_ref, label="workflow_source.node_ref")
        _require_pathless_string(self.artifact_id, label="workflow_source.artifact_id")
        if self.source_kind not in {"run_artifact", "dataset_upload"}:
            raise ValueError(
                "workflow_source.source_kind must be 'run_artifact' or 'dataset_upload'"
            )
        if (
            not isinstance(self.source_sha256, str)
            or len(self.source_sha256) != 64
            or any(char not in "0123456789abcdef" for char in self.source_sha256)
        ):
            raise ValueError("workflow_source.source_sha256 must be a lowercase SHA-256 digest")

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "WorkflowSource":
        legacy_fields = {
            "run_id",
            "node_ref",
            "artifact_id",
            "source_sha256",
        }
        if not isinstance(value, Mapping):
            raise ValueError("workflow_source has invalid fields")
        fields = frozenset(value)
        if fields not in {
            frozenset(legacy_fields),
            frozenset({*legacy_fields, "source_kind"}),
        }:
            raise ValueError("workflow_source has invalid fields")
        return cls(
            run_id=value["run_id"],
            node_ref=value["node_ref"],
            artifact_id=value["artifact_id"],
            source_sha256=value["source_sha256"],
            source_kind=value.get("source_kind", "run_artifact"),
        )

    def to_dict(self) -> dict[str, str]:
        payload = {
            "run_id": self.run_id,
            "node_ref": self.node_ref,
            "artifact_id": self.artifact_id,
            "source_sha256": self.source_sha256,
        }
        if self.source_kind != "run_artifact":
            payload["source_kind"] = self.source_kind
        return payload


@dataclass(frozen=True)
class ProjectionSource:
    """The immutable, strict source of a default Notebook projection."""

    kind: str
    run_id: str | None = None
    upload_sha256: str | None = None
    filename: str | None = None
    sheet_names: tuple[str, ...] = ()
    workflow_source: WorkflowSource | None = None

    def __post_init__(self) -> None:
        if self.kind == "run":
            _require_pathless_string(self.run_id, label="projection_source.run_id")
            if (
                self.upload_sha256 is not None
                or self.filename is not None
                or self.sheet_names
                or self.workflow_source is not None
            ):
                raise ValueError("run projection_source cannot carry dataset fields")
            return
        if self.kind != "dataset":
            raise ValueError("projection_source.kind must be 'run' or 'dataset'")
        if self.run_id is not None:
            raise ValueError("dataset projection_source cannot carry run_id")
        _require_pathless_string(
            self.upload_sha256, label="projection_source.upload_sha256"
        )
        _require_pathless_string(self.filename, label="projection_source.filename")
        if not isinstance(self.sheet_names, tuple) or any(
            not isinstance(name, str) or not name for name in self.sheet_names
        ):
            raise ValueError(
                "projection_source.sheet_names must be a tuple of nonempty strings"
            )
        if self.workflow_source is not None and not isinstance(
            self.workflow_source, WorkflowSource
        ):
            raise ValueError("dataset workflow_source must be a WorkflowSource when supplied")

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "ProjectionSource":
        if not isinstance(value, Mapping):
            raise ValueError("projection_source must be a mapping")
        kind = value.get("kind")
        if kind == "run":
            if set(value) != {"kind", "run_id"}:
                raise ValueError("run projection_source must contain only kind and run_id")
            return cls(kind="run", run_id=value["run_id"])
        if kind == "dataset":
            allowed = {
                "kind",
                "upload_sha256",
                "filename",
                "sheet_names",
                "workflow_source",
            }
            required = {"kind", "upload_sha256", "filename"}
            if set(value) - allowed or not required.issubset(value):
                raise ValueError("dataset projection_source has invalid fields")
            raw_sheet_names = value.get("sheet_names", ())
            if not isinstance(raw_sheet_names, (list, tuple)):
                raise ValueError("projection_source.sheet_names must be a list or tuple")
            return cls(
                kind="dataset",
                upload_sha256=value["upload_sha256"],
                filename=value["filename"],
                sheet_names=tuple(raw_sheet_names),
                workflow_source=(
                    WorkflowSource.from_dict(value["workflow_source"])
                    if value.get("workflow_source") is not None
                    else None
                ),
            )
        raise ValueError("projection_source.kind must be 'run' or 'dataset'")

    def to_dict(self) -> dict[str, Any]:
        if self.kind == "run":
            return {"kind": "run", "run_id": self.run_id}
        payload = {
            "kind": "dataset",
            "upload_sha256": self.upload_sha256,
            "filename": self.filename,
            "sheet_names": list(self.sheet_names),
        }
        if self.workflow_source is not None:
            payload["workflow_source"] = self.workflow_source.to_dict()
        return payload


def dataset_workflow_source_pin(source: ProjectionSource) -> dict[str, dict[str, str]] | None:
    """Return the exact execution pin for one server-resolved dataset source.

    The pin is intentionally derived from immutable provenance fields instead
    of accepting a Notebook active head.  A dataset-rooted Notebook may have
    several resulting model branches and therefore no single head to pretend
    is the source of all work.
    """

    workflow_source = source.workflow_source if source.kind == "dataset" else None
    if workflow_source is None:
        return None
    target = {
        "run_id": workflow_source.run_id,
        "node_ref": workflow_source.node_ref,
        "artifact_id": workflow_source.artifact_id,
    }
    identity = {
        "schema_version": "notebook-workflow-source/v1",
        "target": target,
        "source_sha256": workflow_source.source_sha256,
    }
    return {
        "target": target,
        "preconditions": {
            "context_version": "notebook-workflow-source/v1",
            "context_fingerprint": "nbsrc1:" + sha256_canonical(identity),
            "active_head_run_id": workflow_source.run_id,
            "owner_resolution": "dataset_projection_source",
        },
    }


def reserve_dataset_upload_workflow_source(source: ProjectionSource) -> ProjectionSource:
    """Bind an upload projection to a future server-owned raw-source identity."""

    if source.kind != "dataset":
        raise ValueError("only a dataset projection may reserve an upload source")
    if source.workflow_source is not None:
        return source
    identity = {
        "schema_version": "notebook-upload-workflow-source/v1",
        "upload_sha256": source.upload_sha256,
        "filename": source.filename,
        "sheet_names": list(source.sheet_names),
    }
    run_id = "notebook_source_" + str(sha256_canonical(identity))[:24]
    return replace(
        source,
        workflow_source=WorkflowSource(
            run_id=run_id,
            node_ref="stage:raw",
            artifact_id=f"raw_{source.filename}",
            source_sha256=str(source.upload_sha256),
            source_kind="dataset_upload",
        ),
    )


def workflow_source_pin(context) -> dict[str, dict[str, str]] | None:
    """Only a unique registered raw table or a server-bound dataset may supply a workflow."""
    raw_sources = [
        item
        for item in context.bounded_lineage
        if item.get("kind") == "dataset_stage"
        and item.get("stage") == "source"
        and all(
            isinstance(item.get(field), str) and item[field]
            for field in ("node_id", "workflow_artifact_id", "context_fingerprint")
        )
    ]
    if context.active_head_run_id and len(raw_sources) == 1:
        source = raw_sources[0]
        return {
            "target": {
                "run_id": context.active_head_run_id,
                "node_ref": source["node_id"],
                "artifact_id": source["workflow_artifact_id"],
            },
            "preconditions": {
                "context_version": "node-operation-context/v1",
                "context_fingerprint": source["context_fingerprint"],
                "active_head_run_id": context.active_head_run_id,
                "owner_resolution": "single_candidate",
            },
        }
    elif isinstance(context.projection_source, Mapping):
        try:
            return dataset_workflow_source_pin(ProjectionSource.from_dict(context.projection_source))
        except (TypeError, ValueError):
            return None
    return None

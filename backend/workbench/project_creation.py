"""The declared ``project.create`` operation.

The GUI's New project dialog (``POST /projects``), the CLI's ``create`` command
and the Agent's ``create_project`` tool all validate through
``validate_project_request`` and create through ``run_project_create``.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .projects import Project, create_project

PROJECT_CREATE_OPERATION_ID = "project.create"

PROJECT_CREATE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["parent", "name"],
    "properties": {
        "parent": {
            "type": "string",
            "minLength": 1,
            "description": "Absolute folder that will hold the new project folder.",
        },
        "name": {
            "type": "string",
            "minLength": 1,
            "description": "Name of the project folder; no path separators.",
        },
    },
    "additionalProperties": False,
}


class ProjectRequestError(ValueError):
    """A project request the operation refuses, with the field it concerns."""

    def __init__(self, message: str, details: dict[str, Any] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details = dict(details or {})


@dataclass(frozen=True)
class ProjectCreateRequest:
    parent: Path
    name: str

    @property
    def root(self) -> Path:
        return self.parent / self.name


def validate_project_request(parent: str, name: str) -> ProjectCreateRequest:
    """The one validation every caller of ``project.create`` goes through."""

    parent_raw = parent.strip()
    name = name.strip()
    if not parent_raw:
        raise ProjectRequestError("Project parent path is required.", {"field": "parent"})
    if not name:
        raise ProjectRequestError("Project name is required.", {"field": "name"})
    if "/" in name or "\\" in name:
        raise ProjectRequestError("Project name must not contain path separators.", {"field": "name"})
    if name in {".", ".."}:
        raise ProjectRequestError("Project name must be a real directory name.", {"field": "name"})
    resolved_parent = Path(parent_raw).expanduser()
    if not resolved_parent.is_absolute():
        raise ProjectRequestError(
            "Project parent path must be absolute.", {"field": "parent", "parent": parent_raw}
        )
    return ProjectCreateRequest(parent=resolved_parent, name=name)


def run_project_create(request: ProjectCreateRequest) -> Project:
    try:
        return create_project(request.parent, request.name)
    except OSError as exc:
        raise ProjectRequestError(
            "Cannot create project at parent path.",
            {"parent": str(request.parent), "reason": str(exc)},
        ) from exc

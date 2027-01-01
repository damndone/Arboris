"""Projects and standalone uploads."""

from __future__ import annotations

from typing import Any, Literal

from typing_extensions import TypedDict

from .common import RunLabels


class ProjectCreated(TypedDict):
    project_root: str


class UploadStored(TypedDict):
    sha256: str
    filename: str


class PreviewSummary(TypedDict):
    obs: int
    unique: int
    mean: int | float | str | None
    std: float | None


class StatisticalUploadPreview(TypedDict):
    sample_summary: dict[str, PreviewSummary]
    columns: list[str]
    column_types: dict[str, Literal["number", "date", "text"]]
    rows: list[dict[str, Any]]
    total_rows: int
    labels: RunLabels
    sheet_names: list[str]
    selected_sheet: str | None

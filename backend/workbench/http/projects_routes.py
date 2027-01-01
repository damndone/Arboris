"""Project + capabilities + standalone-upload routes.

``GET /capabilities`` · ``POST /projects`` · ``POST /uploads``.

Extracted from ``api.py`` in v1.6.10 (D1 decomposition, Phase 4).
"""
from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, File, Form, UploadFile
from pydantic import BaseModel

from ..api_errors import ERROR_INVALID_PATH, WorkbenchAPIError
from ..config import load_config
from ..engine.capabilities import build_capabilities
from ..lineage.upload_store import store_upload_bytes
from ..project_creation import ProjectRequestError, run_project_create, validate_project_request
from ..repository.run_repository import _resolve_project_runs_dir
from ..services.run_service import _read_upload_bytes
from ..services.system_appearance import detect_system_appearance
from ._deps import BYTES_PER_GB
from .responses.projects import ProjectCreated, StatisticalUploadPreview, UploadStored
from .responses.system import Capabilities, SystemAppearance
from .typed_routes import TypedAPIRoute

router = APIRouter(route_class=TypedAPIRoute)


class ProjectRequest(BaseModel):
    parent: str
    name: str


@router.get("/capabilities")
def capabilities_endpoint() -> Capabilities:
    return build_capabilities()


@router.get("/system/appearance")
def system_appearance_endpoint() -> SystemAppearance:
    """Expose only the local host's light/dark preference.

    The frontend consumes this endpoint only on loopback hosts. Remote clients
    continue to use their own browser ``prefers-color-scheme`` signal.
    """

    return detect_system_appearance()


@router.post("/projects")
def create_project_endpoint(request: ProjectRequest) -> ProjectCreated:
    try:
        project = run_project_create(validate_project_request(request.parent, request.name))
    except ProjectRequestError as exc:
        raise WorkbenchAPIError(
            status_code=422, code=ERROR_INVALID_PATH, message=exc.message, details=exc.details,
        ) from exc
    return {"project_root": str(project.root)}


@router.post("/uploads")
async def upload_dataset_endpoint(
    project_root: str = Form(...),
    file: UploadFile = File(...),
) -> UploadStored:
    """v1.6.8 genesis: standalone content-addressable upload.

    Files persist server-side from wizard step 1 so genesis draft chains
    fully rehydrate after reload (same store POST /runs uses internally).
    """
    _resolve_project_runs_dir(project_root)  # 404 PROJECT_NOT_FOUND for bogus roots
    root = Path(project_root)
    config = load_config(root / "config.yml")
    max_upload_bytes = int(config.max_single_file_gb * BYTES_PER_GB)
    try:
        data = await _read_upload_bytes(file, max_upload_bytes)
    finally:
        await file.close()
    filename = Path(file.filename or "upload.csv").name
    sha = store_upload_bytes(root, data, filename=filename)
    return {"sha256": sha, "filename": filename}


PREVIEW_ROW_LIMIT = 5000


@router.post("/uploads/preview")
async def preview_upload(
    project_root: str = Form(...),
    file: UploadFile = File(...),
    sheet_name: str | None = Form(default=None),
    transpose: bool = Form(default=False),
) -> StatisticalUploadPreview:
    """Preview the first rows of an upload as the run will import them.

    CSV, Excel, Parquet and SQLite are read by the import's own reader in a child process the
    server stops after a time limit; SPSS/Stata also return their labels. The
    total row count is the whole file's.
    """

    import asyncio
    import tempfile

    from ..tabular_io import (
        StatisticalFileError,
        read_statistical_labels,
        read_upload,
        statistical_format,
        statistical_row_count,
    )
    from .. import upload_preview

    _resolve_project_runs_dir(project_root)
    filename = Path(file.filename or "").name
    suffix = Path(filename).suffix.lower()
    fmt = statistical_format(filename)
    if fmt is None and suffix not in upload_preview.TABULAR_SUFFIXES:
        raise WorkbenchAPIError(
            status_code=422,
            code="UPLOAD_PREVIEW_UNSUPPORTED",
            message="Preview reads CSV, Excel, Parquet, SQLite, SPSS and Stata files.",
            details={"filename": filename},
        )
    config = load_config(Path(project_root) / "config.yml")
    try:
        data = await _read_upload_bytes(file, int(config.max_single_file_gb * BYTES_PER_GB))
    finally:
        await file.close()
    with tempfile.TemporaryDirectory(prefix="workbench-preview-") as directory:
        path = Path(directory) / f"upload{suffix}"
        path.write_bytes(data)
        if fmt is None:
            try:
                return await asyncio.to_thread(
                    upload_preview.run_preview, path, sheet_name=sheet_name or None, transpose=transpose,
                    row_limit=PREVIEW_ROW_LIMIT, max_rows=config.max_rows, max_sheets=config.max_excel_sheets,
                ) | {"labels": {}}
            except upload_preview.PreviewTimeout as exc:
                raise WorkbenchAPIError(status_code=422, code="UPLOAD_PREVIEW_TIMEOUT", message=str(exc),
                                        details={"filename": filename}) from exc
            except upload_preview.PreviewUnreadable as exc:
                raise WorkbenchAPIError(status_code=422, code="UPLOAD_PREVIEW_UNREADABLE", message=str(exc),
                                        details={"filename": filename}) from exc
        try:
            header = read_upload(path, nrows=0)
            frame = read_upload(path, nrows=PREVIEW_ROW_LIMIT)
            labels = read_statistical_labels(path, fmt)
            total_rows = statistical_row_count(path, fmt) or len(frame)
        except StatisticalFileError as exc:
            raise WorkbenchAPIError(
                status_code=422,
                code="UPLOAD_PREVIEW_UNREADABLE",
                message=str(exc),
                details={"filename": filename},
            ) from exc
    return {
        "columns": [str(column) for column in header.columns],
        **upload_preview.preview_columns(frame, labels.get("user_missing_values")),
        "rows": upload_preview.json_rows(frame),
        "total_rows": total_rows,
        "labels": labels,
        "sheet_names": [],
        "selected_sheet": None,
    }

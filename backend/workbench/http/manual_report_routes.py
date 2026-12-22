"""Provider-independent manual report draft, revisions, history and export."""
from typing import Annotated, Literal

from fastapi import APIRouter
from fastapi.responses import Response
from filelock import Timeout

from ..services.workflow import WorkflowExecutionError
from ..api_errors import WorkbenchAPIError
from ..egress import EgressPolicyError
from ..report_source_editor import ReportSourceError
from ..repository.run_repository import _resolve_run_root
from ..services.manual_reports import (
    ManualReportRequest, build_manual_report_draft, export_manual_report,
    list_manual_reports, save_manual_report, SourceEditionRequest, TexPreviewRequest,
    open_source_document, save_source_document, preview_source_pdf, export_source_tex, review_source_citations,
)
from .responses.manual_reports import ManualReportDraft, ManualReportHistory, ManualReportSaved, SourceDocument, SourceEditionInfo, SourceCitationReview
from .typed_routes import MediaType, TypedAPIRoute

router = APIRouter(route_class=TypedAPIRoute)


def _invoke(function, *args):
    try:
        return function(*args)
    except (WorkbenchAPIError, EgressPolicyError):
        raise
    except ReportSourceError as exc:
        status = {"REPORT_SOURCE_CONFLICT": 409, "REPORT_COMPILER_BUSY": 429, "REPORT_COMPILER_UNAVAILABLE": 503}.get(exc.code, 422)
        raise WorkbenchAPIError(status_code=status, code=exc.code, message=str(exc)) from exc
    except Timeout as exc:
        raise WorkbenchAPIError(status_code=409, code="MANUAL_REPORT_BUSY", message="Another report write is in progress.") from exc
    except (OSError, ValueError, TypeError, KeyError, WorkflowExecutionError) as exc:
        raise WorkbenchAPIError(status_code=422, code="MANUAL_REPORT_INVALID", message="Report evidence or content could not be validated.") from exc


@router.get("/runs/{run_id}/manual-reports/draft")
def manual_report_draft(run_id: str, project_root: str) -> ManualReportDraft:
    return _invoke(build_manual_report_draft, _resolve_run_root(project_root, run_id))


@router.post("/runs/{run_id}/manual-reports")
def manual_report_save(run_id: str, project_root: str, request: ManualReportRequest) -> ManualReportSaved:
    return _invoke(save_manual_report, _resolve_run_root(project_root, run_id), request)


@router.get("/runs/{run_id}/manual-reports")
def manual_report_history(run_id: str, project_root: str) -> ManualReportHistory:
    return {"reports": _invoke(list_manual_reports, _resolve_run_root(project_root, run_id))}


@router.get("/runs/{run_id}/manual-reports/{report_id}/export")
def manual_report_export(
    run_id: str, report_id: str, project_root: str,
    format: Literal["html", "docx", "tex", "pdf-print"] = "html",
) -> Annotated[Response, MediaType("application/octet-stream")]:
    content, media, filename = _invoke(export_manual_report, _resolve_run_root(project_root, run_id), report_id, format)
    return Response(content, media_type=media, headers={"Content-Disposition": f'attachment; filename="{filename}"'})


@router.get("/runs/{run_id}/report-sources/{kind}/{report_id}")
def read_report_source(run_id: str, kind: Literal["manual", "ai"], report_id: str, project_root: str,
                       format: Literal["markdown", "html", "tex"]) -> SourceDocument:
    return _invoke(open_source_document, _resolve_run_root(project_root, run_id), kind, report_id, format)


@router.post("/runs/{run_id}/report-sources/{kind}/{report_id}")
def save_report_source(run_id: str, kind: Literal["manual", "ai"], report_id: str, project_root: str,
                       request: SourceEditionRequest) -> SourceEditionInfo:
    return _invoke(save_source_document, _resolve_run_root(project_root, run_id), kind, report_id, request)


@router.post("/runs/{run_id}/report-sources/{kind}/{report_id}/pdf/export")
def preview_report_source(run_id: str, kind: Literal["manual", "ai"], report_id: str, project_root: str,
                          request: TexPreviewRequest) -> Annotated[Response, MediaType("application/octet-stream")]:
    payload = _invoke(preview_source_pdf, _resolve_run_root(project_root, run_id), kind, report_id, request)
    return Response(payload, media_type="application/octet-stream", headers={
        "Cache-Control": "no-store", "Content-Disposition": 'attachment; filename="report.pdf"',
    })

@router.post("/runs/{run_id}/report-sources/{kind}/{report_id}/tex/export")
def export_report_source_tex(run_id: str, kind: Literal["manual", "ai"], report_id: str, project_root: str,
                             request: TexPreviewRequest) -> Annotated[Response, MediaType("application/octet-stream")]:
    payload = _invoke(export_source_tex, _resolve_run_root(project_root, run_id), kind, report_id, request)
    return Response(payload, media_type="application/octet-stream", headers={
        "Cache-Control": "no-store", "Content-Disposition": 'attachment; filename="report.tex.zip"',
    })


@router.post("/runs/{run_id}/report-sources/{kind}/{report_id}/citations")
def check_report_source_citations(run_id: str, kind: Literal["manual", "ai"], report_id: str, project_root: str,
                                  request: TexPreviewRequest) -> SourceCitationReview:
    return _invoke(review_source_citations, _resolve_run_root(project_root, run_id), kind, report_id, request)

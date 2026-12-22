from __future__ import annotations

from collections import Counter
from hashlib import sha256
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader

from . import native_io


def _history_summary(sections):
    from .services.operation_presentation import operation_title

    exceptions = Counter()
    unverified = 0
    for classification in ("pre_specified", "exploratory"):
        for row in sections.get(classification, ()):
            if row.get("verification") not in {"verified", "not_prespecified"}:
                unverified += 1
            status = row.get("status") or "unknown"
            if status != "completed":
                title = operation_title(row.get("operation_id", "")) or "Analysis step"
                exceptions[status.capitalize(), title] += 1
    return {"unverified": unverified, "exceptions": exceptions}


def _normalize_to_view_model(data: dict[str, Any]) -> dict[str, Any]:
    if data.get("research_specifications"):
        data = {**data, "history_summary": _history_summary(data["research_specifications"])}
    changes = []
    if data.get("observed_probability_changes"):
        from .report_research import composed_probability_rows

        changes = composed_probability_rows(data["observed_probability_changes"])
    if "critical_errors" in data:
        return {**data, "probability_change_rows": changes} if changes else data
    return {
        "title": data.get("title", "Econometrics Report"),
        "facts": data.get("facts", []),
        "critical_errors": [
            {"text": i.get("message", str(i)), "code": i.get("code", ""), "severity": i.get("severity", "")}
            for i in data.get("warnings", []) if isinstance(i, dict) and i.get("severity") == "BLOCKER"
        ],
        "warnings": [
            {"text": i.get("message", str(i)), "code": i.get("code", ""), "severity": i.get("severity", "")}
            for i in data.get("warnings", []) if isinstance(i, dict) and i.get("severity") == "WARNING"
        ],
        "cautions": [
            {"text": i.get("message", str(i)), "code": i.get("code", ""), "severity": i.get("severity", "")}
            for i in data.get("warnings", []) if isinstance(i, dict) and i.get("severity") == "CAUTION"
        ],
        "system_notes": [
            {"text": i.get("message", str(i)), "code": i.get("code", ""), "severity": i.get("severity", "")}
            for i in data.get("warnings", []) if isinstance(i, dict) and i.get("severity") == "INFO"
        ],
        "coefficient_interpretations": [
            {"text": c.get("claim", ""), "variable": "", "interpretation_guide": "standard"}
            for c in data.get("claims", [])
        ],
        "causal_caution": "",
        "descriptive_stats": data.get("descriptive_stats"),
        "exploration": data.get("exploration"),
        "specification_curve": data.get("specification_curve"),
        "research_review": data.get("research_review"),
        "research_specifications": data.get("research_specifications"),
        "history_summary": data.get("history_summary"),
        "research_review_rows": data.get("research_review_rows"),
        "statistical_tests": data.get("statistical_tests"),
        "statistical_evidence": data.get("statistical_evidence"),
        "regression_table": data.get("regression_table"),
        "probability_change_rows": changes,
        "model_family_evidence": data.get("model_family_evidence"),
        "model_diagnostics": data.get("diagnostics", {}),
        "model_quality": None,
    }


def render_html_report(
    view_model: dict[str, Any],
    run_root: Path,
    *,
    filename: str = "report.html",
    artifact_id: str = "report_html",
    inputs: list[str] | tuple[str, ...] = (),
) -> Path:
    from .services.workflow_runtime_parts.artifacts import product_publication, publish_result

    if not filename or Path(filename).name != filename or not filename.endswith(".html") or "\\" in filename:
        raise ValueError("A report needs a local HTML filename")
    reports_dir = run_root / "reports"

    environment = Environment(
        loader=FileSystemLoader(Path(__file__).parent / "templates"),
        autoescape=True,
    )
    # tojson embeds the whole model-family evidence: 40 MB for a 200,000-row Cox model.
    environment.policies["json.dumps_function"] = native_io.dumps
    if view_model.get("report_kind") == "arma_garch":
        template = environment.get_template("arma_garch_report.html.j2")
        rendered_view_model = view_model
    else:
        template = environment.get_template("report.html.j2")
        rendered_view_model = _normalize_to_view_model(view_model)
        tables = (rendered_view_model.get("exploration") or {}).get("tables")
        if tables:
            from .report_event_figure import event_figure_axes

            rendered_view_model = {**rendered_view_model, "event_axes": event_figure_axes(tables)}
    raw = template.render(view_model=rendered_view_model).encode("utf-8")
    with product_publication(run_root) as records:
        if filename == "report.html":
            if artifact_id == "report_html" and not inputs and any(r.get("artifact_id") == artifact_id for r in records):
                digest = sha256(raw).hexdigest()
                if not any(r.get("artifact_id") == artifact_id and r.get("sha256") == digest for r in records):
                    artifact_id = f"report_html_{digest}"
            if any(r.get("path") == "reports/report.html" and r.get("artifact_id") != artifact_id for r in records):
                filename = f"report-{sha256(artifact_id.encode()).hexdigest()}.html"
        html_path = reports_dir / filename
        publish_result(run_root, records, artifact_id, html_path, "report", "reporting", list(inputs), raw)
    return html_path

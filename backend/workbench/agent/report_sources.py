"""Validate the evidence referenced by a proposed plan."""
from ..contracts.common.errors import WorkflowExecutionError
from ..services.report_sources import (
    MAX_EVIDENCE_ROWS, check_report_references, collect_report_sources, evidence_shares as _shares,
    probability_change_scalars as _probability_change_scalars,
)


def validate_plan_report_sources(root, target, ordered_steps):
    """Check the existing or earlier workflow evidence a plan report can consume."""
    from ..analysis_ledger import step_category

    has_earlier_results = False
    for step in ordered_steps:
        operation_id = step["operation_id"]
        if operation_id != "report.compose":
            has_earlier_results |= step_category(operation_id) in {"model", "inferential", "descriptive", "data_change"}
            continue
        spec = step["spec"]
        refs = spec.get("result_refs")
        curve = spec.get("specification_curve")
        review = spec.get("research_review")
        if not (has_earlier_results or refs or curve or review):
            raise WorkflowExecutionError(
                f"Report step {step['step_id']} needs verified result_refs or earlier evidence-producing workflow steps."
            )
        if refs:
            collect_report_sources(root, target, refs)
        if curve:
            from ..services.specification_curves import read_curve_snapshot

            read_curve_snapshot(root, target, curve)
        if review:
            from ..services.report_reviews import read_review_receipts

            read_review_receipts(root, target, review)

"""Offer local research actions without recommending an estimator or granting execution."""

from __future__ import annotations


def next_actions(status: str) -> list[str]:
    if status == "awaiting_confirmation":
        return ["review_in_workbench"]
    if status == "completed":
        return ["inspect_evidence_in_workbench"]
    if status in {"failed", "refused", "cancelled"}:
        return ["inspect_failure_in_workbench"]
    return []


def inspection_actions(tool, view, offered):
    """Return candidate reads and proposal forms, never a claim of eligibility or a binding."""
    schema = view.get("data_schema")
    contract = tool == "inspect_operation_contract"
    choices = []
    if schema is not None and schema.get("available") is not True:
        choices.append("list_project_datasets")
    elif contract or schema is not None:
        choices.extend(("run_operation", "update_plan"))
        if not contract:
            choices.append("inspect_operation_contract")
    choices.append("inspect_request_details")
    return [name for name in choices if name in offered]

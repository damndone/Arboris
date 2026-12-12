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

"""Expose the HTML produced by the current question's confirmed, planned report step."""
from pathlib import Path

from .completion import report_missing_sources
from .operation_records import OperationRecordStore
from .plan_criteria import _human_confirmation, _upstream, _validated_record
from .proposals import ProposalStore


def question_report(root, session_id, plan, evidence, products):
    from .delivery import _latest_user_request, _question_command_ids

    planned = [s for s in plan.steps if "report.compose" in s.operation_ids]
    if len(planned) != 1 or planned[0].status != "done" or not planned[0].proposal_ref or not evidence.get("results"):
        return None
    latest = _latest_user_request(root, session_id, plan.task_requirements or {})
    if not latest or latest[0]["sha256"] != plan.delivery_request_sha256:
        return None
    original, entry, repo = latest
    commands = _question_command_ids(repo, session_id, plan.task_requirements, entry)
    ref = planned[0].proposal_ref
    root = Path(root)
    try:
        confirmed = ProposalStore(root / "workbench", create=False).latest_confirmation(ref.proposal_id)
        if (not confirmed or confirmed.status != "confirmed" or confirmed.command_id not in commands
                or confirmed.revision != ref.revision or confirmed.fingerprint != ref.fingerprint):
            return None
        record_id = OperationRecordStore._record_id(confirmed, command_id=confirmed.command_id)
        record, _, _ = _validated_record(root, record_id)
        if (record.proposal_id != ref.proposal_id or record.proposal_fingerprint != ref.fingerprint
                or record.agent_session_id != session_id or record.command_id != confirmed.command_id
                or not _human_confirmation(record)):
            return None
        reports = [s["step_id"] for s in record.changes["steps"] if s["operation_id"] == "report.compose"]
        if len(reports) != 1:
            return None
        _, state = _upstream(record, reports[0], {})
        run = record.target["run_id"]
        selected = [plan.completion["source"], *evidence["results"]]
        matches = []
        for artifact_id in state["artifact_ids"]:
            source = {"run_id": run, "artifact_id": artifact_id}
            product = products.load(source)
            if (product and product.artifact_type == "report" and product.suffix == ".html" and product.size_bytes
                    and not report_missing_sources(products, source, selected)):
                matches.append({**source, "sha256": product.sha256})
        if len(matches) == 1:
            return {"question_sha256": original["sha256"], "report": matches[0]}
    except (KeyError, OSError, TypeError, ValueError):
        return None
    return None


def published_report(payload):
    """Read only an error-free server-checked final. Withheld or withdrawn drafts have no link."""
    check = payload.get("completion_check")
    if not isinstance(check, dict):
        return None
    if (payload.get("role") == "assistant" and payload.get("stop_reason") == "stop"
            and not any(payload.get(k) for k in ("error", "numeric_check", "method_check", "tool_calls",
                                                 "review_pending", "review_revision", "completion_report_pending"))
            and check.get("scope") == "question" and check.get("status") == "requirements_met" and check.get("missing") == []):
        binding = check.get("saved_question_report")
        return binding.get("report") if isinstance(binding, dict) else None
    return None

"""Expose the HTML produced by the current question's confirmed, planned report step."""
from pathlib import Path

from .completion import report_missing_sources
from .operation_records import OperationRecordStore
from .completion_targets import computed_result
from .plan_criteria import _human_confirmation, _upstream, _validated_record, approved_plan_review
from .proposals import ProposalStore


def question_report(root, session_id, plan, evidence, products, *, request=None):
    """The report of a focused question whose requirements are met."""
    if not evidence.get("results"):
        return None
    return _step_report(root, session_id, plan, products, [plan.completion["source"], *evidence["results"]], request,
                        lambda record, asked: asked and _human_confirmation(record))


def interim_report(root, session_id, plan, products, *, request=None):
    """The report of a finished step while other required work is still missing."""
    if not plan.completion:
        return None
    approval, _, _ = approved_plan_review(root, plan)

    def allowed(record, asked):
        frozen = record.execution.get("research_specification") or {}
        return (asked and _human_confirmation(record)
                or approval is not None and approval["session_id"] == session_id
                and frozen.get("criteria_event_id") == approval["event_id"])

    source = plan.completion["source"]
    found = _step_report(root, session_id, plan, products, [source], request, allowed)
    if found is None or not any(computed_result(products, {"run_id": run_id, "artifact_id": artifact_id}, item)
                                for (run_id, artifact_id), item in products.ancestor_entries(found["report"]).items()):
        return None
    return found


def _step_report(root, session_id, plan, products, required, request, allowed):
    """The registered HTML of the plan's one report step, when its own request authorized it and its sources are intact."""
    from .delivery import DeliveryRequest, _question_command_ids

    planned = [s for s in plan.steps if "report.compose" in s.operation_ids]
    if len(planned) != 1 or planned[0].status != "done" or not planned[0].proposal_ref:
        return None
    latest = (request or DeliveryRequest(root, session_id, plan.task_requirements)).latest
    if not latest or latest[0]["sha256"] != plan.delivery_request_sha256:
        return None
    original, entry, repo = latest
    commands = _question_command_ids(repo, session_id, plan.task_requirements, entry)
    ref = planned[0].proposal_ref
    root = Path(root)
    try:
        confirmed = ProposalStore(root / "workbench", create=False).latest_confirmation(ref.proposal_id)
        if (not confirmed or confirmed.status != "confirmed"
                or confirmed.revision != ref.revision or confirmed.fingerprint != ref.fingerprint):
            return None
        record_id = OperationRecordStore.record_id_for(confirmed)
        record, _, _ = _validated_record(root, record_id)
        if (record.proposal_id != ref.proposal_id or record.proposal_fingerprint != ref.fingerprint
                or record.agent_session_id != session_id or record.command_id != confirmed.command_id
                or not allowed(record, confirmed.command_id in commands)):
            return None
        reports = [s["step_id"] for s in record.changes["steps"] if s["operation_id"] == "report.compose"]
        if len(reports) != 1:
            return None
        _, state = _upstream(record, reports[0], {}, scientific=False)
        run = record.target["run_id"]
        matches = []
        for artifact_id in state["artifact_ids"]:
            source = {"run_id": run, "artifact_id": artifact_id}
            product = products.load(source)
            if (product and product.artifact_type == "report" and product.suffix == ".html" and product.size_bytes
                    and not report_missing_sources(products, source, required)):
                matches.append({**source, "sha256": product.sha256})
        if len(matches) == 1:
            return {"question_sha256": original["sha256"], "report": matches[0]}
    except (KeyError, OSError, TypeError, ValueError):
        return None
    return None


def published_report(payload):
    """Read only an error-free server-checked final. Withheld or withdrawn drafts have no link."""
    check = payload.get("completion_check")
    if (not isinstance(check, dict) or payload.get("role") != "assistant" or payload.get("stop_reason") != "stop"
            or any(payload.get(k) for k in ("error", "numeric_check", "method_check", "tool_calls",
                                            "review_pending", "review_revision", "completion_report_pending"))):
        return None
    if check.get("scope") == "question" and check.get("status") == "requirements_met" and check.get("missing") == []:
        binding = check.get("saved_question_report")
        return binding.get("report") if isinstance(binding, dict) else None
    if check.get("status") == "partial" and (payload.get("analysis_completion") or {}).get("status") == "partial":
        binding = check.get("interim_report")
        return {**binding["report"], "interim": True} if isinstance(binding, dict) else None
    return None

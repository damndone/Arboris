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


def selected_report_output(products, record, state, source, refs):
    """Verify the exact approved selection against the collection registered as input to the HTML."""
    from .plan_criteria import _report_output

    run = record.target["run_id"]
    artifacts = [{"run_id": run, "artifact_id": name} for name in state["artifact_ids"]]
    html, = [ref for ref in artifacts if (v := products.load(ref)) and v.artifact_type == "report"
             and v.suffix == ".html"]
    collection, = [v for ref in artifacts if (v := products.load(ref)) and v.artifact_type == "report_collection"
                   and ref["artifact_id"] in products.load(html).inputs]
    pins = [{**ref, "sha256": products.load(ref).sha256} for ref in refs]
    if (collection.payload["workflow_id"] != record.execution["workflow_id"]
            or collection.payload["workflow_plan_fingerprint"] != record.execution["workflow_plan_fingerprint"]
            or pins != collection.payload["result_sources"]):
        raise ValueError("approved_report_selection_unverified")
    report, = _report_output(products, record, state, [html], source, {"results": [source, *refs]})
    return report


def selected_report_covers_evidence(root, session_id, plan, products, report, refs, evidence):
    from .completion_effect_candidates import effect_fit_candidates

    selected = [ref for key in ("models", "diagnostics", "sensitivity", "results") for ref in (evidence or {}).get(key, [])]
    missing = report_missing_sources(products, report, selected)
    if not missing:
        return True
    sources = {(ref["run_id"], ref["artifact_id"]) for ref in refs if ref.get("role") == "diagnostic"}
    fits = {(o["model"]["run_id"], o["model"]["artifact_id"]) for o in effect_fit_candidates(root, session_id, plan, products)
            if (d := o.get("diagnostic")) and (d["run_id"], d["artifact_id"]) in sources}
    direct = [ref for key in ("models", "diagnostics", "sensitivity") for ref in (evidence or {}).get(key, [])]
    return all(ref not in direct and (ref["run_id"], ref["artifact_id"]) in fits for ref in missing)


def selected_question_report(root, session_id, plan, products, checked):
    from ..engine.capabilities import MODEL_UI_META
    from .completion_effect_candidates import effect_fit_candidates
    from .delivery import _latest_user_request
    from .plans import PlanStore

    current = PlanStore(Path(root) / "workbench").current(session_id)
    if not current or (current.plan_id, current.version) != (plan.plan_id, plan.version):
        return None
    definitions = [d for d in plan.completion.get("requirements", []) if d["operation"]["operation_id"] == "report.compose"
                   and (d["operation"]["spec"].get("result_refs") or d["operation"]["spec"].get("required_steps"))]
    if len(definitions) != 1:
        return None
    definition, = definitions
    if not any(v["operation_id"] == "report.compose" and v["step_id"] == definition["operation"]["step_id"]
               for v in checked.get("verified_proposal_outputs", [])):
        return None
    rows = [row for row in checked["requirements"] if row["id"] == definition["id"] and row["status"] == "verified"]
    latest = _latest_user_request(root, session_id, plan.task_requirements or {})
    if len(rows) != 1 or len(rows[0]["verified_artifacts"]) != 1 or not latest or latest[0]["sha256"] != plan.delivery_request_sha256:
        return None
    estimates = []
    selected = definition["operation"]["spec"].get("result_refs", [])
    if not selected:
        return {"report": rows[0]["verified_artifacts"][0], "question_sha256": latest[0]["sha256"]}
    for option in effect_fit_candidates(root, session_id, plan, products):
        diagnostic = option.get("diagnostic") or {}
        if any(ref.get("role") == "diagnostic" and all(diagnostic.get(k) == ref.get(k) for k in ("run_id", "artifact_id"))
               for ref in selected):
            artifact = products.load(option["model"])
            estimate = products.model(option["model"], artifact)["coefficients"]["ATT"]["estimate"]
            target = {"estimand": "ATT", "outcome": option["specification"]["outcome"],
                      "treatment": option["specification"]["cohort_col"]}
            label = MODEL_UI_META.get(option["method"], {}).get("label", option["method"])
            estimates.append({"method": label, "estimand": "ATT", "estimate": estimate, "target": target})
    return {"status": "delivered", "report": rows[0]["verified_artifacts"][0], "question_sha256": latest[0]["sha256"], "estimates": estimates}


def covers_saved_comparison(plan, report, checked):
    from .completion_targets import contract_targets

    contract = plan.completion
    definitions = contract.get("requirements") or []
    if (contract.get("scope") != "question" or not (plan.task_requirements or {}).get("follow_up_to") or contract.get("playbooks")
            or len(definitions) != 1 or checked.get("status") != "requirements_met"
            or len(plan.steps) != 1 or plan.steps[0].operation_ids != ("report.compose",)
            or plan.steps[0].status != "done"):
        return False
    operation = definitions[0]["operation"]
    selected = operation["spec"].get("result_refs") or []
    targets = contract_targets(contract)
    return (operation["operation_id"] == "report.compose" and bool(selected)
            and len(report["estimates"]) == len(selected) and bool(targets)
            and all(target in [v["target"] for v in report["estimates"]] for target in targets)
            and all(v["target"] in targets for v in report["estimates"]))


def required_report_output(root, session_id, products, record, operation, state, source):
    from .approved_report_sources import resolve_approved_report_sources
    from .plan_criteria import _report_output

    sources = resolve_approved_report_sources(root, session_id=session_id, target=record.target,
                                              report_step=operation, _products=products)
    if not sources:
        raise ValueError("approved_report_dependencies_unverified")
    expected = [(s["step_id"], s["operation_record_id"], a["run_id"], a["artifact_id"], a["sha256"])
                for s in sources for a in s["artifacts"]]
    refs = [{"run_id": record.target["run_id"], "artifact_id": name} for name in state["artifact_ids"]]
    html, = [r for r in refs if (v := products.load(r)) and v.artifact_type == "report" and v.suffix == ".html"]
    collection, = [v for r in refs if (v := products.load(r)) and v.artifact_type == "report_collection"
                   and r["artifact_id"] in products.load(html).inputs]
    if (collection.payload["workflow_id"] != record.execution["workflow_id"]
            or collection.payload["workflow_plan_fingerprint"] != record.execution["workflow_plan_fingerprint"]
            or expected != [(p["step_id"], p["operation_record_id"], p["run_id"], p["artifact_id"], p["sha256"])
                            for p in collection.payload["result_sources"]]):
        raise ValueError("approved_report_dependencies_unverified")
    report, = _report_output(products, record, state, [html], source,
                             {"results": [a for s in sources for a in s["artifacts"]]})
    return report, len(sources)


def interim_report(root, session_id, plan, products):
    """Expose the original HTML only when its registered collection pins every approved producer."""
    from .plans import PlanStore
    from .plan_criteria import _approval_basis

    reports = [s for s in plan.steps if "report.compose" in s.operation_ids]
    if len(reports) != 1 or reports[0].status != "done" or not reports[0].proposal_ref:
        return None
    step, = reports
    ref = step.proposal_ref
    root = Path(root)
    try:
        current = PlanStore(root / "workbench").current(session_id)
        if not current or (current.plan_id, current.version) != (plan.plan_id, plan.version):
            return None
        approval, _ = _approval_basis(root, plan)
        if not approval or approval["session_id"] != session_id:
            return None
        confirmation = ProposalStore(root / "workbench", create=False).latest_confirmation(ref.proposal_id)
        if (not confirmation or confirmation.status != "confirmed" or confirmation.session_id != session_id
                or confirmation.revision != ref.revision or confirmation.fingerprint != ref.fingerprint):
            return None
        record_id = OperationRecordStore._record_id(confirmation, command_id=confirmation.command_id)
        record, _, _ = _validated_record(root, record_id)
        if (record.agent_session_id != session_id or record.proposal_fingerprint != ref.fingerprint
                or (record.execution.get("research_specification") or {}).get("criteria_event_id") != approval["event_id"]):
            return None
        original, = [r["operation"] for r in plan.completion["requirements"] if r["operation"]["step_id"] == step.step_id]
        operation, state = _upstream(record, step.step_id, {step.step_id: original})
        if "html" not in original["spec"].get("formats", []):
            return None
        report, count = required_report_output(root, session_id, products, record, operation, state, plan.completion["source"])
        return {"report": report, "question_sha256": plan.delivery_request_sha256, "source_steps": count}
    except (AttributeError, KeyError, OSError, TypeError, ValueError):
        return None


def published_report(payload):
    """Read only an error-free server-checked final. Withheld or withdrawn drafts have no link."""
    check = payload.get("completion_check")
    if not isinstance(check, dict):
        return None
    if (payload.get("role") != "assistant" or payload.get("stop_reason") != "stop"
            or any(payload.get(k) for k in ("error", "numeric_check", "method_check", "tool_calls",
                                            "review_pending", "review_revision", "completion_report_pending"))):
        return None
    if (check.get("scope") == "question" and check.get("selected_question_report")
            and (payload.get("analysis_completion") or {}).get("status") in {"question", "partial"}):
        return check["selected_question_report"]["report"]
    if (check.get("scope", "analysis") == "analysis" and check.get("status") == "partial"
            and (payload.get("analysis_completion") or {}).get("status") == "partial"):
        binding = check.get("interim_report") or {}
        if binding.get("question_sha256") in (check.get("analysis_request_sha256") or []):
            return binding.get("report")
    if check.get("scope") == "question" and check.get("status") == "requirements_met" and check.get("missing") == []:
        binding = check.get("saved_question_report")
        return binding.get("report") if isinstance(binding, dict) else None
    return None

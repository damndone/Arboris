"""Draft a distinct, unapproved plan for the person's later request and reuse verified work."""
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from .approved_report_sources import _verified_artifacts
from .completion import _Products
from .delivery import verified_user_request
from .plan_criteria import _approval_basis, _record, _statistical_capability, _statistical_output
from .plans import PlanError
from .question_plan_obligations import verify_steps
from .task_requirements import RequirementBinder, _empty


def _same_request_extension(root, session_id, parent, arguments, proposed, requirements):
    from .delivery import delivery_check
    from .requested_fit_outputs import planned_gaps

    if (parent.question != arguments["question"] or not requirements.get("fit_outputs")
            or proposed.get("scope") != "question" or proposed.get("scope") != parent.completion.get("scope")
            or {k: v for k, v in proposed.items() if k != "requirements"} !=
               {k: v for k, v in parent.completion.items() if k != "requirements"}
            or not all(d in proposed.get("requirements", []) for d in parent.completion.get("requirements", []))
            or list(arguments["criteria"])[:len(parent.criteria)] != list(parent.criteria)):
        return False
    steps = {s["step_id"]: s for s in arguments["steps"]}
    for old in parent.steps:
        new = steps.get(old.step_id) or {}
        if (new.get("title") != old.title or tuple(new.get("operation_ids", ())) != old.operation_ids
                or tuple(new.get("depends_on", ())) != old.depends_on
                or tuple(new.get("expected_outputs", ())) != old.expected_outputs):
            return False
    old_gaps = set(planned_gaps(parent.completion, requirements["fit_outputs"]))
    improved = old_gaps - set(planned_gaps(proposed, requirements["fit_outputs"]))
    if not improved:
        return False
    check = delivery_check(root, parent, session_id=session_id)
    return any("requested_fit:" + gap in check["missing"] for gap in improved)


def followup_request(repository, session_id, previous, arguments, completion, requirements):
    if (not previous or previous.status != "completed" or not previous.approved_version or not completion
            or not arguments.get("question") or not arguments.get("steps") or "criteria" not in arguments
            or completion == previous.completion and arguments["question"] == previous.question):
        return None
    request = verified_user_request(repository, session_id, requirements.get("latest_request") or {})
    if not request:
        raise PlanError("A follow-up needs a later user message in this conversation.")
    origin, entry, _ = request
    if (origin["sha256"] == previous.delivery_request_sha256 or entry.payload["content"] == previous.question
            or datetime.fromisoformat(entry.created_at) <= datetime.fromisoformat(previous.updated_at)):
        if (origin["sha256"] == previous.delivery_request_sha256
                and _same_request_extension(repository.root.parent, session_id, previous, arguments, completion, requirements)):
            bound = {**requirements, "follow_up_to": {"plan_id": previous.plan_id, "version": previous.version,
                     "session_id": session_id, "request_entry_id": origin["entry_id"]}}
            return entry.payload["content"], bound
        if arguments["question"] != previous.question:
            raise PlanError("A follow-up needs a new user request after the completed plan.")
        return None
    if completion.get("source") != (previous.completion or {}).get("source"):
        raise PlanError("The follow-up must use the verified dataset from the completed plan.")
    seed = _empty()
    seed["cursor"] = entry.parent_ref.to_dict() if entry.parent_ref else None
    latest = RequirementBinder(repository).bind(session_id, seed)
    if latest.get("latest_request") != origin:
        raise PlanError("The user's follow-up changed. Read the latest request before drafting.")
    latest["follow_up_to"] = {"plan_id": previous.plan_id, "version": previous.version,
                              "session_id": session_id, "request_entry_id": origin["entry_id"]}
    return entry.payload["content"], latest


def adopt_completed_steps(root, session_id, parent, draft):
    root = Path(root)
    approval, _ = _approval_basis(root, parent)
    if (not approval or approval.get("actor") != "user" or approval.get("authorized_by") != "user"
            or approval.get("session_id") != session_id):
        raise PlanError("The completed plan's user approval could not be verified.")
    products, records = _Products(root), {}
    definitions = {d["operation"]["step_id"]: d for d in parent.completion.get("requirements", [])}
    operations = {k: d["operation"] for k, d in definitions.items()}
    old_steps = {s.step_id: s for s in parent.steps if s.status == "done"}
    steps = {s.step_id: s for s in draft.steps}
    adopted, reused = [], []
    exact = [d["operation"]["step_id"] for d in draft.completion.get("requirements", [])
             if operations.get(d["operation"]["step_id"]) == d["operation"]]
    _, proofs, _ = verify_steps(root, parent, products, records, receipts_only=True, all_proofs_for=set(exact))
    for key in exact:
        old, step = old_steps.get(key), steps.get(key)
        if (not old or not step or step.status != "pending" or step.proposal_ref
                or old.operation_ids != step.operation_ids or len(step.operation_ids) != 1
                or old.expected_outputs != step.expected_outputs or not set(step.depends_on) <= set(old.depends_on)):
            continue
        try:
            proof, = [p for p in proofs if p["workflow_step_id"] == key]
            record, _, state, _ = _record(root, proof, records)
            if _statistical_capability(operations[key]["operation_id"]):
                artifacts = _statistical_output(products, operations[key], record, state, proof["artifacts"],
                                                parent.completion["source"], operations)
            else:
                artifacts = _verified_artifacts(products, operations, definitions[key], record, state,
                                               proof["artifacts"], parent.completion["source"])
        except (AttributeError, KeyError, OSError, TypeError, ValueError):
            continue
        adopted.extend({k: a[k] for k in ("run_id", "artifact_id")} for a in artifacts)
        reused.append({"step_id": key, "record_id": record.record_id})
        steps[key] = replace(step, status="done", completed_operation_ids=step.operation_ids)
    from .completion_effect_candidates import selected_parent_fits
    selected = selected_parent_fits(root, session_id, parent, draft.completion, products)
    for item in selected:
        ref = {k: item["model"][k] for k in ("run_id", "artifact_id")}
        if ref not in adopted:
            adopted.append(ref)
    if any(ref not in adopted for ref in (draft.completion_evidence or {}).get("results", [])) or any(
            k != "results" and v for k, v in (draft.completion_evidence or {}).items()):
        raise PlanError("Adopt the completed plan's matching verified outputs in this follow-up.")
    evidence = {"results": adopted} if adopted else None
    diff = {"previous_plan_id": parent.plan_id, "previous_version": parent.version,
            "reused": reused, "report_source_methods": [item["method"] for item in selected],
            "omitted": [s.step_id for s in parent.steps if s.step_id not in steps],
            "pending": [s.step_id for s in steps.values() if s.status == "pending"],
            "previous_scope": parent.completion.get("scope", "analysis"), "scope": draft.completion.get("scope", "analysis"),
            "removed_playbooks": [f for f in parent.completion.get("playbooks", []) if f not in draft.completion.get("playbooks", [])],
            "previous_criteria": list(parent.criteria), "criteria": list(draft.criteria)}
    return replace(draft, steps=tuple(steps.values()), completion_evidence=evidence, version=parent.version + 1), diff


def review_summary(diff, plan, language):
    titles = {s["step_id"]: s["title"] for s in plan["steps"]}
    reused = [titles.get(r["step_id"], r["step_id"]) for r in diff["reused"]]
    pending = [titles.get(k, k) for k in diff["pending"]]
    zh = language == "zh"
    lines = ["请审阅后续计划。" if zh else "Review the proposed follow-up plan."]
    if reused:
        lines.append(("沿用已核验结果：" if zh else "Verified results to reuse: ") + ", ".join(reused))
    if diff["report_source_methods"]:
        lines.append(("已选报告来源：" if zh else "Selected report sources: ") + ", ".join(diff["report_source_methods"]))
    if pending:
        lines.append(("待执行：" if zh else "Pending work: ") + ", ".join(pending))
    if diff["removed_playbooks"]:
        lines.append(("此次范围排除的完成规则：" if zh else "Completion rules outside the proposed scope: ")
                     + ", ".join(diff["removed_playbooks"]))
    return "\n".join(lines)

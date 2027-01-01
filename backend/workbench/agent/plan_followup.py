"""Draft a separate plan for a later request once the current plan is finished.

The finished plan is never edited. The new plan is a draft with its own approval, and it takes over a finished step only
when that step is declared exactly as before and its recorded result still passes the completion check.
"""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from ..contracts.workflow.graph import same_step_spec
from ..repository.plans import PlanError, finished_at
from .plan_criteria import FROZEN_BEFORE_EXECUTION, _record
from .question_plan_obligations import verify_steps
from .task_requirements import RequirementBinder

RESULT_LIMIT = 24


def follow_up_requirements(repository, session_id, plans, previous, arguments):
    """What the person asked after the plan finished, or None when this update still belongs to that plan."""
    completion = arguments.get("completion")
    question = str(arguments.get("question") or "").strip()[:1000]
    if (previous is None or completion is None and previous.completion is not None
            or completion == previous.completion and question in ("", previous.question)):
        return None
    ended = finished_at(plans.history(session_id), previous)
    asked = ended and RequirementBinder(repository).asked_after(session_id, ended)
    if not asked:
        return None
    if missing := [key for key in ("question", "steps") if not arguments.get(key)]:
        raise PlanError(f"The current plan is finished. A later question gets its own plan: add {', '.join(missing)} and resend "
                        "the whole plan with its criteria and completion.")
    return {**asked, "follow_up_to": {"plan_id": previous.plan_id, "version": previous.version}}


def _definitions(plan):
    return {item["operation"]["step_id"]: item for item in (plan.completion or {}).get("requirements", [])}


def _proofs(root, session_id, parent, review):
    """Recorded results that still satisfy the finished plan's approved definitions, by requirement."""
    from .delivery import delivery_check

    if not _definitions(parent):
        return {}
    checked = delivery_check(root, parent, session_id=session_id)["criteria_verification"]
    verified = {row["id"] for row in checked.get("requirements", ()) if row["status"] == "verified"}
    stated = (parent.completion_evidence or {}).get("requirements") or ()
    found = [*stated, *verify_steps(root, parent, review, {})[1]] if parent.completion.get("scope") == "question" else stated
    return {proof["requirement_id"]: proof for proof in reversed(found) if proof["requirement_id"] in verified}


def _inputs(root, proof, records):
    """Every step of the recorded workflow that the result was computed from."""
    record, step, _, _ = _record(root, proof, records)
    recorded = {item["step_id"]: item for item in record.changes["steps"]}
    pending, seen = [step], set()
    while pending:
        item = pending.pop()
        source = (item.get("spec") or {}).get("source") or {}
        for key in {*item.get("depends_on", ()), *([source["from_step"]] if source.get("from_step") else [])} - seen:
            seen.add(key)
            pending.append(recorded[key])
    return seen


def _registered(review, completion, artifacts):
    from .completion import CompletionEvidenceError

    try:
        review.validate_evidence(completion, {"results": artifacts})
    except CompletionEvidenceError:
        return False
    return True


def adopt_finished_steps(root, session_id, parent, draft, review):
    """The draft with matching finished steps marked done, and what it takes over from the finished plan."""
    root = Path(root)
    reused, results = {}, []
    if (draft.completion or {}).get("source") == (parent.completion or {}).get("source"):
        before, records = _definitions(parent), {}
        proofs = _proofs(root, session_id, parent, review)
        finished = {step.step_id: step for step in parent.steps if step.status == "done"}
        matching = {}
        for key, item in _definitions(draft).items():
            old, step = finished.get(key), next((step for step in draft.steps if step.step_id == key), None)
            proof = proofs.get(before[key]["id"]) if key in before else None
            if (proof and old and step and step.proposal_ref is None and len(step.operation_ids) == 1
                    and step.operation_ids == old.operation_ids and step.expected_outputs == old.expected_outputs
                    and item["operation"]["operation_id"] not in FROZEN_BEFORE_EXECUTION
                    and same_step_spec(before[key]["operation"], item["operation"])
                    and _registered(review, draft.completion, proof["artifacts"])):
                matching[key] = {**proof, "requirement_id": item["id"]}, {*step.depends_on, *_inputs(root, proof, records)}
        while ready := [key for key, (_, needs) in matching.items() if key not in reused and needs <= reused.keys()]:
            for key in ready:
                proof, _ = matching.pop(key)
                added = [ref for ref in proof["artifacts"] if ref not in results]
                if len(results) + len(added) <= RESULT_LIMIT:
                    results += added
                    reused[key] = proof
    steps = tuple(replace(step, status="done", completed_operation_ids=step.operation_ids) if step.step_id in reused
                  else step for step in draft.steps)
    plan = replace(draft, version=parent.version + 1, steps=steps, completion_evidence={
        "results": results, "requirements": list(reused.values())} if reused else None)
    return plan, {
        "previous_plan_id": parent.plan_id, "previous_version": parent.version, "reused_steps": list(reused),
        "steps_to_run": [step.step_id for step in steps if step.step_id not in reused and step.status != "skipped"],
        "guidance": ("The finished plan is unchanged and this is a new draft with its own approval. reused_steps keep their "
                     "verified results and are not run again. Say in the answer that this analysis was chosen after the "
                     "earlier results were seen.")}

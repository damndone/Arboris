"""Build and revise the Agent plan. Workbench owns its versioned approval and execution records."""

from __future__ import annotations

from dataclasses import replace
from typing import Any
from uuid import uuid4

from ..identity.business_identity import identity_value
from ..operation_approvals import PermissionClass, permission_class, strictest
from ..repository import plans as plan_storage
from ..repository.plans import (
    MAX_STEPS, PLANNABLE, PLAN_STATUSES, STEP_STATUSES, Plan, PlanError, PlanProposalRef, PlanStep, PlanStore,
    SavedStepsError, approve, awaits_approval, check_receipt_snapshot, mark_covered, mark_executed,
    proposal_scope, receipt_snapshot, remaining_operations as _remaining_operations, resolve_dependencies,
    scope_for, verified_step_ids,
)


def declared_operation(operation_id: str) -> str:
    """A model family named as a workflow step (model.ols) is planned as the model.genesis step it compiles to."""
    from ..research_orchestration import family_steps

    return "model.genesis" if operation_id in family_steps() else operation_id


def _resend_form(step: PlanStep) -> dict[str, Any]:
    return {"step_id": step.step_id, "title": step.title, "operation_ids": list(step.operation_ids),
            "depends_on": list(step.depends_on),
            **({"expected_outputs": list(step.expected_outputs)} if step.expected_outputs else {}),
            "status": step.status}


def parse_steps(raw: Any, known_operations: set[str], *, previous_steps: tuple[PlanStep, ...] = ()) -> tuple[PlanStep, ...]:
    if not isinstance(raw, list) or not raw:
        raise PlanError("steps must be a non-empty list")
    if len(raw) > MAX_STEPS:
        raise PlanError(f"a plan has at most {MAX_STEPS} steps")
    previous_refs = {step.step_id: step.proposal_ref for step in previous_steps}
    steps, seen = [], set()
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            raise PlanError(f"step {index + 1} must be an object")
        if "completed_operation_ids" in item:
            raise PlanError("completed_operation_ids is server-owned execution evidence")
        step_id = str(item.get("step_id") or "").strip()
        if not step_id or step_id in seen:
            raise PlanError(f"step {index + 1}: step_id is missing or repeated")
        seen.add(step_id)
        operations = tuple(declared_operation(str(op)) for op in item.get("operation_ids") or ())
        unknown = [op for op in operations if op not in known_operations]
        if unknown:
            from .numeric_grounding import CALCULATE_TOOL_ID

            arithmetic = ("For arithmetic on returned values, call calculate directly with calculations "
                          "after the workflow. Omit it from operation_ids. " if CALCULATE_TOOL_ID in unknown else "")
            raise PlanError(f"step {step_id}: unknown operation ids {unknown}. {arithmetic}Use workflow step ids from "
                            "inspect_operation_contract (operation.multi_step) or a registered operation. "
                            "Re-read the original user request before revising the plan. Preserve its deliverable, "
                            "outcome scale, units and comparison increment. Choose a supported calculation that "
                            "answers that question; the rejected draft may have chosen the wrong method. "
                            "If the requested comparison is unsupported, explain what remains unavailable.")
        status = str(item.get("status") or "pending")
        if status not in STEP_STATUSES:
            raise PlanError(f"step {step_id}: status must be one of {STEP_STATUSES}")
        if "proposal_ref" in item:
            ref = None if item["proposal_ref"] is None else PlanProposalRef.from_dict(item["proposal_ref"])
        else:
            ref = previous_refs.get(step_id)
        steps.append(PlanStep(step_id=step_id, title=str(item.get("title") or step_id)[:200], operation_ids=operations,
                              depends_on=tuple(str(d) for d in item.get("depends_on") or ()),
                              expected_outputs=tuple(str(o)[:200] for o in item.get("expected_outputs") or ()),
                              status=status, proposal_ref=ref))
    ids = {step.step_id for step in steps}
    proposal_ids = [step.proposal_ref.proposal_id for step in steps if step.proposal_ref is not None]
    if len(proposal_ids) != len(set(proposal_ids)):
        raise PlanError("an exact proposal may be bound to only one plan step")
    saved = {step.step_id: step for step in previous_steps}
    dropped = list(dict.fromkeys(d for step in steps for d in step.depends_on if d not in ids and d in saved))
    if dropped:
        raise SavedStepsError(f"steps {dropped} are depended on but this revision drops them; keep them or remove "
                              "the dependencies", [_resend_form(saved[step_id]) for step_id in dropped])
    for step in steps:
        missing = [d for d in step.depends_on if d not in ids]
        if missing:
            raise PlanError(f"step {step.step_id} depends on unknown steps {missing}")
    _, blocked = resolve_dependencies(steps)
    if blocked:
        raise PlanError(f"steps form a cycle: {sorted(blocked)}")
    return tuple(steps)


def merge(previous: Plan | None, *, question: str, criteria: list[str], steps: tuple[PlanStep, ...],
          budget: dict[str, int] | None, allowed_classes: list[str] | None,
          completion: dict[str, Any] | None = None, completion_evidence: dict[str, Any] | None = None,
          human_revision: bool = False) -> Plan:
    """The next version: new steps after approval are exploratory; widening the plan needs approval again."""

    completion_changed = False
    if previous is not None and previous.completion is not None:
        if completion is not None and completion != previous.completion:
            from .plan_criteria import definition_addition
            if not definition_addition(previous.completion, completion):
                raise PlanError("completion source and existing requirements cannot be changed by an Agent plan revision; request a human revision")
            completion_changed = True
        completion = completion if completion is not None else previous.completion
        if completion_evidence is None:
            completion_evidence = previous.completion_evidence
    from .plan_criteria import validate_definitions
    from .completion_targets import contract_targets
    for index, target in enumerate(contract_targets(completion)):
        if target["outcome"] == target["treatment"]:
            where = f"completion.targets[{index}]" if "targets" in completion else "completion.target"
            raise PlanError(f"{where}: bind outcome and treatment to distinct columns before saving.")
    try:
        validate_definitions(completion, criteria, steps)
    except ValueError as exc:
        raise PlanError(str(exc)) from exc
    old_steps = {step.step_id: step for step in previous.steps} if previous else {}
    if not human_revision:
        incoming = {step.step_id: step for step in steps}
        executed = [step for step in old_steps.values() if step.operation_ids and step.has_execution_history]
        removed = [step for step in executed if step.step_id not in incoming]
        redeclared = [step for step in executed
                      if step.step_id in incoming and incoming[step.step_id].operation_ids != step.operation_ids]
        problems = ([f"steps {[step.step_id for step in removed]} have execution history; only a human plan "
                     "revision can remove them"] if removed else []) + (
                    [f"steps {[step.step_id for step in redeclared]} have execution history; only a human plan "
                     "revision can change their declared operation_ids"] if redeclared else [])
        if problems:
            raise SavedStepsError("; ".join(problems), [_resend_form(step) for step in removed + redeclared])
    preserved = []
    for step in steps:
        old = old_steps.get(step.step_id)
        if old and old.status == "failed" and old.operation_ids != step.operation_ids:
            raise PlanError(f"step {step.step_id} failed; use a new step_id for different operations")
        if old and old.has_execution_history and step.proposal_ref != old.proposal_ref:
            raise PlanError(f"step {step.step_id} has execution history; its proposal reference cannot be replaced")
        coverage = old and old.completed_operation_ids or step.completed_operation_ids
        status = step.status
        if (old and previous.approved_version is not None and not human_revision and not old.added_after_results
                and old.operation_ids and status == "skipped" and old.status != "skipped"):
            status = old.status
        if old and old.status in {"done", "failed"}:
            # Preserve historical terminal records; missing old receipts remain
            # unverified, never an implicit request to rerun the old operation.
            status = old.status
        elif step.operation_ids and status == "done" and _remaining_operations(step, coverage):
            # Receipts decide a step's status; the claim is not applied. Refusing the whole
            # update also threw away its completion_evidence, the one choice the gate needed.
            from .tools import tool_note
            tool_note(f"step {step.step_id} stays {old.status if old else 'pending'}: no successful execution "
                      "receipt covers it. If it ran, call it done again and name its verified results in "
                      "completion_evidence.results in the same update; "
                      "do not rerun completed operations to create plan history.")
            status = old.status if old else "pending"
        elif human_revision and step.operation_ids and coverage and not _remaining_operations(step, coverage):
            status = "done"
        preserved.append(replace(step, status=status, completed_operation_ids=coverage))
    steps = tuple(preserved)
    classes = sorted({step.permission_class.value for step in steps if step.permission_class in PLANNABLE})
    if previous is not None and allowed_classes is None:
        classes = sorted(set(previous.allowed_classes) | {
            step.permission_class.value for step in steps if step.permission_class in PLANNABLE
            and (step.step_id not in old_steps or step.operation_ids != old_steps[step.step_id].operation_ids)})
    allowed = sorted(set(classes if allowed_classes is None else allowed_classes) & {c.value for c in PLANNABLE})
    effective_budget = {**(previous.budget if previous else {}), **(budget or {})}
    identity_inputs = {"previous": previous.to_dict() if previous else None,
                       "question": question, "criteria": list(criteria),
                       "steps": [step.to_dict() for step in steps], "budget": budget,
                       "allowed_classes": allowed_classes}
    if completion is not None:
        identity_inputs["completion"] = completion
    if completion_evidence is not None:
        identity_inputs["completion_evidence"] = completion_evidence
    if previous is None or previous.approved_version is None:
        # Before any approval a revision is simply a new draft.
        return Plan(plan_id=previous.plan_id if previous else identity_value(
                        owner="agent.plan.merge", slot="plan_id", inputs=identity_inputs,
                        create=lambda: f"plan_{str(uuid4().hex)[:12]}"),
                    version=(previous.version + 1) if previous else 1, status="draft", question=question,
                    criteria=tuple(criteria), steps=steps, allowed_classes=tuple(allowed),
                    budget=effective_budget, completion=completion, completion_evidence=completion_evidence,
                    task_requirements=previous.task_requirements if previous else None, updated_at=identity_value(
                        owner="agent.plan.merge", slot="updated_at", inputs=identity_inputs, create=plan_storage.plan_timestamp))
    marked = tuple(replace(step, added_after_results=step.step_id not in old_steps or old_steps[step.step_id].added_after_results)
                   for step in steps)
    dependency_changed = any(step.step_id in old_steps and set(step.depends_on) != set(old_steps[step.step_id].depends_on)
                             for step in steps)
    outputs_changed = {(s.step_id, s.expected_outputs) for s in steps if s.expected_outputs} != {
        (s.step_id, s.expected_outputs) for s in previous.steps if s.expected_outputs}
    binding_changed = {s.step_id: s.proposal_ref for s in steps if s.proposal_ref is not None} != {
        s.step_id: s.proposal_ref for s in previous.steps if s.proposal_ref is not None}
    activities = {step.step_id: step.operation_ids for step in steps}
    approved_operations_changed = any(step.operation_ids and not step.added_after_results
        and activities.get(step.step_id) != step.operation_ids for step in previous.steps)
    reopening_skipped = previous.status == "completed" and any(
        step.status in {"pending", "awaiting", "running"} and step.step_id in old_steps
        and old_steps[step.step_id].status == "skipped" for step in steps)
    widened = reopening_skipped or approved_operations_changed or completion_changed or outputs_changed or dependency_changed or binding_changed or (set(allowed) - set(previous.allowed_classes)) or question.strip() != previous.question.strip() or \
        tuple(criteria) != previous.criteria or _bigger(budget, previous.budget)
    status = "needs_approval" if previous.status in {"approved", "needs_approval", "completed"} and widened else previous.status
    return replace(previous, version=previous.version + 1, status=status, completion=completion,
                   completion_evidence=completion_evidence, question=question, criteria=tuple(criteria),
                   steps=marked, allowed_classes=tuple(allowed) if allowed_classes is not None else tuple(sorted(set(allowed) | set(previous.allowed_classes)))
                   if status == "needs_approval" else previous.allowed_classes,
                   budget=effective_budget, updated_at=identity_value(
                       owner="agent.plan.merge", slot="updated_at", inputs=identity_inputs, create=plan_storage.plan_timestamp))


def track_question_change(project_root, session_id, previous, plan, *, actor=None):
    if previous is None or previous.approved_version is None or previous.question == plan.question:
        return plan
    from ..analysis_ledger import record_plan_event_once

    if project_root is None:
        raise PlanError("a project is required to record a question change")
    event = record_plan_event_once(project_root, session_id=session_id, event_type="question_change",
                                   plan_snapshot=plan.to_dict(), actor=actor)
    return Plan.from_dict(event["plan_snapshot"])


def _bigger(new: dict[str, int] | None, old: dict[str, int]) -> bool:
    return any((key == "steps" and value == 0 and old.get(key, 0) > 0)
               or int(value) > int(old.get(key, value)) for key, value in (new or {}).items())


def bind_step_proposals(plan, proposals):
    """Narrow an open step to an immutable request without granting plan approval."""
    from .plan_binding import bind_steps

    if plan.status not in {"draft", "needs_approval", "approved"}:
        return plan
    steps = bind_steps(plan.steps, proposals, source=(plan.completion or {}).get("source"))
    if steps == plan.steps:
        return plan
    return replace(plan, version=plan.version + 1, steps=steps, updated_at=identity_value(
        owner="agent.plan.bind_step", slot="updated_at",
        inputs={"plan": plan.to_dict(), "steps": [step.to_dict() for step in steps]}, create=plan_storage.plan_timestamp))


def delegable_research_steps(plan):
    from ..analysis_ledger import step_category
    from .read_only_policy import READ_ONLY_CATEGORIES

    if not plan or plan.approved_version is None or plan.status not in {"approved", "completed"}:
        return {}
    done = verified_step_ids(plan.steps)
    return {step.step_id: step for step in plan.steps
            if step.proposal_ref and step.operation_ids and done.issuperset(step.depends_on)
            and (step.step_id in done or plan.status == "approved" and step.status in {"pending", "awaiting"})
            and all(step_category(op) in READ_ONLY_CATEGORIES for op in step.operation_ids)}

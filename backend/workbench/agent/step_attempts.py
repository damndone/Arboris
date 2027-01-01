"""Which step a failed attempt belongs to, and what an approved plan can still do without it.

Two attempts share one limit unless both name different approved plan steps or different model families. An attempt
that names neither shares the limit of every attempt on the same operation and source, so rewording a request never
buys another try.
"""
from __future__ import annotations

from collections.abc import Mapping

from .plans import PlanError, PlanProposalRef, PlanStore, verified_step_ids
from .proposals import ProposalStore

ATTEMPT_LIMIT = 2
_OPEN = frozenset({"pending", "awaiting", "running"})


def approved_plan(repository, session_id):
    try:
        plan = PlanStore(repository.root).current(session_id)
    except (OSError, ValueError, KeyError):
        return None
    return plan if plan is not None and plan.status == "approved" else None


def named_step(plan, arguments):
    """The approved step this request names by id or by its prepared proposal."""
    if plan is None:
        return None
    ref = arguments.get("proposal_ref")
    return next((step for step in plan.steps if step.step_id == arguments.get("plan_step_id")
                 or step.proposal_ref is not None and ref == step.proposal_ref.to_dict()), None)


def prepared_arguments(repository, session_id, arguments, step):
    """The request a verified reference stands for; an unverified one keeps its own words."""
    try:
        ref = step.proposal_ref if step is not None else PlanProposalRef.from_dict(arguments["proposal_ref"])
        proposal = ProposalStore(repository.root, create=False).latest_revision(ref.proposal_id)
    except (AttributeError, KeyError, OSError, TypeError, PlanError):
        return arguments
    if proposal.session_id != session_id or PlanProposalRef.of(proposal) != ref:
        return arguments
    return proposal.to_dict()


def model_families(changes):
    if not isinstance(changes, Mapping):
        return []
    steps = changes.get("steps")
    named = [step.get("spec") for step in steps if isinstance(step, Mapping)] if isinstance(steps, list) else [changes]
    return sorted({spec["model_family"] for spec in named
                   if isinstance(spec, Mapping) and isinstance(spec.get("model_family"), str)})


def _shared(first, second):
    return all(not first.get(key) or not second.get(key) or first[key] == second[key]
               for key in ("plan_step", "model_families"))


def attempts(records, identity):
    """Failures of this command on the same operation and source that count against one request."""
    return [item for item in records if _shared(item, identity)]


def closed_attempts(records):
    """One record for each step whose attempts are spent."""
    spent = {}
    for item in records:
        same = [other for other in records if other["scope_sha256"] == item["scope_sha256"]]
        if len(attempts(same, item)) >= ATTEMPT_LIMIT:
            spent[item["scope_sha256"], *map(str, (item.get("plan_step"), item.get("model_families")))] = item
    return list(spent.values())


def _open_steps(plan, records):
    if plan is None:
        return []
    done = verified_step_ids(plan.steps)
    failed = [step for step in plan.steps if step.status == "failed"]
    steps = [step for step in plan.steps if step.status in _OPEN and step.operation_ids
             and done.issuperset(step.depends_on)]
    for item in closed_attempts(records):
        operations = set(item.get("operations") or ())
        if item.get("plan_step"):
            steps = [step for step in steps if [plan.plan_id, step.step_id] != item["plan_step"]]
            continue
        marked = next((step for step in failed if operations & set(step.operation_ids)), None)
        if marked is not None:
            failed.remove(marked)
        elif taken := next((step for step in steps if operations & set(step.operation_ids)), None):
            steps.remove(taken)
    return steps


def runnable_without(plan, records):
    """Open steps of the approved plan that need nothing from the steps whose two attempts are spent."""
    return [step.step_id for step in _open_steps(plan, records)]


def continues_plan(plan, records, identity):
    """Whether a request belongs to a step that may still run now that another step is closed."""
    steps = _open_steps(plan, records)
    if identity.get("plan_step"):
        return identity["plan_step"] in [[plan.plan_id, step.step_id] for step in steps]
    wanted = set(identity["operations"])
    finished = {op for step in (plan.steps if plan else ()) if step.status == "done" for op in step.operation_ids}
    return any(wanted & set(step.operation_ids) and wanted <= finished | set(step.operation_ids) for step in steps)

"""Match server-owned proposals to plan steps without deriving execution authority."""
from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import replace

from .operation_requests import OperationRequest
from ..repository.plans import (
    PlanError, PlanProposalRef, OPEN_STATES as _OPEN, PREPARED as _PREPARED, EXTENSION_PREPARED as _EXTENSION_PREPARED,
    locked_preparation, unique_open_step,
)


def can_present_workflow(plan):
    """A completed plan can still receive a correction for human review."""
    return plan is not None and plan.status in {"approved", "completed"}


def normalize_legacy_selector(repository, session_id, arguments):
    """Older calls repeated the operation id beside an otherwise complete reference."""
    if ("proposal_ref" not in arguments or len(arguments) == 1
            or not arguments.keys() <= {"proposal_ref", "operation_id", "operation_version"}):
        return arguments
    from .plan_preflight import PlanBindingError, resolve_proposal

    try:
        ref = PlanProposalRef.from_dict(arguments["proposal_ref"])
        proposal = resolve_proposal(repository, session_id, ref)
    except (PlanError, PlanBindingError):
        return arguments
    if all(arguments[k] == getattr(proposal, k) for k in arguments if k != "proposal_ref"):
        return {"proposal_ref": arguments["proposal_ref"]}
    return arguments


def matches_request(proposal, arguments):
    """Compare the full request, allowing only a digest that preparation supplied."""
    return not request_differences(proposal, arguments)


_DESCRIPTIONS = ("expected_effect", "risks")


def _work_of(changes):
    """The steps as they run: the names given to outputs and an empty dependency list change nothing."""
    if not isinstance(changes, dict) or not isinstance(changes.get("steps"), list):
        return changes
    return {**changes, "steps": [
        {key: value for key, value in step.items() if key != "expected_artifacts" and (key != "depends_on" or value)}
        if isinstance(step, dict) else step for step in changes["steps"]]}


def _wording(request):
    steps = request["changes"].get("steps") or ()
    return [list(request[key]) for key in _DESCRIPTIONS], [step.get("expected_artifacts") or [] for step in steps]


def described_differently(proposal, arguments):
    """The request for the prepared work words its effects, risks or outputs in another way."""
    return _wording(proposal.to_dict()) != _wording(arguments)


def request_differences(proposal, arguments):
    """The request fields that do other work than the prepared proposal, by name. Descriptions do no work."""
    expected = vars(OperationRequest.from_arguments(proposal.to_dict()))
    supplied = vars(arguments if isinstance(arguments, OperationRequest) else OperationRequest.from_arguments(arguments))
    server_fields = {"source_artifact_fingerprint", "data_input_bindings"} - supplied["preconditions"].keys()
    expected["preconditions"] = {k: v for k, v in expected["preconditions"].items() if k not in server_fields}
    expected["changes"], supplied = _work_of(expected["changes"]), {**supplied, "changes": _work_of(supplied["changes"])}
    return sorted(key for key in expected.keys() - {*_DESCRIPTIONS}
                  if json.dumps(expected[key], sort_keys=True, allow_nan=False)
                  != json.dumps(supplied[key], sort_keys=True, allow_nan=False))


def pending_report(repository, session_id, arguments):
    """Reuse a matching pending review card only when its publication is on this branch."""
    from .plan_preflight import PlanBindingError, resolve_proposal

    for entry in reversed(repository.get_branch(session_id, payload_entry_types=frozenset({"custom_message"}))):
        if (entry.session_id != session_id or entry.entry_type != "custom_message"
                or entry.payload.get("message_type") != "operation_proposal"):
            continue
        published = entry.payload.get("proposal")
        if (not isinstance(published, dict) or published.get("operation_id") != "operation.multi_step"
                or published.get("changes") != arguments["changes"]):
            continue
        try:
            ref = PlanProposalRef.from_dict({key: published.get(key) for key in ("proposal_id", "revision", "fingerprint")})
            proposal = resolve_proposal(repository, session_id, ref)
        except (PlanBindingError, PlanError):
            continue
        if proposal.status == "pending" and matches_request(proposal, arguments):
            return proposal
    return None


def prepared_draft_steps(repository, session_id, steps, existing_ids):
    """Show every effect of a referenced, unapproved workflow before the user reviews a new step."""
    from .plan_preflight import PlanBindingError, operation_ids, resolve_proposal

    expanded = list(steps)
    for index, step in enumerate(steps):
        if step.step_id in existing_ids or step.proposal_ref is None or step.status not in _OPEN:
            continue
        try:
            proposal = resolve_proposal(repository, session_id, step.proposal_ref, prepared_only=True)
        except PlanBindingError:
            continue
        actual = tuple(operation_ids(proposal))
        if len(actual) > len(step.operation_ids) and tuple(dict.fromkeys(actual)) == step.operation_ids:
            expanded[index] = replace(step, operation_ids=actual)
    return tuple(expanded)


def bind_steps(steps, proposals, *, source=None, excluded=(), existing_ids=()):
    """A binding is one-to-one in both directions; competing revisions remain unbound."""
    from .plan_preflight import operation_ids

    assigned = {step.proposal_ref.proposal_id for step in steps if step.proposal_ref is not None}
    candidates = defaultdict(list)
    for proposal in proposals:
        if proposal.proposal_id in assigned:
            continue
        if source and (not source.get("sha256") or proposal.target.get("run_id") != source.get("run_id")
                       or proposal.target.get("artifact_id") != source.get("artifact_id")
                       or proposal.preconditions.get("source_artifact_fingerprint") != source["sha256"]):
            continue
        candidates[tuple(sorted(operation_ids(proposal)))].append(proposal)
    bound = list(steps)
    for operations, matches in candidates.items():
        named = [(proposal, index) for proposal in matches
                 if (index := named_open_step(bound, proposal, operations, excluded=excluded)) is not None]
        if named and len({index for _, index in named}) == len(named):
            for proposal, index in named:
                if steps[index].step_id not in existing_ids:
                    bound[index] = replace(steps[index], proposal_ref=PlanProposalRef.of(proposal))
            continue
        if len(matches) == 1 and not _names_closed_step(steps, matches[0]):
            index = unique_open_step(steps, operations, excluded=excluded)
            if index is not None and steps[index].step_id not in existing_ids:
                bound[index] = replace(steps[index], proposal_ref=PlanProposalRef.of(matches[0]))
    return tuple(bound)


def _carried_step_ids(proposal):
    changes = proposal.changes if isinstance(getattr(proposal, "changes", None), dict) else {}
    return {step.get("step_id") for step in changes.get("steps") or () if isinstance(step, dict)}


def _names_closed_step(steps, proposal):
    """Work that names a finished or failed step is that step's work, not another open step's."""
    carried = _carried_step_ids(proposal)
    return any(step.step_id in carried and step.status not in _OPEN for step in steps)


def named_open_step(steps, proposal, operations, *, excluded=()):
    """The one open step whose step_id a workflow step of the proposal carries, with the same operations.

    Live explore7 did_2x2 on 99e0f8691: a prepared workflow step desc_stats_by_period and the plan step of that
    id stayed unbound because two open plan steps ran statistical.explore; plan_step_id was then refused twice.
    """
    carried = _carried_step_ids(proposal)
    matches = [index for index, step in enumerate(steps)
               if step.step_id in carried and step.status in _OPEN and step.proposal_ref is None
               and not step.completed_operation_ids and step.step_id not in excluded
               and sorted(step.operation_ids) == sorted(operations)]
    return matches[0] if len(matches) == 1 else None


def remember_prepared(repository, proposal, plan):
    reference = PlanProposalRef.of(proposal)
    ref = reference.to_dict()
    bound = next((s.proposal_ref for s in plan.steps if s.proposal_ref and
                  s.proposal_ref.proposal_id == reference.proposal_id), None) if plan else None
    if bound is not None:
        if bound != reference:
            raise PlanError("the plan is bound to another proposal revision")
        with locked_preparation(repository, proposal.session_id, reference) as prior:
            if prior is not None:
                payload = prior.payload
                if prior.entry_type == _PREPARED or (payload.get("plan_id") == plan.plan_id
                        and type(payload.get("version")) is int and 0 < payload["version"] <= plan.version):
                    return
                raise PlanError("A prepared proposal must match the original plan.")
    kind = _EXTENSION_PREPARED if plan else _PREPARED
    payload = {"plan_id": plan.plan_id, "version": plan.version, "proposal_ref": ref} if plan else ref
    repository.append_once(proposal.session_id, kind, payload, key=proposal.proposal_id, stage=kind,
                           closed_by=_PREPARED if plan else _EXTENSION_PREPARED)


def prepared_on_branch(repository, session_id, plan):
    """Inspect only server preparation records on the current conversation branch."""
    from .plan_preflight import PlanBindingError, resolve_proposal

    kind = _EXTENSION_PREPARED if plan else _PREPARED
    entries = repository.get_branch(session_id, payload_entry_types=frozenset({kind}))
    for entry in entries:
        if entry.entry_type != kind or entry.session_id != session_id:
            continue
        payload = entry.payload
        if plan and (payload.get("plan_id"), payload.get("version")) != (plan.plan_id, plan.version):
            continue
        ref = PlanProposalRef.from_dict(payload["proposal_ref"] if plan else payload)
        if not entry.idempotency or entry.idempotency.get("key") != ref.proposal_id:
            continue
        try:
            proposal = resolve_proposal(repository, session_id, ref, prepared_only=True)
        except PlanBindingError:
            continue
        yield proposal


def bind_current(store, proposal, *, remember_in=None):
    from .plans import bind_step_proposals

    def bind(plan):
        if remember_in is not None:
            remember_prepared(remember_in, proposal, plan)
        return bind_step_proposals(plan, [proposal]) if plan else None

    return store.update_existing(proposal.session_id, bind)

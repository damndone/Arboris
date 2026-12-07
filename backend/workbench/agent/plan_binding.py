"""Match server-owned proposals to plan steps without deriving execution authority."""
from __future__ import annotations

import json
from collections import defaultdict
from dataclasses import replace

from .operation_requests import OperationRequest
from .plans import PlanError, PlanProposalRef


_PREPARED = "plan_step_prepared"
_EXTENSION_PREPARED = "plan_extension_prepared"
_OPEN = {"pending", "awaiting"}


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
    expected = proposal.to_dict()
    preconditions = expected["preconditions"]
    if "source_artifact_fingerprint" not in arguments["preconditions"]:
        expected["preconditions"] = {k: v for k, v in preconditions.items() if k != "source_artifact_fingerprint"}
    def exact_request(value):
        return json.dumps(vars(OperationRequest.from_arguments(value)), sort_keys=True, allow_nan=False)

    return exact_request(expected) == exact_request(arguments)


def request_differences(proposal, arguments):
    """The request fields that differ from the prepared proposal, by name."""
    expected = vars(OperationRequest.from_arguments(proposal.to_dict()))
    supplied = vars(OperationRequest.from_arguments(arguments))
    if "source_artifact_fingerprint" not in arguments["preconditions"]:
        expected["preconditions"] = {k: v for k, v in expected["preconditions"].items()
                                     if k != "source_artifact_fingerprint"}
    return sorted(key for key in expected if json.dumps(expected[key], sort_keys=True, default=str)
                  != json.dumps(supplied.get(key), sort_keys=True, default=str))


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


def unique_open_step(steps, operations, *, excluded=()):
    requested = sorted(operations)
    if any(step.proposal_ref is not None and step.status in {"pending", "awaiting", "running"}
           and set(requested).intersection(step.operation_ids) for step in steps):
        return None
    matches = [index for index, step in enumerate(steps)
               if step.status in _OPEN and step.proposal_ref is None and not step.completed_operation_ids
               and step.step_id not in excluded and sorted(step.operation_ids) == requested]
    return matches[0] if len(matches) == 1 else None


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
        if len(matches) == 1:
            index = unique_open_step(steps, operations, excluded=excluded)
            if index is not None and steps[index].step_id not in existing_ids:
                bound[index] = replace(steps[index], proposal_ref=PlanProposalRef.of(matches[0]))
    return tuple(bound)


def remember_prepared(repository, proposal, plan):
    ref = PlanProposalRef.of(proposal).to_dict()
    kind = _EXTENSION_PREPARED if plan else _PREPARED
    payload = {"plan_id": plan.plan_id, "version": plan.version, "proposal_ref": ref} if plan else ref
    repository.append_once(proposal.session_id, kind, payload, key=proposal.proposal_id, stage=kind)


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


def bind_current(store, proposal):
    from .plans import bind_step_proposals

    session_id = proposal.session_id
    if store.current(session_id) is None:
        return None
    return store.update(session_id, lambda current: bind_step_proposals(current, [proposal]))

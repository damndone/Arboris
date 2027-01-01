"""Persist plan revisions and bind exact approved proposals to execution receipts."""

from __future__ import annotations

import hashlib
import json
import mmap
import os
import re
import threading
from collections import Counter
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Callable

from ..canonical import load_request_json, sha256_canonical
from ..research_specifications import MAX_STEPS
from ..native_research_runtime import journal
from ..identity.business_identity import identity_value
from ..operation_approvals import PermissionClass, permission_class, strictest

STEP_STATUSES = ("pending", "running", "awaiting", "done", "skipped", "failed")
PLAN_STATUSES = ("draft", "approved", "needs_approval", "completed", "abandoned")
PLANNABLE = frozenset({PermissionClass.ANALYZE, PermissionClass.DERIVE, PermissionClass.MODIFY})


class PlanError(ValueError):
    """A plan that cannot be accepted, with a message the Agent can act on."""


class SavedStepsError(PlanError):
    """A revision refused for saved steps it dropped or redeclared, with their saved form to resend."""

    def __init__(self, message: str, keep_steps: list[dict[str, Any]]):
        super().__init__(message)
        self.keep_steps = keep_steps


@dataclass(frozen=True)
class PlanProposalRef:
    proposal_id: str
    revision: int
    fingerprint: str

    @classmethod
    def from_dict(cls, value: Any) -> "PlanProposalRef":
        if (not isinstance(value, dict) or set(value) != {"proposal_id", "revision", "fingerprint"}
                or not isinstance(value["proposal_id"], str)
                or not re.fullmatch(r"[A-Za-z0-9_-]{1,200}", value["proposal_id"])
                or type(value["revision"]) is not int or value["revision"] < 1
                or not isinstance(value["fingerprint"], str)
                or not re.fullmatch(r"[0-9a-f]{64}", value["fingerprint"])):
            raise PlanError("proposal_ref must contain an exact proposal_id, revision and fingerprint")
        return cls(**value)

    @classmethod
    def of(cls, proposal) -> "PlanProposalRef":
        return cls(proposal.proposal_id, proposal.revision, proposal.fingerprint)

    def to_dict(self) -> dict[str, Any]:
        return {"proposal_id": self.proposal_id, "revision": self.revision, "fingerprint": self.fingerprint}


@dataclass(frozen=True)
class PlanStep:
    step_id: str
    title: str
    operation_ids: tuple[str, ...]
    depends_on: tuple[str, ...] = ()
    expected_outputs: tuple[str, ...] = ()
    status: str = "pending"
    added_after_results: bool = False
    completed_operation_ids: tuple[str, ...] = ()
    proposal_ref: PlanProposalRef | None = None

    @property
    def permission_class(self) -> PermissionClass:
        return strictest(permission_class(op) for op in self.operation_ids) if self.operation_ids else PermissionClass.READ

    @property
    def has_execution_history(self):
        return bool(self.completed_operation_ids) or self.status in {"done", "running", "failed"}

    def matches_bound_operations(self, operations) -> bool:
        """Bound requests cover the same operations. Every non-analysis occurrence needs approval."""
        requested = Counter(operations)
        declared = Counter(self.operation_ids)
        return requested.keys() == declared.keys() and all(
            requested[op] == count or permission_class(op) == PermissionClass.ANALYZE
            for op, count in declared.items())

    def to_dict(self) -> dict[str, Any]:
        return {"step_id": self.step_id, "title": self.title, "operation_ids": list(self.operation_ids),
                "depends_on": list(self.depends_on), "expected_outputs": list(self.expected_outputs),
                "status": self.status, "added_after_results": self.added_after_results,
                "permission_class": self.permission_class.value,
                **({"proposal_ref": self.proposal_ref.to_dict()} if self.proposal_ref is not None else {}),
                **({"completed_operation_ids": list(self.completed_operation_ids)} if self.completed_operation_ids else {})}


@dataclass(frozen=True)
class Plan:
    plan_id: str
    version: int
    status: str
    question: str
    criteria: tuple[str, ...]
    steps: tuple[PlanStep, ...]
    allowed_classes: tuple[str, ...]
    budget: dict[str, int] = field(default_factory=dict)
    approved_version: int | None = None
    approved_at: str | None = None
    updated_at: str = ""
    completion: dict[str, Any] | None = None
    completion_evidence: dict[str, Any] | None = None
    task_requirements: dict[str, Any] | None = None

    delivery_request_sha256: str | None = field(default=None, compare=False, repr=False)

    def next_unprepared_operations(self):
        for i, step in enumerate(self.steps):
            if (step.status == "pending" and not step.proposal_ref and not step.completed_operation_ids
                    and _ready_step_index(self, step.operation_ids) == i):
                return step.operation_ids
        return ()

    def to_dict(self) -> dict[str, Any]:
        value = {"plan_id": self.plan_id, "version": self.version, "status": self.status, "question": self.question,
                "criteria": list(self.criteria), "steps": [step.to_dict() for step in self.steps],
                "allowed_classes": list(self.allowed_classes), "budget": dict(self.budget),
                "approved_version": self.approved_version, "approved_at": self.approved_at,
                "updated_at": self.updated_at}
        if self.completion is not None:
            value["completion"] = self.completion
        if self.completion_evidence is not None:
            value["completion_evidence"] = self.completion_evidence
        if self.task_requirements is not None:
            value["task_requirements"] = self.task_requirements
        return value

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "Plan":
        return cls(
            plan_id=value["plan_id"], version=int(value["version"]), status=value["status"],
            question=value["question"], criteria=tuple(value.get("criteria") or ()),
            steps=tuple(PlanStep(step_id=s["step_id"], title=s["title"], operation_ids=tuple(s["operation_ids"]),
                                 depends_on=tuple(s.get("depends_on") or ()),
                                 expected_outputs=tuple(s.get("expected_outputs") or ()),
                                 status=s.get("status", "pending"),
                                 added_after_results=bool(s.get("added_after_results")),
                                 completed_operation_ids=tuple(s.get("completed_operation_ids") or ()),
                                 proposal_ref=(PlanProposalRef.from_dict(s["proposal_ref"])
                                               if s.get("proposal_ref") is not None else None))
                        for s in value.get("steps") or ()),
            allowed_classes=tuple(value.get("allowed_classes") or ()), budget=dict(value.get("budget") or {}),
            approved_version=value.get("approved_version"), approved_at=value.get("approved_at"),
            updated_at=value.get("updated_at", ""),
            completion=value.get("completion"), completion_evidence=value.get("completion_evidence"),
            task_requirements=value.get("task_requirements"),
            delivery_request_sha256=value.get("delivery_request_sha256", ""),
        )


def plan_timestamp() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def resolve_dependencies(steps):
    graph = {}
    for step in steps:
        if step.step_id in graph:
            raise PlanError("Use a unique step id for each plan operation.")
        graph[step.step_id] = set(step.depends_on)
    done: set[str] = set()
    while graph:
        ready = [node for node, deps in graph.items() if deps <= done]
        if not ready:
            break
        for node in ready:
            done.add(node)
            graph.pop(node)
    return done, graph


def approve(plan: Plan) -> Plan:
    if plan.status not in {"draft", "needs_approval"}:
        raise PlanError(f"a {plan.status} plan cannot be approved")
    return replace(plan, status="approved", approved_version=plan.version,
                   approved_at=identity_value(owner="agent.plan.approve", slot="approved_at",
                                              inputs=plan.to_dict(), create=plan_timestamp),
                   updated_at=identity_value(owner="agent.plan.approve", slot="updated_at",
                                             inputs=plan.to_dict(), create=plan_timestamp))


def remaining_operations(step: PlanStep, covered: tuple[str, ...] | None = None) -> Counter:
    needed = Counter(step.operation_ids)
    for op in needed:
        if permission_class(op) == PermissionClass.ANALYZE:
            needed[op] = 1
    return needed - Counter(step.completed_operation_ids if covered is None else covered)


def _carrying_workflow(outstanding: Counter, received: Counter) -> Counter:
    """The workflow around a step's operations has no receipt of its own; it ran once all of them have one."""
    from ..contracts.workflow.contracts import WORKFLOW_OPERATION_ID

    return outstanding if received and outstanding.keys() == {WORKFLOW_OPERATION_ID} else Counter()


def _verified_done(step: PlanStep) -> bool:
    return step.status == "done" and not remaining_operations(step)


def verified_step_ids(steps):
    """A stored receipt covers a step only when its entire dependency chain is covered."""
    done, _ = resolve_dependencies(step for step in steps if _verified_done(step))
    return done


def _binding_reserved(plan, requested, ref):
    return any(step.proposal_ref is not None and (
        (ref is not None and step.proposal_ref.proposal_id == ref.proposal_id)
        or (step.status in {"pending", "running", "awaiting"} and requested.keys() & set(step.operation_ids)))
        for step in plan.steps)


def _ready_step_index(plan: Plan, operation_ids: list[str], proposal_ref: PlanProposalRef | None = None,
                      *, bound_preflight_ready: bool = True) -> int | None:
    """Select one covering open step, in plan order, after every dependency succeeded."""

    requested = Counter(operation_ids)
    if not requested:
        return None
    done = verified_step_ids(plan.steps)
    open_statuses = {"pending", "running", "awaiting"}
    binding_reserved = _binding_reserved(plan, requested, proposal_ref)
    mutable_requests = {op: count for op, count in requested.items()
                        if permission_class(op) != PermissionClass.ANALYZE}
    for index, step in enumerate(plan.steps):
        declared = set(step.operation_ids)
        if (step.status not in open_statuses or not requested.keys() <= declared
                or not all(dependency in done for dependency in step.depends_on)):
            continue
        if step.proposal_ref is None:
            remaining = remaining_operations(step)
            matches = not binding_reserved and all(count <= remaining[op] for op, count in mutable_requests.items())
        else:
            matches = (bound_preflight_ready and step.proposal_ref == proposal_ref
                       and step.matches_bound_operations(requested))
        if matches:
            return index
    return None


next_unprepared_operations = Plan.next_unprepared_operations


def _mismatch_reason(plan, ref, operations):
    done = verified_step_ids(plan.steps)
    for step in plan.steps:
        bound = step.proposal_ref
        if bound and ref and bound.proposal_id == ref.proposal_id:
            if bound.revision != ref.revision:
                return f"Step {step.step_id} requires proposal revision {bound.revision}."
            if bound.fingerprint != ref.fingerprint:
                return f"The proposal fingerprint differs from step {step.step_id}."
            if not step.matches_bound_operations(operations):
                return f"The operation list differs from step {step.step_id}."
            if step.status not in OPEN_STATES | {"running"}:
                return f"Step {step.step_id} is already {step.status}."
        elif not step.matches_bound_operations(operations) or step.status not in OPEN_STATES:
            continue
        missing = set(step.depends_on) - done
        if missing:
            return f"Step {step.step_id} requires successful receipts for {', '.join(sorted(missing))}."
        if bound and ref and bound.proposal_id != ref.proposal_id:
            return f"Step {step.step_id} is bound to a different proposal."
    return None


def scope_for(plan: Plan | None, operation_ids: list[str], *, executed_steps: int = 0,
              proposal_ref: PlanProposalRef | None = None, bound_preflight_ready: bool = False) -> dict[str, Any]:
    """What the permission engine needs to know about a request and the approved plan."""

    if plan is None:
        return {"in_plan": False, "allowed_classes": []}
    gaps = [{"step_id": step.step_id,
             "missing_operation_ids": sorted(remaining_operations(step).elements())}
            for step in plan.steps if step.status == "done" and not _verified_done(step)]
    in_plan = plan.status == "approved" and _ready_step_index(plan, operation_ids, proposal_ref,
                                                              bound_preflight_ready=bound_preflight_ready) is not None
    reason = None if in_plan or plan.status != "approved" else _mismatch_reason(plan, proposal_ref, operation_ids)
    max_steps = int(plan.budget.get("steps") or 0)
    return {"in_plan": in_plan, "allowed_classes": list(plan.allowed_classes),
            **({"mismatch_reason": reason} if reason else {}),
            "within_budget": not max_steps or executed_steps < max_steps,
            "plan_id": plan.plan_id, "plan_version": plan.version,
            **({"plan_recovery": {"code": "PLAN_EXECUTION_COVERAGE_UNVERIFIED", "steps": gaps,
                "guidance": "Old done labels lack successful execution coverage. Inspect/reconcile the original bound operation receipts, or ask the person to revise the plan for a controlled rerun. No operation was automatically rerun."}} if gaps else {})}


def proposal_scope(plan, proposal, project_root, *, auto, ready):
    from ..services.research_history import proposal_matches_plan_source
    from .proposals import operation_ids

    ref = PlanProposalRef.of(proposal)
    scope = scope_for(plan, operation_ids(proposal), executed_steps=sum(s.status == "done" for s in plan.steps),
                      proposal_ref=ref, bound_preflight_ready=ready)
    source = (plan.completion or {}).get("source")
    mismatch = auto and source is not None and scope["in_plan"] and not proposal_matches_plan_source(project_root, proposal, source)
    if mismatch:
        scope["in_plan"] = False
    return dict(scope, proposal_ref=ref, session_id=proposal.session_id, plan_snapshot=plan), mismatch


def _with_receipt(step: PlanStep, operation_ids: list[str], status: str) -> PlanStep:
    """Both confirmation and Auto paths accumulate only successful receipt types."""
    if status == "failed":
        return replace(step, status="failed")
    if status != "completed":
        return step
    remaining = remaining_operations(step)
    received = remaining & Counter(operation_ids)
    received += _carrying_workflow(remaining - received, received)
    covered = tuple(sorted((*step.completed_operation_ids, *received.elements())))
    return replace(step, completed_operation_ids=covered,
                   status="done" if received == remaining else step.status)


def _record_step_receipt(plan, index, operation_ids, status, proposal_ref):

    completed = _with_receipt(plan.steps[index], operation_ids, status)
    if (proposal_ref is not None and completed.status in {"done", "failed"}
            and unique_open_step(plan.steps, operation_ids) == index
            and all(s.proposal_ref != proposal_ref for s in plan.steps)):
        return replace(completed, proposal_ref=proposal_ref)
    return completed


def _finished(steps) -> bool:
    done = verified_step_ids(steps)
    return all(step.status == "skipped" or step.step_id in done for step in steps)


def _work_ended(plan):
    """In Ask mode each step may be confirmed on its own, so a plan can be finished without a plan approval."""
    return plan.status == "completed" or (plan.status in {"draft", "approved"} and _finished(plan.steps)
                                          and any(step.status == "done" for step in plan.steps))


def awaits_approval(plan):
    """A plan with work left that the person has not approved as it stands."""
    return plan.status in {"draft", "needs_approval"} and plan.approved_version != plan.version and not _work_ended(plan)


def finished_at(history, plan):
    """When the work of this plan ended, or None while some of it is still open."""
    ended = None
    for row in reversed(history):
        if row.plan_id != plan.plan_id or not _work_ended(row):
            break
        ended = row.updated_at
    return ended


def mark_executed(plan: Plan, operation_ids: list[str], status: str, *, proposal_ref: PlanProposalRef | None = None) -> Plan:
    """Mark the same ready covering step that can supply plan authority."""

    return _apply_receipt(plan, operation_ids, status, proposal_ref, confirmed=False)


def mark_covered(plan: Plan, operation_ids: list[str], status: str, *, proposal_ref: PlanProposalRef | None = None) -> Plan:
    """A user-confirmed workflow can cover several dependent unbound steps."""
    return _apply_receipt(plan, operation_ids, status, proposal_ref, confirmed=True)


def _apply_receipt(plan, operation_ids, status, proposal_ref, *, confirmed, one_step=True):
    if status not in {"completed", "failed"} or plan.status in {"completed", "abandoned"}:
        return plan
    selected = _ready_step_index(plan, operation_ids, proposal_ref) if one_step else None
    steps = list(plan.steps)
    if selected is not None:
        steps[selected] = _record_step_receipt(plan, selected, operation_ids, status, proposal_ref)
    elif confirmed and not _binding_reserved(plan, Counter(operation_ids), proposal_ref):
        unused = Counter(operation_ids)
        progressed = True
        while progressed:
            progressed = False
            done = verified_step_ids(steps)
            for index, step in enumerate(steps):
                needed = remaining_operations(step)
                if (step.proposal_ref is None and step.status in {"pending", "running", "awaiting"} and needed
                        and not (missing := needed - unused) - _carrying_workflow(missing, needed & unused)
                        and all(item in done for item in step.depends_on)):
                    steps[index] = _with_receipt(step, list(needed.elements()), status)
                    unused -= needed
                    progressed = status == "completed"
                    if progressed:
                        break
    return _with_steps(plan, steps, operation_ids, status, confirmed=confirmed)


def _with_steps(plan, steps, operation_ids, status, *, confirmed):
    if tuple(steps) == plan.steps:
        return plan
    owner = "agent.plan.mark_covered" if confirmed else "agent.plan.mark_executed"
    return replace(plan, steps=tuple(steps), status="completed" if _finished(steps) and plan.status == "approved" else plan.status,
                   updated_at=identity_value(owner=owner, slot="updated_at",
                                             inputs={"previous": plan.to_dict(), "operation_ids": operation_ids,
                                                     "status": status}, create=plan_timestamp))


def _give_named(plan, waiting, status, ref):
    """Give each step in ``waiting`` its operations once its prerequisites are done; the rest stay in ``waiting``."""
    steps, ahead = list(plan.steps), OPEN_STATES | {"running"}
    while True:
        done = verified_step_ids(steps)
        index = next((index for index, step in enumerate(steps)
                      if step.step_id in waiting and all(item in done for item in step.depends_on)), None)
        if index is None:
            return _with_steps(plan, steps, [op for step in steps for op in step.completed_operation_ids], status, confirmed=True)
        step = steps[index]
        received = _with_receipt(replace(step, status="pending", proposal_ref=ref), waiting.pop(step.step_id), status)
        if received.status in {"done", "failed"} or step.status in ahead and step.proposal_ref is None:
            steps[index] = received


def _specs_by_step(record):
    return {(step["step_id"], step["operation_id"]): step.get("spec") or {} for step in record.changes.get("steps") or ()}


PREPARED = "plan_step_prepared"
EXTENSION_PREPARED = "plan_extension_prepared"
OPEN_STATES = {"pending", "awaiting"}


def unique_open_step(steps, operations, *, excluded=()):
    requested = sorted(operations)
    if any(step.proposal_ref is not None and step.status in {"pending", "awaiting", "running"}
           and set(requested).intersection(step.operation_ids) for step in steps):
        return None
    matches = [index for index, step in enumerate(steps)
               if step.status in OPEN_STATES and step.proposal_ref is None and not step.completed_operation_ids
               and step.step_id not in excluded and sorted(step.operation_ids) == requested]
    return matches[0] if len(matches) == 1 else None


def activation_key(ref):
    return f"plan_activation:{ref.proposal_id}:{ref.revision}:{ref.fingerprint}"


def _same_branch_revision(repository, session_id, original, ref):
    from ..research_contracts import same_request
    from .proposals import ProposalStore

    if original.proposal_id != ref.proposal_id or original.revision >= ref.revision:
        return False
    revisions = ProposalStore(repository.root, create=False).revisions(ref.proposal_id)
    if (len(revisions) != ref.revision or PlanProposalRef.of(revisions[original.revision - 1]) != original
            or PlanProposalRef.of(revisions[-1]) != ref
            or any(row.revision != i or row.session_id != session_id or row.chain_id != revisions[0].chain_id
                   or not row.has_valid_fingerprint() for i, row in enumerate(revisions, 1))):
        return False
    entry = repository.branch_stage(session_id, ref.proposal_id, f"operation_proposal_revision:{ref.revision}")
    entries = [entry] if entry else repository.get_branch(session_id, payload_entry_types=frozenset({"custom_message"}))
    return any(item.session_id == session_id and item.entry_type == "custom_message"
               and item.payload.get("message_type") == "operation_proposal_revision"
               and same_request(item.payload.get("proposal"), revisions[-1].to_dict()) for item in entries)


@contextmanager
def locked_preparation(repository, session_id, ref, *, retry=None):
    """Hold the branch stable while consuming a preparation, including legacy proposals without a receipt."""
    if retry is None:
        retry = activation_key(ref), "operation_proposal"
    with repository.locked_stage(session_id, ref.proposal_id, (EXTENSION_PREPARED, PREPARED), retry=retry) as prior:
        if prior is not None:
            payload = prior.payload
            value = payload if prior.entry_type == PREPARED else payload.get("proposal_ref")
            original = PlanProposalRef.from_dict(value)
            if prior.entry_type != prior.idempotency["stage"] or (original != ref
                    and not _same_branch_revision(repository, session_id, original, ref)):
                raise PlanError("A prepared proposal must match the exact original revision.")
        yield prior


def revision_digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                    separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def receipt_snapshot(plan):
    """Bind the confirmed operation to the exact plan, including absence and request ownership."""
    if plan is None:
        return {}
    return {"plan_id": plan.plan_id, "version": plan.version,
            "sha256": sha256_canonical([plan.to_dict(), plan.delivery_request_sha256])}


def check_receipt_snapshot(record, plan):
    from .operation_records import completed_steps

    if record.status == "completed" and completed_steps(record) is None:
        raise PlanError("The operation receipt is inconsistent. Review the recorded execution before advancing the plan.")
    execution = getattr(record, "execution", {})
    if "confirmed_plan" in execution and execution["confirmed_plan"] != receipt_snapshot(plan):
        raise PlanError("The plan changed after confirmation. Keep the original execution and review the current plan.")


class PlanStore:
    """One append-only JSONL history per session: every version is kept."""

    _lock = threading.Lock()

    def __init__(self, workbench_root: Path) -> None:
        self.root = Path(workbench_root) / "plans"

    def _path(self, session_id: str) -> Path:
        if not session_id or Path(session_id).name != session_id or session_id in {".", ".."}:
            raise PlanError("invalid plan session identifier")
        return self.root / f"{session_id}.jsonl"

    @staticmethod
    def _declared_request(row):
        """Only the server-bound request present when this plan question was declared."""
        requirements = row.get("task_requirements") or {}
        source = requirements.get("latest_request") or {}
        if requirements.get("status") != "verified":
            return ""
        digest = source.get("sha256")
        if not isinstance(digest, str) or not re.fullmatch("[0-9a-f]{64}", digest):
            return ""
        if source.get("kind") == "user_message" and source.get("session_id") and source.get("entry_id"):
            return digest
        if source.get("kind") == "human_plan_edit" and source.get("plan_id") == row["plan_id"]:
            return sha256_canonical(row["question"])
        return ""

    @staticmethod
    def _newest_first(contents: bytes | mmap.mmap):
        end = len(contents)
        while end > 0:
            start = contents.rfind(b"\n", 0, end) + 1
            line = contents[start:end]
            if line.strip():
                yield load_request_json(line.decode("utf-8"))
            end = start - 1

    @classmethod
    def _last_row(cls, contents: bytes | mmap.mmap) -> dict[str, Any] | None:
        rows = cls._newest_first(contents)
        latest = next(rows, None)
        if latest is None or "delivery_request_sha256" in latest:
            return latest
        declaration = latest
        for row in rows:
            if (row["plan_id"], row["question"]) != (latest["plan_id"], latest["question"]):
                break
            declaration = row
        return cls._restore_origin(latest, declaration)

    @classmethod
    def _restore_origin(cls, row, declaration):
        if "delivery_request_sha256" not in row:
            row["delivery_request_sha256"] = cls._declared_request(declaration)
        return row

    def _user_at_declaration(self, session_id):
        """A direct initial save can follow the actual user's message without a binder yet."""
        from .sessions import EntryRef, JsonlSessionRepository
        from ..services.research_requirements import CONTINUATION
        repository = JsonlSessionRepository(self.root.parent, create=False)
        try:
            leaf = repository.get_metadata(session_id).get("leaf_entry_id")
            entry = repository.get_entry(EntryRef(session_id, leaf)) if leaf else None
        except (KeyError, FileNotFoundError):
            return ""
        if entry is not None and entry.entry_type == "message" and entry.payload.get("role") == "user":
            text = entry.payload.get("content")
            if isinstance(text, str) and text.strip() and not CONTINUATION.fullmatch(text.strip()):
                return sha256_canonical(text)
        return ""

    def _current_row(self, session_id: str, *, writing=False) -> dict[str, Any] | None:
        path = self._path(session_id)
        if not path.is_file():
            return None
        with path.open("rb") as stream:
            if not os.fstat(stream.fileno()).st_size:
                return None
            with mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as history:
                if writing and history[-1:] != b"\n":
                    raise PlanError("incomplete plan history needs reconciliation")
                return self._last_row(history)

    def current(self, session_id: str) -> Plan | None:
        row = self._current_row(session_id)
        return Plan.from_dict(row) if row is not None else None

    def _history_rows(self, session_id):
        path = self._path(session_id)
        if not path.is_file():
            return
        declaration = None
        with path.open("rb") as stream:
            for line in stream:
                if line.strip():
                    row = load_request_json(line.decode("utf-8"))
                    if not declaration or (row["plan_id"], row["question"]) != (declaration["plan_id"], declaration["question"]):
                        declaration = row
                    yield self._restore_origin(row, declaration)

    def history(self, session_id: str) -> list[Plan]:
        return [Plan.from_dict(row) for row in self._history_rows(session_id)]

    def committed_edit(self, session_id, snapshot):
        """Verify the first committed revision against the edit intent and return its predecessor."""
        current = Plan.from_dict(snapshot)
        with self._path(session_id).open("rb") as stream:
            with mmap.mmap(stream.fileno(), 0, access=mmap.ACCESS_READ) as history:
                found = None
                for row in self._newest_first(history):
                    if row["plan_id"] != current.plan_id:
                        break
                    if row["version"] == current.version:
                        found = row
                    elif row["version"] < current.version:
                        if row["version"] + 1 == current.version and found and Plan.from_dict(found) == current:
                            return Plan.from_dict(row)
                        break
        raise PlanError("Review the research question again. Its plan edit was not committed.")

    def approved_snapshot(self, session_id, snapshot):
        from ..research_contracts import same_request

        if isinstance(snapshot, dict):
            for row in self._history_rows(session_id):
                if (row["status"] == "approved" and row["plan_id"] == snapshot.get("plan_id")
                        and row["version"] == snapshot.get("version")):
                    plan = Plan.from_dict(row)
                    if same_request(receipt_snapshot(plan), snapshot):
                        return plan
        raise PlanError("The original approved plan could not be verified.")

    @contextmanager
    def locked(self, session_id: str):
        """Hold one fully committed revision through an admission or confirmation."""
        with self._writer(session_id):
            row = self._current_row(session_id, writing=True)
            yield Plan.from_dict(row) if row is not None else None

    @contextmanager
    def _writer(self, session_id):
        with self._lock, journal(self._path(session_id)) as publish:
            yield publish

    def _append(self, transaction, plan: Plan, *, operation_record_id: str | None = None) -> Plan:
        """Publish against the exact version read inside the locked transaction."""
        session_id, previous, publish = transaction
        from ..services.analysis_integrity import guard_primary

        guard_primary(self.root.parent, session_id, previous, plan)
        record_ids = list(previous.get("covered_operation_records", ())) if previous and previous["plan_id"] == plan.plan_id else []
        if operation_record_id is not None:
            record_ids.append(operation_record_id)
        row = plan.to_dict()
        if previous and (previous["plan_id"], previous["question"]) == (plan.plan_id, plan.question):
            origin = previous["delivery_request_sha256"]
        elif previous is None and plan.delivery_request_sha256 is not None:
            origin = plan.delivery_request_sha256
        else:
            origin = self._declared_request(row)
            if not origin and previous is None and plan.task_requirements is None:
                origin = self._user_at_declaration(session_id)
        row["delivery_request_sha256"] = origin
        if record_ids:
            row["covered_operation_records"] = record_ids
        publish(json.dumps(row, ensure_ascii=False, allow_nan=False).encode("utf-8"))
        return replace(plan, delivery_request_sha256=origin)

    def save(self, session_id: str, plan: Plan) -> Plan:
        """Append a caller-owned snapshot; compound product changes use update."""
        with self._writer(session_id) as publish:
            return self._append((session_id, self._current_row(session_id, writing=True), publish), plan)

    def _verified_replacement(self, plan, record, operations, ref):
        """Match an already confirmed fit under the receipt lock, never during authorization."""
        from ..research_contracts import same_request
        from .operation_records import OperationRecord
        from .proposals import ProposalStore

        if (not isinstance(record, OperationRecord) or record.status != "completed"
                or not record.execution.get("confirmed_plan") or plan.status not in {"approved", "draft"}
                or any(step.proposal_ref == ref for step in plan.steps)):
            return plan
        candidates = [s for s in plan.steps if s.status == "failed" and s.proposal_ref
                      and Counter(s.operation_ids) == Counter(operations) and not s.completed_operation_ids]
        if not candidates:
            return plan
        store = ProposalStore(self.root.parent, create=False)
        matches = []
        try:
            actual = store.latest_revision(ref.proposal_id)
            record.require_verified_result(actual)
            for step in candidates:
                failed = store.latest_revision(step.proposal_ref.proposal_id)
                if (PlanProposalRef.of(failed) == step.proposal_ref and failed.has_valid_fingerprint()
                        and all(same_request(getattr(failed, k), getattr(actual, k)) for k in (
                            "session_id", "chain_id", "operation_id", "operation_version",
                            "target", "preconditions", "changes"))):
                    matches.append(step)
        except (KeyError, OSError, ValueError, TypeError):
            return plan
        if len(matches) != 1:
            return plan
        reopened = replace(matches[0], status="pending", proposal_ref=ref)
        candidate = replace(plan, steps=tuple(reopened if s == matches[0] else s for s in plan.steps))
        updated = mark_covered(candidate, operations, "completed", proposal_ref=ref)
        return updated if reopened.step_id in verified_step_ids(updated.steps) else plan

    def _prior_specs(self, session_id, steps, proposals):
        """The settings each step was last tried or offered with: its own card, or else a failure counted for this plan."""
        from .operation_records import OperationRecordStore

        records, specs = OperationRecordStore(self.root.parent, create=False), {}
        for record_id in (self._current_row(session_id) or {}).get("covered_operation_records", ()):
            record = records.get(record_id)
            if record.status == "failed":
                specs.update(_specs_by_step(record))
        for step in steps:
            if step.proposal_ref is not None:
                card = _specs_by_step(proposals.latest_revision(step.proposal_ref.proposal_id))
                for op in step.operation_ids:
                    offered = [key for key in card if key[1] == op]
                    if key := next((key for key in offered if key[0] == step.step_id or len(offered) == 1), None):
                        specs[step.step_id, op] = card[key]
        return specs

    def _named_in_draft(self, session_id, plan, record, operations, ref):
        """Give confirmed work to the steps of a never approved plan that it names, or return None when it names none.

        Such a plan grants nothing and each step is confirmed on its own card, so a failed, declined or edited card binds
        nothing here. An approved plan keeps its binding, because other settings are not the work that was approved.
        """
        from ..contracts.workflow.contracts import WORKFLOW_OPERATION_ID
        from ..contracts.workflow.graph import declared_outcomes
        from .operation_records import OperationRecord
        from .proposals import ProposalStore

        if (not isinstance(record, OperationRecord) or plan.status != "draft" or plan.approved_version is not None
                or not record.execution.get("confirmed_plan") or any(step.proposal_ref == ref for step in plan.steps)):
            return None
        ran = _specs_by_step(record)
        named = {step.step_id: keys for step in plan.steps
                 if (keys := [key for op in dict.fromkeys(step.operation_ids) if (key := (step.step_id, op)) in ran])}
        if not named:
            return None
        other = list((Counter(operations) - Counter(op for keys in named.values() for _, op in keys)).elements())
        other = other if set(other) - {WORKFLOW_OPERATION_ID} else []
        completed, ahead = record.status == "completed", OPEN_STATES | {"running"}
        steps = [step for step in plan.steps if step.step_id in named
                 and (step.status in ahead and (completed or step.proposal_ref is None)
                      or completed and step.status == "failed" and not step.completed_operation_ids)]
        if completed and steps:
            proposals = ProposalStore(self.root.parent, create=False)
            try:
                record.require_verified_result(proposals.latest_revision(ref.proposal_id))
                prior = self._prior_specs(session_id, steps, proposals)
            except (KeyError, OSError, ValueError, TypeError):
                return plan
            steps = [step for step in steps
                     if step.status in ahead and step.proposal_ref is None
                     or any(key in prior and declared_outcomes(prior[key]) == declared_outcomes(ran[key])
                            for key in named[step.step_id])]
        bound = ref if len(steps) == 1 and steps[0].matches_bound_operations(operations) else None
        waiting = {step.step_id: operations if bound else [op for _, op in named[step.step_id]] for step in steps}
        after = _give_named(plan, waiting, record.status, bound)
        if other and not bound:
            after = _apply_receipt(after, other, record.status, ref, confirmed=True, one_step=False)
            after = _give_named(after, waiting, record.status, None)
        return after

    def apply_receipt(self, session_id, record, *, approved_plan=None, proposal=None):
        """Consume the durable execution once, under the same lock as plan edits."""
        from .proposals import operation_ids

        if record.status not in {"completed", "failed"}:
            return self.current(session_id), []
        changed = []

        def apply(current):
            check_receipt_snapshot(record, current)
            if approved_plan is not None and current != approved_plan:
                raise PlanError("plan changed during execution")
            if current is None:
                return None
            if getattr(record, "agent_session_id", None) != session_id:
                raise PlanError("execution receipt belongs to another session")
            ref = PlanProposalRef(record.proposal_id, record.proposal_revision, record.proposal_fingerprint)
            if proposal is not None and ref != PlanProposalRef.of(proposal):
                raise PlanError("execution receipt belongs to another proposal")
            operations = operation_ids(record)
            if proposal is not None and operations != operation_ids(proposal):
                raise PlanError("execution receipt has different operations")
            after = self._named_in_draft(session_id, current, record, operations, ref)
            if after is None:
                mark = mark_executed if approved_plan is not None else mark_covered
                after = mark(current, operations, record.status, proposal_ref=ref)
            if after is current and approved_plan is None:
                after = self._verified_replacement(current, record, operations, ref)
            changed.extend(new.step_id for old, new in zip(current.steps, after.steps) if old.status != new.status)
            return after

        return self._update(session_id, apply, getattr(record, "record_id", None), receipt=True), changed

    def update(self, session_id: str, change: Callable[[Plan | None], Plan], *, operation_record_id: str | None = None) -> Plan:
        """Serialize read/validate/write across instances and worker processes.

        A failed callback cannot grant plan authority. Callbacks may first
        write idempotent intent records; those records alone grant nothing.
        """
        return self._update(session_id, change, operation_record_id, receipt=False)

    def update_existing(self, session_id, change):
        """Bind to the exact locked version or record preparation before any plan exists."""
        return self._update(session_id, change, None, receipt=False, allow_absent=True)

    def _update(self, session_id, change, operation_record_id, *, receipt, allow_absent=False):
        with self._writer(session_id) as publish:
            row = self._current_row(session_id, writing=True)
            previous = Plan.from_dict(deepcopy(row)) if row is not None else None
            if row and operation_record_id is not None and operation_record_id in row.get("covered_operation_records", ()):
                return previous
            updated = change(previous)
            if (receipt or allow_absent) and previous is None and updated is None:
                return None
            if receipt and not operation_record_id:
                raise PlanError("missing execution receipt identity")
            if not isinstance(updated, Plan):
                raise PlanError("plan update must return a Plan")
            if updated != previous:
                transaction = session_id, row, publish
                if operation_record_id is None:
                    return self._append(transaction, updated)
                return self._append(transaction, updated, operation_record_id=operation_record_id)
            return updated

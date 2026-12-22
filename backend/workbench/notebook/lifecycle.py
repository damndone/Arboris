"""Shared notebook lifecycle rules, revision publication and freshness checks."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from ..custom_capability.canonical import domain_digest
from ..capability_factory.notebook_binding import CapabilityResolutionBinding
from .errors import (
    OptionRevisionStale,
    OptionExecutionReceiptRequired,
    OptionLifecycleTransitionInvalid,
    OptionMaterializationRequired,
)
from ..contracts.agent.notebook_option import NotebookOptionRevision, OptionExecution
from .context import NotebookPlanningContextV1, freshness_dependency_fingerprint
from ..services.server_run_artifacts import ServerOwnedArtifactManifestError, read_server_owned_run_artifacts
from .trace import ContextBlobStore, TraceWriter
from .store import RECORD_LIFECYCLE, OptionView, StoredRevision


MAX_OPTIONS_PER_BATCH = 3


_REGISTRY_RISK_TO_OPTION_RISK = {
    "none": "low",
    "read": "low",
    "readonly": "low",
    "mutating": "medium",
    "high": "high",
}


def _execution_modes_for(
    risk_level: str, operation_id: str | None = None
) -> tuple[str, ...]:
    """Expose only the execution mode explicitly allowed by the operation."""

    if risk_level == "low":
        return ("materialize_only", "confirm_and_execute")
    if risk_level == "high" and operation_id == "model.custom":
        return ("materialize_only", "experimental_confirm_and_execute")
    return ("materialize_only",)


def notebook_scopes(notebook):
    return (("project", notebook.project_id), ("run_family", notebook.run_family_id))


def require_execution_mode(revision, proposal):
    modes = _execution_modes_for(revision.risk_level, proposal.operation_id)
    if len(modes) < 2 or modes[1] not in revision.execution_modes:
        raise OptionRevisionStale.for_revision(
            revision, "the current option does not offer its server-approved execution mode",
            reason="execution_mode_not_offered")
    return modes[1]


def bound_operation(revision, proposal, binding):
    requested = proposal.changes.get("operation", proposal.operation_id)
    if binding is None or requested not in binding.allowed_operations:
        raise OptionRevisionStale.for_revision(
            revision, "the reviewed capability operation is not admitted by the current binding",
            reason="authorization_operation_not_admitted")
    return proposal.operation_id if proposal.operation_id == "model.custom" else requested


def execution_binding_fields(current, binding, proposal):
    return {
        "operation_id": bound_operation(current, proposal, binding),
        "binding_revision": 1,
        "capability_resolution_binding_ref": binding.content_digest,
        "capability_ref": binding.implementation_ref,
        "bundle_ref": binding.dependency_bundle_ref,
        "evidence_ref": binding.assessment_ref,
        "admission_ref": binding.admission_ref,
        "runtime_policy_ref": binding.runtime_policy_ref,
        "freshness_cursor_ref": binding.validity_cursor_ref,
        "input_graph_fingerprint": current.generation_context_hash,
        "freshness_dependency_fingerprint": current.freshness_dependency_fingerprint,
        "artifact_contract_ref": _artifact_contract_ref(current.artifact_contract),
        "consumer_projection_ref": _consumer_projection_ref(binding),
    }


def _artifact_contract_ref(contract: Any) -> str:
    return domain_digest("workbench.notebook.artifact_contract/v1", contract.to_dict())


def _consumer_projection_ref(binding: CapabilityResolutionBinding) -> str:
    return domain_digest(
        "workbench.capability_factory.consumer_projection/v1",
        {"allowed_consumers": list(binding.allowed_consumers)},
    )


_LIFECYCLE_TRANSITIONS: dict[str, frozenset[str]] = {
    "proposed": frozenset({"selected", "deferred", "rejected", "archived"}),
    "deferred": frozenset({"selected", "rejected", "archived"}),
    "selected": frozenset({"deferred", "rejected", "materialized", "archived"}),
    "materialized": frozenset({"selected", "executing", "archived"}),
    "executing": frozenset({"executed", "materialized"}),
    "executed": frozenset(),
    "rejected": frozenset(),
    "archived": frozenset(),
}


_LEGACY_LIFECYCLE_TRANSITIONS: dict[str, frozenset[str]] = {
    "proposed": frozenset({"selected", "deferred", "rejected", "archived"}),
    "deferred": frozenset({"selected", "rejected", "archived"}),
    "selected": frozenset({"deferred", "rejected", "executing", "archived"}),
    "executing": frozenset({"executed", "selected"}),
    "executed": frozenset(),
    "rejected": frozenset(),
    "archived": frozenset(),
}


_DECISION_TO_LIFECYCLE = {
    "selected": "selected",
    "deferred": "deferred",
    "rejected": "rejected",
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


FRESH = "fresh"


STALE = "stale"


REVALIDATING = "revalidating"


def _compare(
    revision: NotebookOptionRevision, context: NotebookPlanningContextV1
) -> tuple[bool, str]:
    observed = freshness_dependency_fingerprint(context)
    return observed == revision.freshness_dependency_fingerprint, observed


def evaluate_option_freshness(
    revision: NotebookOptionRevision, context: NotebookPlanningContextV1
) -> str:
    """Pure read. Writes nothing, decides nothing, grants nothing."""

    matches, _ = _compare(revision, context)
    return FRESH if matches else STALE


def assert_executable(
    revision: NotebookOptionRevision, context: NotebookPlanningContextV1
) -> None:
    """The gate. Recomputes at confirm time, refuses on any divergence.

    Note what is *not* consulted: `generation_context_hash`. It changes whenever
    a sibling option is written, and gating on it would make every batch stale
    itself (spec §4.0).
    """

    matches, observed = _compare(revision, context)
    if matches:
        return
    raise OptionRevisionStale(
        f"option {revision.option_id} revision {revision.option_revision} was pinned to "
        f"freshness fingerprint {revision.freshness_dependency_fingerprint}, but the "
        f"current context fingerprints as {observed}; it must be revalidated before it "
        "can be executed",
        option_id=revision.option_id,
        requested_revision=revision.option_revision,
        current_revision=revision.option_revision,
        reason="freshness_dependency_changed",
        pinned_freshness_dependency_fingerprint=revision.freshness_dependency_fingerprint,
        observed_freshness_dependency_fingerprint=observed,
    )


def freshness_details(
    revision: NotebookOptionRevision, context: NotebookPlanningContextV1
) -> dict[str, Any]:
    matches, observed = _compare(revision, context)
    return {
        "freshness_status": FRESH if matches else STALE,
        "pinned_freshness_dependency_fingerprint": (
            revision.freshness_dependency_fingerprint
        ),
        "observed_freshness_dependency_fingerprint": observed,
        "evaluated_at_read_time": True,
        "grants_execution_permission": False,
    }


__all__ = [
    "FRESH",
    "REVALIDATING",
    "STALE",
    "assert_executable",
    "evaluate_option_freshness",
    "freshness_details",
]


def _lifecycle_record(option_id, *, revision, from_status, to_status, actor, reason):
    return dict(record_type=RECORD_LIFECYCLE, option_id=option_id, option_revision=revision,
                from_status=from_status, to_status=to_status, actor=actor, reason=reason)


def execution_for(current, run_id=None):
    return OptionExecution(
        option_id=current.option_id, option_revision=current.option_revision,
        proposal_id=current.typed_proposal_id, proposal_revision=current.typed_proposal_revision,
        freshness_dependency_fingerprint=current.freshness_dependency_fingerprint,
        generation_context_id=current.generation_context_id, run_id=run_id)


def require_confirmable(view):
    if view.lifecycle_status not in {"proposed", "deferred", "selected"}:
        raise OptionLifecycleTransitionInvalid(
            f"option {view.option_id} is {view.lifecycle_status}; only a proposed, deferred or selected option can be confirmed",
            option_id=view.option_id, lifecycle_status=view.lifecycle_status)


def trace_execution_start(trace, current, *, workflow=False):
    if trace is None:
        return
    payload = {"option_id": current.option_id, "option_revision": current.option_revision,
               "proposal_id": current.typed_proposal_id, "proposal_revision": current.typed_proposal_revision}
    if not workflow:
        payload["freshness_dependency_fingerprint"] = current.freshness_dependency_fingerprint
    trace.emit("option.execution.started", payload=payload)


class ServiceLifecycle:
    def _append_revision(self, notebook_id: str, stored: StoredRevision, *, context: Any, expected=None) -> None:
        """Append a revision and keep the context it was generated against, so changed premises can be named.

        `context` is None only for a revision with no generating context of its own.
        """

        if context is not None:
            from .context import generation_context_hash

            if generation_context_hash(context) != stored.revision.generation_context_hash:
                raise ValueError("the revision was not generated against the supplied context")
            ContextBlobStore(self.project_root).put(context)
        self.store.append_option_record(
            notebook_id, stored.revision.option_id, stored.to_dict(), expected=expected
        )

    def _append_lifecycle(self, notebook_id, option_id, *, expected=None, **fields):
        self.store.append_option_record(
            notebook_id, option_id, _lifecycle_record(option_id, **fields), expected=expected)

    def _transition(self, notebook_id, view, *, to_status, actor, reason, trace=None, server_workflow_prepared=False):
        self._commit_lifecycle(notebook_id, view, [(to_status, actor, reason)], trace=trace,
                               workflow=server_workflow_prepared)

    def _begin_execution(self, notebook_id, view, *, trace, workflow=False, receipt=None):
        transitions = []
        if view.lifecycle_status != "selected":
            transitions.append(("selected", "user", "workflow_confirm" if workflow else "confirm"))
        if workflow and view.current_revision.materializable:
            transitions.append(("materialized", "system", "workflow_execution_prepared"))
        transitions.append(("executing", "user", "workflow_confirmed" if workflow else "confirmed"))
        self._commit_lifecycle(notebook_id, view, transitions, trace=trace, workflow=workflow,
                               after=() if receipt is None else (receipt,))

    def _finish_execution(self, notebook_id, view, result, *, reason, retry, trace, workflow=False, dispatch=None):
        transitions = []
        if dispatch and view.lifecycle_status == "materialized":
            transitions.append(("executing", "system", "capability_dispatch_terminal"))
        elif view.lifecycle_status != "executing":
            raise OptionLifecycleTransitionInvalid(
                f"option {view.option_id} must be executing before completion",
                option_id=view.option_id, lifecycle_status=view.lifecycle_status)
        if result["committed"]:
            transitions.append(("executed", "system", reason))
        elif view.current_revision.materializable:
            transitions.extend([("materialized", "system", reason), ("selected", "system", retry)])
        else:
            transitions.append(("selected", "system", reason))
        return self._commit_lifecycle(notebook_id, view, transitions, trace=trace, workflow=workflow,
                                      dispatch=dispatch, after=(result,))

    def _commit_lifecycle(self, notebook_id, view: OptionView, transitions, *, trace: TraceWriter | None,
                          workflow=False, dispatch=None, after=()):
        """Publish every edge and receipt together, conditional on the reviewed journal generation."""
        current = view.lifecycle_status
        revision = view.current_revision
        allowed = _LIFECYCLE_TRANSITIONS if revision.materializable else _LEGACY_LIFECYCLE_TRANSITIONS
        if workflow and view.current_stored_revision.proposal.operation_id != "operation.multi_step":
            raise OptionLifecycleTransitionInvalid(
                "only a server-owned composed workflow may bypass Pipeline Draft materialization",
                option_id=view.option_id, from_status=current, to_status=transitions[0][0])
        records = []
        for target, actor, reason in transitions:
            if (revision.materializable and target == "materialized" and not workflow
                    and self.store.read_materialization(notebook_id, view.option_id, revision.option_revision) is None):
                raise OptionMaterializationRequired(
                    f"option {view.option_id} revision {revision.option_revision} requires a persisted "
                    "OptionMaterialization record before entering materialized",
                    option_id=view.option_id, option_revision=revision.option_revision,
                    contract_version=revision.contract_version)
            if target not in allowed[current]:
                raise OptionLifecycleTransitionInvalid(
                    f"option {view.option_id} cannot move from {current} to {target}",
                    option_id=view.option_id, from_status=current, to_status=target)
            records.append(_lifecycle_record(view.option_id, revision=revision.option_revision,
                                             from_status=current, to_status=target, actor=actor, reason=reason))
            current = target
        if not self.store.append_option_records(notebook_id, view.option_id, (*records, *after),
                                                expected=view, dispatch=dispatch):
            return False
        if trace is not None:
            binding = getattr(revision, "capability_resolution_binding_ref", None)
            for row in records:
                payload = {k: row[k] for k in ("option_id", "option_revision", "from_status", "to_status", "reason")}
                if binding is not None:
                    payload["capability_resolution_binding_ref"] = binding
                trace.emit("option.lifecycle.changed", payload={**payload, "axis": "lifecycle"})
        return current

    def _read_run_artifacts(
        self, run_id: str | None, *, required: bool = False
    ) -> list[dict[str, Any]]:
        try:
            return read_server_owned_run_artifacts(
                self.project_root,
                run_id,
                required=required,
            )
        except ServerOwnedArtifactManifestError as exc:
            raise OptionExecutionReceiptRequired(str(exc), **exc.details) from exc

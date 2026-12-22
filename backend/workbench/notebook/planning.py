"""Prepare each option, then publish one validated cohort or replay its prior revisions."""

from __future__ import annotations

import hashlib
import json
import time
from typing import Sequence
from unicodedata import normalize
from uuid import uuid4

from ..contracts.agent.notebook_option import (
    NotebookOptionRevision, NotebookOptionRevisionV11, NotebookOptionRevisionV12,
    NotebookOptionRevisionV13, NotebookOptionRevisionV14, RecommendationDecision, RecommendationDecisionV11,
)
from ..contracts.common.envelope import TraceSchemaDescriptor
from .context import NotebookPlanningContextV1, freshness_dependency_fingerprint, generation_context_hash
from .trace import ContextBlobStore, TraceWriter, register_trace_catalog
from .errors import OptionBatchInvalid
from .evidence import DataEvidencePackV1
from .lifecycle import FRESH
from .proposal import OptionDraft
from .lifecycle import _execution_modes_for, _now
from .preparation import PreparedOption
from .store import StoredRevision


register_trace_catalog("notebook.planning", {
    "option.replan.skipped_terminal": TraceSchemaDescriptor(
        "option-replan-skipped-terminal/v1", required=("option_id", "option_revision", "lifecycle_status")),
})


def _validate_cohort(drafts, batch_id, decision):
    if decision is None:
        return
    ids = tuple(draft.option_id or "" for draft in drafts)
    if (
        batch_id is not None and batch_id != decision.batch_id
        or not all(ids) or ids != decision.candidate_option_ids
        or any(draft.recommendation_decision_id != decision.recommendation_decision_id
               or draft.recommendation_status != decision.outcome for draft in drafts)
    ):
        raise OptionBatchInvalid(
            "OPTION_BATCH_DECISION_MISMATCH",
            "the recommendation decision must name and classify every option in the same batch",
        )


def _require_bound_decision(prepared, decision):
    for item in prepared:
        if item.binding_ref is None or isinstance(decision, RecommendationDecisionV11):
            continue
        if decision is None:
            raise OptionBatchInvalid(
                "OPTION_CAPABILITY_BINDING_DECISION_REQUIRED",
                "an admitted capability option requires a recommendation decision",
                capability_id=item.draft.capability_id,
            )
        raise OptionBatchInvalid(
            "OPTION_CAPABILITY_BINDING_DECISION_VERSION",
            "an admitted capability option requires the server-owned V1.1 recommendation contract",
            capability_id=item.draft.capability_id,
        )


def _cohort_digest(notebook_id, context_hash, batch, prepared):
    """Bind a retry to every reviewed option, including any still unpublished."""
    options = []
    for item in prepared:
        draft = item.draft
        options.append([
            draft.option_id, draft.rank, draft.capability_id, item.risk_level, item.binding_ref,
            item.proposal.to_dict(), item.contract.to_dict(), draft.rationale, draft.assumptions,
            [ref.to_dict() for ref in draft.evidence_refs], draft.comparative_claims,
            draft.recommendation_decision_id, draft.recommendation_status,
        ])
    request = json.dumps([notebook_id, context_hash, batch, options], sort_keys=True, allow_nan=False)
    return hashlib.sha256(request.encode()).hexdigest()


def _matches(view, item, context_hash, decision):
    current = view.current_revision
    stored = view.current_stored_revision
    draft = item.draft
    return (
        current.generation_context_hash == context_hash
        and (stored.canonical_proposal_hash == item.proposal_hash or stored.proposal.canonical_hash() == item.proposal_hash)
        and stored.proposal.matches_operation(item.proposal)
        and stored.capability_id == draft.capability_id
        and current.rank == draft.rank
        and current.rationale == draft.rationale
        and current.assumptions == tuple(draft.assumptions)
        and current.risk_level == item.risk_level
        and current.artifact_contract == item.contract
        and getattr(current, "evidence_refs", ()) == tuple(draft.evidence_refs)
        and getattr(current, "comparative_claims", ()) == tuple(draft.comparative_claims)
        and getattr(current, "recommendation_status", None) == draft.recommendation_status
        and getattr(current, "recommendation_decision_id", None)
        == getattr(decision, "recommendation_decision_id", None)
        and getattr(current, "capability_resolution_binding_ref", None) == item.binding_ref
        and getattr(current, "memory_default_sources", ()) == item.proposal.memory_default_sources
    )


def generation_fields(notebook, context, batch_id):
    return dict(
        notebook_id=notebook.notebook_id, run_family_id=notebook.run_family_id,
        generation_context_id=context.context_id, generation_context_hash=generation_context_hash(context),
        freshness_dependency_fingerprint=freshness_dependency_fingerprint(context),
        freshness_status=FRESH, validation_status="valid", created_at=_now(), batch_id=batch_id,
    )


def prepared_revision(item: PreparedOption, key, prior, common, *, evidence_backed):
    draft, proposal = item.draft, item.proposal
    previous = prior.current_revision.option_revision if prior else None
    values = dict(
        common,
        option_id=key, option_revision=(previous or 0) + 1, supersedes_option_revision=previous,
        typed_proposal_id=proposal.proposal_id, typed_proposal_revision=proposal.proposal_revision,
        artifact_contract=item.contract, risk_level=item.risk_level,
        lifecycle_status=prior.lifecycle_status if prior else "proposed",
        rationale=draft.rationale, assumptions=tuple(draft.assumptions), rank=draft.rank,
    )
    if not evidence_backed:
        return NotebookOptionRevision(**values)
    values.update(
        evidence_refs=tuple(draft.evidence_refs), comparative_claims=tuple(draft.comparative_claims),
        recommendation_decision_id=draft.recommendation_decision_id, recommendation_status=draft.recommendation_status,
    )
    if item.binding_ref is not None:
        modes = _execution_modes_for(item.risk_level, proposal.operation_id)
        if prior and isinstance(prior.current_revision, NotebookOptionRevisionV12):
            modes = tuple(mode for mode in modes if mode in prior.current_revision.execution_modes)
        return NotebookOptionRevisionV12(
            **values, capability_resolution_binding_ref=item.binding_ref,
            execution_modes=modes)
    sources = proposal.memory_default_sources
    if sources:
        revision_type = (NotebookOptionRevisionV14 if all(source.has_display_metadata for source in sources)
                         else NotebookOptionRevisionV13)
        return revision_type(**values, memory_default_sources=sources)
    return NotebookOptionRevisionV11(**values)


def _plan_transition(key, item, prior, common, decision, replan, implicit_batch):
    if prior is None:
        return "created"
    current = prior.current_revision
    if current.notebook_id != common["notebook_id"] or current.option_id != key:
        raise OptionBatchInvalid("OPTION_ID_REUSE_CONFLICT", "the stored identity differs from the option path")
    if replan and decision is None:
        raise OptionBatchInvalid(
            "OPTION_REVALIDATION_DECISION_REQUIRED", "a planning revalidation must carry a recommendation decision")
    if replan and prior.lifecycle_status not in {"proposed", "deferred", "selected"}:
        return "terminal"
    if current.batch_id == common["batch_id"] or implicit_batch:
        if _matches(prior, item, common["generation_context_hash"], decision):
            return "replay"
    elif replan and all(row.batch_id != common["batch_id"] for row in prior.revisions):
        ref = getattr(current, "capability_resolution_binding_ref", None)
        if ref is not None and item.binding_ref != ref:
            raise OptionBatchInvalid(
                "OPTION_CAPABILITY_BINDING_REVALIDATION_MISMATCH",
                "a bound capability option cannot be revalidated without the same current binding",
                option_id=key, option_revision=current.option_revision)
        return "created"
    raise OptionBatchInvalid(
        "OPTION_ID_REUSE_CONFLICT",
        "an existing option_id is bound to a different revision; revalidate it with a new batch",
        option_id=key)


def trace_revision(trace, revision):
    fields = {name: getattr(revision, name) for name in (
        "option_id", "option_revision", "generation_context_hash", "freshness_dependency_fingerprint",
        "rank", "risk_level", "supersedes_option_revision", "capability_resolution_binding_ref",
    ) if getattr(revision, name, None) is not None}
    trace.emit("option.revision.created", payload=fields)
    trace.emit("proposal.validation.completed", payload={
        "option_id": revision.option_id, "option_revision": revision.option_revision,
        "proposal_id": revision.typed_proposal_id, "validation_status": revision.validation_status,
    })


def _trace_plan(trace, transitions, context, decision, started):
    for state, revision, lifecycle in transitions:
        if state == "terminal":
            trace.emit("option.replan.skipped_terminal", payload={
                "option_id": revision.option_id, "option_revision": revision.option_revision,
                "lifecycle_status": lifecycle,
            })
        elif state == "created":
            trace_revision(trace, revision)
    replayed = all(state != "created" for state, _, _ in transitions)
    payload = {
        "context_id": context.context_id,
        "generated_option_count": len(transitions),
        "duration_ms": int((time.monotonic() - started) * 1000),
        "stop_reason": "idempotent_replay" if replayed else "complete",
    }
    if decision is not None and not replayed:
        payload.update(
            recommendation_decision_id=decision.recommendation_decision_id,
            recommendation_outcome=decision.outcome,
            recommended_option_id=decision.recommended_option_id,
            evidence_pack_hashes=list(decision.evidence_pack_hashes),
            comparison_protocol_refs=list(getattr(decision, "comparison_protocol_refs", ())),
        )
    trace.emit("agent.plan.completed", payload=payload)


class ServicePlanning:
    def submit_planned_options(
        self,
        notebook_id: str,
        *,
        context: NotebookPlanningContextV1,
        drafts: Sequence[OptionDraft],
        batch_id: str,
        evidence_pack: DataEvidencePackV1,
        trace: TraceWriter | None = None,
    ) -> tuple[NotebookOptionRevision, ...]:
        """Derive the server recommendation and persist a provider's draft cohort."""

        notebook, prepared, decision = self._prepare_recommendation(
            notebook_id, context, tuple(drafts), batch_id, evidence_pack)
        return self._publish_plan(notebook, context, prepared, decision.batch_id, decision, True, trace)

    def propose_batch(
        self,
        notebook_id: str,
        *,
        context: NotebookPlanningContextV1,
        drafts: Sequence[OptionDraft],
        trace: TraceWriter | None = None,
        batch_id: str | None = None,
        recommendation_decision: RecommendationDecision | RecommendationDecisionV11 | None = None,
        revalidate_existing: bool = False,
    ) -> tuple[NotebookOptionRevision, ...]:
        """Validate a whole batch, then write it. Never the other way round.

        Everything is checked before the first `append`, so a batch that breaks
        §6 or §7 leaves no partial trace of itself in the option log — a half
        written batch would show the user options that were never approved.
        """

        notebook = self.get_notebook(notebook_id)
        drafts = tuple(drafts)
        self._assert_batch_shape(drafts)
        prepared = self._prepare_options(notebook, context, drafts)
        return self._publish_plan(notebook, context, prepared, batch_id, recommendation_decision,
                                  revalidate_existing, trace)

    def _publish_plan(self, notebook, context, prepared, batch_id, recommendation_decision, revalidate_existing, trace):
        notebook_id = notebook.notebook_id
        started = time.monotonic()
        drafts = tuple(item.draft for item in prepared)
        if trace is not None:
            trace.emit("agent.plan.requested", payload={
                "context_id": context.context_id, "requested_option_count": len(drafts),
            })
        _require_bound_decision(prepared, recommendation_decision)
        _validate_cohort(drafts, batch_id, recommendation_decision)
        implicit_batch = batch_id is None and recommendation_decision is None
        batch = batch_id or (recommendation_decision.batch_id if recommendation_decision else None)
        common = generation_fields(notebook, context, batch)
        ids = [item.draft.option_id for item in prepared]
        key = None
        if len(prepared) > 1:
            key = _cohort_digest(notebook_id, common["generation_context_hash"], batch, prepared)
            ids = [option_id or f"opt_{key:.30}{index:02x}" for index, option_id in enumerate(ids)]
            common["batch_id"] = batch or f"batch_{key:.32}"
        else:
            ids = [ids[0] or f"opt_{uuid4().hex}"]
            common["batch_id"] = batch or f"batch_{uuid4().hex}"
        if len({normalize("NFD", key.casefold()) for key in ids}) != len(ids):
            raise OptionBatchInvalid("OPTION_SERVER_OPTION_ID_DUPLICATE", "option ids must map to distinct paths")
        transitions, changes = [], []
        with self.store.planning_batch(notebook, ids, common["batch_id"], key, recommendation_decision, prepared) as (views, commit):
            for key, item in zip(ids, prepared, strict=True):
                prior = views[key]
                state = _plan_transition(
                    key, item, prior, common, recommendation_decision, revalidate_existing, implicit_batch)
                if state == "created":
                    revision = prepared_revision(item, key, prior, common,
                                                 evidence_backed=recommendation_decision is not None)
                    changes.append(StoredRevision(revision, item.proposal, item.proposal_hash,
                                                  capability_id=item.draft.capability_id))
                else:
                    revision = prior.current_revision
                transitions.append((state, revision, prior.lifecycle_status if prior else revision.lifecycle_status))
            if changes:
                ref = ContextBlobStore(self.project_root).put(context)
                if ref != "blob:" + common["generation_context_hash"]:
                    raise ValueError("the revision was not generated against the supplied context")
            commit(changes)

        if trace is not None:
            _trace_plan(trace, transitions, context, recommendation_decision, started)
        return tuple(revision for _, revision, _ in transitions)

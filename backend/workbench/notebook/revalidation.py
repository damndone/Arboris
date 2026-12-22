"""service revalidation: methods over the existing shared state."""
from __future__ import annotations
from dataclasses import replace
from ..contracts.agent.notebook_option import NotebookOptionRevision, NotebookOptionRevisionV11
from .context import NotebookPlanningContextV1, changed_freshness_dependencies
from .trace import ContextBlobStore, TraceWriter
from .errors import OptionLegacyUnverified, OptionNotRevalidatable, OptionRevisionStale, OptionValidationFailed
from .lifecycle import FRESH, REVALIDATING, evaluate_option_freshness, freshness_details
from .proposal import OptionDraft
from .planning import generation_fields, prepared_revision, trace_revision
from .store import OptionView, StoredRevision

_CLOSED_LIFECYCLE_STATUSES = frozenset({"executing", "executed", "rejected", "archived"})


def _require_open(view):
    if view.lifecycle_status in _CLOSED_LIFECYCLE_STATUSES:
        raise OptionNotRevalidatable(
            f"a {view.lifecycle_status} option cannot be revalidated",
            option_id=view.option_id, lifecycle_status=view.lifecycle_status)


class ServiceRevalidation:
    def revalidate_option(
        self,
        notebook_id: str,
        option_id: str,
        *,
        context: NotebookPlanningContextV1,
        draft: OptionDraft,
        trace: TraceWriter | None = None,
    ) -> NotebookOptionRevision:
        """Produce a new revision against the current context (spec §4.3).

        Never an in-place refresh: the upstream changed, so the *reasoning* may
        no longer hold. The Agent or the person decides it still does, and the
        decision becomes a new immutable snapshot that supersedes the old one.
        """

        view = self.store.read_option(notebook_id, option_id)
        return self._revalidate(view, context, draft, trace)

    def _revalidate(self, view, context, draft, trace, *, stored=None):
        _require_open(view)
        notebook_id, option_id = view.notebook_id, view.option_id
        notebook = self.get_notebook(notebook_id)
        current = view.current_revision
        if draft.option_id not in (None, option_id) or current.run_family_id != notebook.run_family_id:
            raise OptionRevisionStale("the draft belongs to another option or run family", option_id=option_id)
        backed = isinstance(current, NotebookOptionRevisionV11)
        if backed:
            draft = replace(draft, evidence_refs=current.evidence_refs, comparative_claims=current.comparative_claims,
                            recommendation_decision_id=current.recommendation_decision_id,
                            recommendation_status=current.recommendation_status)
        prepared = self._prepare(notebook, context, draft, current=current, stored=stored)
        if not backed and prepared.proposal.memory_default_sources:
            raise OptionValidationFailed(
                "a legacy option cannot adopt a memory-derived default through revalidation",
                option_id=option_id, operation_id=prepared.proposal.operation_id,
                validation_issues=[{"code": "MEMORY_DEFAULT_LEGACY_REVISION_UNSUPPORTED",
                                    "detail": "generate a new evidence-backed option instead"}])
        revision = prepared_revision(prepared, option_id, view, generation_fields(notebook, context, current.batch_id),
                                     evidence_backed=backed)
        next_revision = StoredRevision(revision, prepared.proposal, prepared.proposal_hash,
                                       capability_id=prepared.draft.capability_id)
        if backed:
            self._verify_option_sources(notebook_id, next_revision)

        if trace is not None:
            trace.emit(
                "option.lifecycle.changed",
                payload={
                    "option_id": option_id,
                    "option_revision": current.option_revision,
                    "from_status": current.freshness_status,
                    "to_status": REVALIDATING,
                    "axis": "freshness",
                },
            )

        self._append_revision(notebook_id, next_revision, context=context, expected=view)
        if trace is not None:
            trace_revision(trace, revision)
        return revision


    def stale_dependencies(
        self, notebook_id: str, option_id: str, *, context: NotebookPlanningContextV1
    ) -> tuple[str, ...] | None:
        """The freshness dependencies that changed since the current revision was generated.

        Empty for a fresh option. None when the generating context was not recorded or no
        single field accounts for the change, so a caller never reports "nothing changed"
        for a stale option.
        """

        current = self.store.read_option(notebook_id, option_id).current_revision
        if evaluate_option_freshness(current, context) == FRESH:
            return ()
        return self._changed_dependencies(current, context)

    def _changed_dependencies(self, current, context):
        try:
            pinned = ContextBlobStore(self.project_root).get(f"blob:{current.generation_context_hash}")
        except (OSError, ValueError):
            return None
        content = pinned.get("content")
        if not isinstance(content, dict):
            return None
        return changed_freshness_dependencies(content, context) or None


    def revalidate_stored_option(
        self,
        notebook_id: str,
        option_id: str,
        *,
        context: NotebookPlanningContextV1,
        option_revision: int,
        actor: str,
        trace: TraceWriter | None = None,
    ) -> NotebookOptionRevision:
        """Revalidate the current revision exactly as stored, on a person's or the Agent's word.

        The caller states that the option's reasoning still holds after its premises changed;
        the proposal, rationale, assumptions, rank and artifact contract are the server's own
        copy, and every check of `revalidate_option` runs against the current context.
        """

        view = self.store.read_option(notebook_id, option_id)
        stored = view.current_stored_revision
        current = stored.revision
        if current.option_revision != option_revision:
            raise OptionRevisionStale(
                "the option changed since it was shown; reload it before revalidating",
                option_id=option_id,
                option_revision=current.option_revision,
            )
        _require_open(view)
        if evaluate_option_freshness(current, context) == FRESH:
            raise OptionNotRevalidatable(
                "the option's premises have not changed, so there is nothing to revalidate",
                option_id=option_id,
            )
        if trace is not None:
            changed = self._changed_dependencies(current, context)
            payload = {
                "option_id": option_id,
                "option_revision": current.option_revision,
                "actor": actor,
                "source": "stored_revision",
            }
            if changed is not None:
                payload["changed_dependencies"] = list(changed)
            trace.emit("option.revalidation.requested", payload=payload)
        draft = OptionDraft(
            rank=current.rank,
            rationale=current.rationale,
            assumptions=tuple(current.assumptions),
            proposal=stored.proposal,
            expected_artifacts=tuple(current.artifact_contract.expected),
            option_id=option_id,
            capability_id=stored.capability_id,
        )
        return self._revalidate(view, context, draft, trace, stored=stored)


    def list_options(
        self, notebook_id: str, *, context: NotebookPlanningContextV1 | None = None
    ) -> list[OptionView]:
        return [
            self.option_view(notebook_id, option_id, context=context)
            for option_id in self.store.option_ids(notebook_id)
        ]


    def option_view(
        self,
        notebook_id: str,
        option_id: str,
        *,
        context: NotebookPlanningContextV1 | None = None,
    ) -> OptionView:
        """Read one option. With a context, also evaluate freshness — read-only.

        Evaluating does not write, does not bump the revision and does not grant
        permission to execute (spec §4.2). Repeated reads of an unchanged context
        are therefore free and leave the log untouched.
        """

        view = self.store.read_option(notebook_id, option_id)
        if context is None:
            return view
        details = freshness_details(view.current_revision, context)
        return replace(
            view,
            freshness_status=details["freshness_status"],
            freshness=details,
        )


    def assert_materializable(self, notebook_id: str, option_id: str) -> None:
        """Refuse legacy option revisions before any Draft or record is created."""

        current = self.store.read_option(notebook_id, option_id).current_revision
        if not current.materializable:
            raise OptionLegacyUnverified(
                f"option {option_id} revision {current.option_revision} is legacy and "
                "cannot be materialized without verified evidence",
                option_id=option_id,
                option_revision=current.option_revision,
                contract_version=current.contract_version,
            )

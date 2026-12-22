"""Notebook option revisions, lifecycle and trace bindings on the shared notebook repository."""

from __future__ import annotations

import json
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field as record_field
from pathlib import Path
from typing import Any, Iterable, Mapping
from uuid import uuid4

from ..canonical import sha256_canonical
from ..lineage.workflow_source import (
    WorkflowSource, ProjectionSource, dataset_workflow_source_pin, reserve_dataset_upload_workflow_source,
)
from ..contracts.agent.notebook_option import (
    FeasibilityDecision,
    NotebookOptionRevision,
    OptionMaterialization,
    RecommendationDecision,
    RecommendationDecisionV11,
    RECOMMENDATION_DECISION_V11_CONTRACT_VERSION,
)
from ..repository.session_events import AgentEventStream
from ..jsonl_store import append_jsonl_atomic, exclusive_jsonl_lock, iter_jsonl, jsonl_writer
from .errors import NotebookNotFound, OptionBatchInvalid, OptionLegacyUnverified, OptionNotFound, OptionRevisionStale
from .proposal import TypedProposal
from .recommendation import ComparisonDecisionRecord, ServerDecisionRegistry

from ..repository.notebooks import (
    Notebook, NotebookRepository, NOTEBOOK_SCHEMA_VERSION, NOTEBOOK_DIRNAME, NOTEBOOK_FILENAME,
    OPTIONS_DIRNAME, RECORD_NOTEBOOK, RECORD_NOTEBOOK_STATE, notebook_component, notebook_timestamp,
)


RECORD_OPTION = "option"
RECORD_REVISION = "revision"
RECORD_LIFECYCLE = "lifecycle"
RECORD_EXECUTION = "execution"
RECORD_EXECUTION_RESULT = "execution_result"
RECORD_EVIDENCE_PACK = "evidence_pack"
RECORD_RECOMMENDATION_DECISION = "recommendation_decision"
RECORD_FEASIBILITY_DECISION = "feasibility_decision"
RECORD_COMPARISON_DECISION = "comparison_decision"
RECORD_OPTION_MATERIALIZATION = "option_materialization"


def preflight_ref(option_id, proposal_hash):
    digest = sha256_canonical({"option_id": option_id, "proposal_hash": proposal_hash})
    return f"server_validation:{digest:.24}"


def _validate_evidence_pack(value: Mapping[str, Any]) -> dict[str, Any]:
    """Accept serializable evidence references, never an arbitrary file payload."""

    if not isinstance(value, Mapping):
        raise ValueError("evidence pack must be a mapping")
    pack = dict(value)
    evidence_pack_hash = pack.get("evidence_pack_hash")
    if not isinstance(evidence_pack_hash, str) or not evidence_pack_hash:
        raise ValueError("evidence_pack_hash must be a nonempty string")
    _reject_raw_evidence_values(pack)
    try:
        canonical = json.loads(json.dumps(pack, ensure_ascii=False, sort_keys=True))
    except (TypeError, ValueError) as exc:
        raise ValueError("evidence pack must be JSON serializable") from exc
    if not isinstance(canonical, dict):
        raise ValueError("evidence pack must be a mapping")
    return canonical


def _reject_raw_evidence_values(value: object) -> None:
    if isinstance(value, (bytes, bytearray, memoryview)):
        raise ValueError("evidence pack cannot contain raw bytes")
    if isinstance(value, Mapping):
        if "raw_path" in value:
            raise ValueError("evidence pack cannot contain a raw path")
        for item in value.values():
            _reject_raw_evidence_values(item)
        return
    if isinstance(value, (list, tuple)):
        for item in value:
            _reject_raw_evidence_values(item)


@dataclass(frozen=True)
class StoredRevision:
    """A contract revision plus the proposal body it refers to.

    The locked contract stores only `typed_proposal_id` / `typed_proposal_revision`.
    The body has to be kept alongside it, per revision, or §3.8's anti-pattern
    returns by the back door: revision numbers that increment while the content
    they describe has already been overwritten.
    """

    revision: NotebookOptionRevision
    proposal: TypedProposal
    canonical_proposal_hash: str
    validation_issues: tuple[dict[str, Any], ...] = ()
    capability_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        record = {
            "record_type": RECORD_REVISION,
            "option_id": self.revision.option_id,
            "option_revision": self.revision.option_revision,
            "revision": self.revision.to_dict(),
            "typed_proposal": self.proposal.to_dict(),
            "canonical_proposal_hash": self.canonical_proposal_hash,
            "validation_issues": [dict(issue) for issue in self.validation_issues],
        }
        if self.capability_id is not None:
            record["capability_id"] = self.capability_id
        return record

    @classmethod
    def from_dict(cls, value: Mapping[str, Any]) -> "StoredRevision":
        revision = NotebookOptionRevision.from_dict(value["revision"])
        proposal = TypedProposal.from_dict(value["typed_proposal"])
        proposal.verify_hash(value["canonical_proposal_hash"])
        if (revision.option_id != value["option_id"] or revision.option_revision != value["option_revision"]
                or revision.typed_proposal_id != proposal.proposal_id
                or revision.typed_proposal_revision != proposal.proposal_revision):
            raise ValueError("The stored proposal must match the revision and option pins")
        return cls(
            revision=revision,
            proposal=proposal,
            canonical_proposal_hash=str(value["canonical_proposal_hash"]),
            validation_issues=tuple(dict(i) for i in value.get("validation_issues", ())),
            capability_id=value.get("capability_id"),
        )


@dataclass(frozen=True)
class OptionView:
    """The fold over one option's record log."""

    option_id: str
    notebook_id: str
    batch_id: str
    rank: int
    created_at: str
    stored_revisions: tuple[StoredRevision, ...]
    lifecycle_history: tuple[dict[str, Any], ...]
    executions: tuple[dict[str, Any], ...]
    execution_results: tuple[dict[str, Any], ...]
    freshness_status: str | None = None
    freshness: dict[str, Any] | None = None
    journal_version: tuple[int, ...] | None = record_field(default=None, repr=False, compare=False)

    @property
    def revisions(self) -> tuple[NotebookOptionRevision, ...]:
        return tuple(stored.revision for stored in self.stored_revisions)

    @property
    def current_stored_revision(self) -> StoredRevision:
        return self.stored_revisions[-1]

    @property
    def current_revision(self) -> NotebookOptionRevision:
        return self.stored_revisions[-1].revision

    @property
    def lifecycle_status(self) -> str:
        return str(self.lifecycle_history[-1]["to_status"])

    @property
    def last_execution(self) -> dict[str, Any] | None:
        return dict(self.executions[-1]) if self.executions else None

    def to_dict(self) -> dict[str, Any]:
        return {
            "option_id": self.option_id,
            "notebook_id": self.notebook_id,
            "batch_id": self.batch_id,
            "rank": self.rank,
            "created_at": self.created_at,
            "lifecycle_status": self.lifecycle_status,
            "current_option_revision": self.current_revision.option_revision,
            "current_revision": self.current_revision.to_dict(),
            "typed_proposal": self.current_stored_revision.proposal.to_dict(),
            "revisions": [stored.to_dict() for stored in self.stored_revisions],
            "lifecycle_history": [dict(entry) for entry in self.lifecycle_history],
            "executions": [dict(entry) for entry in self.executions],
            "execution_results": [dict(entry) for entry in self.execution_results],
            "freshness": dict(self.freshness) if self.freshness else None,
        }


def current_batch_id(revisions: Iterable[Any]) -> str | None:
    """The batch holding the most recently created option revision: the one the Notebook shows as current."""
    newest = max(revisions, key=lambda revision: revision.created_at, default=None)
    return newest.batch_id if newest is not None else None


def _file_version(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    return info.st_dev, info.st_ino, info.st_ctime_ns, info.st_mtime_ns, info.st_size


def _initial_records(stored):
    revision = stored.revision
    base = {"option_id": revision.option_id, "recorded_at": notebook_timestamp()}
    return [
        dict(base, record_type=RECORD_OPTION, notebook_id=revision.notebook_id,
             batch_id=revision.batch_id, rank=revision.rank, created_at=revision.created_at),
        {**base, **stored.to_dict()},
        dict(base, record_type=RECORD_LIFECYCLE, option_revision=1, from_status=None,
             to_status="proposed", actor="agent", reason="generated"),
    ]


class NotebookStore(NotebookRepository):
    def _option_path(self, notebook_id: str, option_id: str) -> Path:
        return (
            self.notebook_dir(notebook_id)
            / OPTIONS_DIRNAME
            / f"{notebook_component(option_id, label='option_id')}.jsonl"
        )


    def ensure_trace_id(self, notebook_id: str) -> str:
        """Return one append-only trace identity for the Notebook.

        The check and state append share the project lock, so concurrent route
        calls cannot fork a Notebook into multiple planning traces.
        """

        with self._lock:
            notebook = self.get_notebook(notebook_id)
            if notebook.trace_id:
                return notebook.trace_id
            trace_id = self._legacy_trace_id(notebook)
            if trace_id is None:
                trace_id = f"trace_{uuid4().hex}"
            self.append_notebook_state(notebook_id, {"trace_id": trace_id, "reason": "trace_started"})
            return trace_id

    def _legacy_trace_id(self, notebook: Notebook) -> str | None:
        """Find the richest pre-persistence trace for one Notebook.

        v1.8.1 initially created a new trace per HTTP request. On first read
        after this repair, adopt the existing trace with the most matching
        events so a user's prior planning evidence is not discarded. Future
        requests use the persisted state above and never rescan this directory.
        """

        events = AgentEventStream(self.project_root, create=False)
        candidates: list[tuple[int, int, str]] = []
        if not events.events_dir.is_dir():
            return None
        for path in events.events_dir.glob("trace_*.jsonl"):
            trace_id = path.stem
            matching = [
                event
                for event in events.replay(trace_id)
                if event.payload.get("scope", {}).get("notebook_id") == notebook.notebook_id
                and event.payload.get("scope", {}).get("run_family_id")
                == notebook.run_family_id
            ]
            if matching:
                candidates.append((len(matching), matching[-1].seq, trace_id))
        if not candidates:
            return None
        return max(candidates)[2]

    @staticmethod
    def _evidence_packs(records, additions=(), *, keys=None):
        packs, rows = {}, []
        for record in records:
            if record.get("record_type") == RECORD_EVIDENCE_PACK:
                value = record.get("evidence_pack")
                if not isinstance(value, Mapping):
                    raise ValueError("evidence pack record is malformed")
                if keys is not None and value.get("evidence_pack_hash") not in keys:
                    continue
                pack = _validate_evidence_pack(value)
                key = pack["evidence_pack_hash"]
                if packs.setdefault(key, pack) != pack:
                    raise ValueError(f"conflicting evidence pack for hash {key}")
        for value in additions:
            pack = _validate_evidence_pack(value)
            key = pack["evidence_pack_hash"]
            if key not in packs:
                rows.append({"record_type": RECORD_EVIDENCE_PACK, "recorded_at": notebook_timestamp(),
                             "evidence_pack": pack})
            if packs.setdefault(key, pack) != pack:
                raise ValueError(f"conflicting evidence pack for hash {key}")
        return packs, rows

    def append_evidence_pack(self, notebook_id: str, pack: Mapping[str, Any]) -> None:
        with self._lock, jsonl_writer(self._notebook_path(notebook_id), batch=True) as publish:
            _, rows = self._evidence_packs(self._notebook_records(notebook_id), (pack,))
            if rows:
                publish(rows)

    def read_evidence_pack(
        self, notebook_id: str, evidence_pack_hash: str
    ) -> dict[str, Any] | None:
        with self._lock:
            pack = self._evidence_packs(self._notebook_records(notebook_id))[0].get(evidence_pack_hash)
            return dict(pack) if pack is not None else None

    def list_evidence_pack_hashes(self, notebook_id: str) -> list[str]:
        """Return persisted pack identities in deterministic order."""

        with self._lock:
            return sorted(self._evidence_packs(self._notebook_records(notebook_id))[0])

    @staticmethod
    def _decisions(records) -> dict[str, RecommendationDecision | RecommendationDecisionV11]:
        decisions: dict[str, RecommendationDecision | RecommendationDecisionV11] = {}
        for record in records:
            if record.get("record_type") != RECORD_RECOMMENDATION_DECISION:
                continue
            value = record.get("decision")
            if not isinstance(value, Mapping):
                raise ValueError("recommendation decision record is malformed")
            decision = (
                RecommendationDecisionV11.from_dict(value)
                if value.get("contract_version")
                == RECOMMENDATION_DECISION_V11_CONTRACT_VERSION
                else RecommendationDecision.from_dict(value)
            )
            existing = decisions.get(decision.batch_id)
            if existing is not None and existing != decision:
                raise ValueError(
                    f"conflicting recommendation decision for batch {decision.batch_id}"
                )
            decisions[decision.batch_id] = decision
        return decisions

    def append_decision(
        self,
        notebook_id: str,
        decision: RecommendationDecision | RecommendationDecisionV11,
    ) -> None:
        with self._lock, jsonl_writer(self._notebook_path(notebook_id)) as write:
            records = self._notebook_records(notebook_id)
            try:
                self._check_recommendation(records, decision, ())
            except OptionBatchInvalid as error:
                raise ValueError("recommendation decision is not backed by a persisted server decision") from error
            self._store_decision(records, decision, write)

    def _check_recommendation(self, records, decision, options):
        if not isinstance(decision, RecommendationDecisionV11):
            return
        try:
            registry = self._server_decision_registry(records)
            registry.validate_recommendation(decision)
            if not decision.feasibility_decision_ref:
                return
            source = registry.feasibility(decision.feasibility_decision_ref)
            if source.validator_revision != "notebook.server.preflight/v1":
                return
            packs, _ = self._evidence_packs(records, keys=source.evidence_pack_hashes)
            evidence = {}
            for key in source.evidence_pack_hashes:
                pack = packs[key]
                content = {k: v for k, v in pack.items() if k not in {"content_hash", "evidence_pack_hash"}}
                if key != pack["content_hash"] or key != "sha256:" + sha256_canonical(content):
                    raise ValueError("the source evidence pack changed")
                for item in pack["records"]:
                    if item["status"] == "completed":
                        ref = item["result_hash"], tuple(item["source_refs"])
                        if evidence.setdefault(item["evidence_id"], ref) != ref:
                            raise ValueError("conflicting evidence references")
            inspected = {row.option_id: row.inspection_refs for row in source.candidates}
            for option_id, proposal_hash, refs in options:
                if (inspected[option_id] != (preflight_ref(option_id, proposal_hash),)
                        or any(evidence.get(ref.evidence_id) != (ref.result_hash, ref.source_refs) for ref in refs)):
                    raise ValueError("the prepared option or its evidence changed")
        except (ValueError, KeyError, TypeError) as error:
            raise OptionBatchInvalid(
                "OPTION_RECOMMENDATION_DECISION_UNAVAILABLE",
                "the V1.1 recommendation is not backed by a current persisted server decision",
                recommendation_decision_id=decision.recommendation_decision_id, batch_id=decision.batch_id,
            ) from error

    def _store_decision(self, records, decision, write):
        if not isinstance(decision, (RecommendationDecision, RecommendationDecisionV11)):
            raise ValueError("decision must be a RecommendationDecision")
        existing = self._decisions(records).get(decision.batch_id)
        if existing is not None:
            if existing != decision:
                raise ValueError(
                    f"conflicting recommendation decision for batch {decision.batch_id}"
                )
            return
        write({"record_type": RECORD_RECOMMENDATION_DECISION,
               "recorded_at": notebook_timestamp(), "decision": decision.to_dict()})

    def read_decision(
        self, notebook_id: str, batch_id: str
    ) -> RecommendationDecision | RecommendationDecisionV11 | None:
        with self._lock:
            return self._decisions(self._notebook_records(notebook_id)).get(batch_id)

    def notebook_version(self, notebook_id):
        return _file_version(self._notebook_path(notebook_id))

    @contextmanager
    def workflow_permit(self, view, notebook, version, *, reserve):
        """Keep the reviewed notebook current through reservation or the option journal commit."""
        notebook_id = notebook.notebook_id
        option_path = self._option_path(notebook_id, view.option_id)
        with self._lock, exclusive_jsonl_lock(self._notebook_path(notebook_id)):
            if not version or version != self.notebook_version(notebook_id):
                if not version or self.get_notebook(notebook_id) != notebook:
                    raise OptionRevisionStale.for_revision(view.current_revision,
                        "Review the changed notebook before execution.", reason="notebook_scope_changed")
            with exclusive_jsonl_lock(option_path) if reserve else nullcontext():
                if reserve and (view.journal_version != _file_version(option_path)
                                or self._publishing(notebook_id, view.option_id)):
                    raise OptionRevisionStale("Review the changed option before reserving a source.")
                yield

    def option_authority(self, notebook_id, batch_id, stored):
        """Fold scope, recommendation and supporting decisions from the same journal generation."""
        with self._lock:
            records = self._notebook_records(notebook_id)
        decision = self._decisions(records).get(batch_id) if batch_id else None
        self._check_recommendation(records, decision, ((
            stored.revision.option_id, stored.canonical_proposal_hash, getattr(stored.revision, "evidence_refs", ()),
        ),))
        return self._fold_notebook(records), decision

    @staticmethod
    def _server_decision_registry(records) -> ServerDecisionRegistry:
        registry = ServerDecisionRegistry()
        for record in records:
            record_type = record.get("record_type")
            if record_type not in {
                RECORD_FEASIBILITY_DECISION,
                RECORD_COMPARISON_DECISION,
            }:
                continue
            value = record.get("decision")
            if not isinstance(value, Mapping):
                raise ValueError("server decision record is malformed")
            if record_type == RECORD_FEASIBILITY_DECISION:
                registry.register_feasibility(FeasibilityDecision.from_dict(value))
            else:
                registry.register_comparison(ComparisonDecisionRecord.from_dict(value))
        return registry

    def append_server_decision(
        self,
        notebook_id: str,
        decision: FeasibilityDecision | ComparisonDecisionRecord, *, packs=(),
    ) -> ServerDecisionRegistry:
        """Persist one server-owned source decision exactly once.

        This method never accepts an Agent recommendation or a free-form
        payload. The decision contract is parsed again when the registry is
        reconstructed after a process restart.
        """

        if isinstance(decision, FeasibilityDecision):
            kind, key = RECORD_FEASIBILITY_DECISION, decision.feasibility_decision_id
        elif isinstance(decision, ComparisonDecisionRecord):
            kind, key = RECORD_COMPARISON_DECISION, decision.comparison_decision_id
        else:
            raise ValueError("server decision must be a supported contract")
        with self._lock, jsonl_writer(self._notebook_path(notebook_id), batch=True) as publish:
            records = self._notebook_records(notebook_id)
            registry = self._server_decision_registry(records)
            rows = self._evidence_packs(records, packs)[1] if packs else []
            existing = registry.get(key)
            if existing is None:
                if kind == RECORD_FEASIBILITY_DECISION:
                    registry.register_feasibility(decision)
                else:
                    registry.register_comparison(decision)
                rows.append({"record_type": kind, "recorded_at": notebook_timestamp(), "decision": decision.to_dict()})
            elif existing != decision:
                raise ValueError(f"conflicting server decision for reference {key}")
            if rows:
                publish(rows)
            return registry

    def read_server_decision_registry(self, notebook_id: str) -> ServerDecisionRegistry:
        """Rebuild the trusted source registry from append-only Notebook records."""

        with self._lock:
            return self._server_decision_registry(self._notebook_records(notebook_id))

    def _materializations(
        self, notebook_id: str
    ) -> dict[tuple[str, int], OptionMaterialization]:
        materializations: dict[tuple[str, int], OptionMaterialization] = {}
        for record in self._notebook_records(notebook_id):
            if record.get("record_type") != RECORD_OPTION_MATERIALIZATION:
                continue
            value = record.get("materialization")
            if not isinstance(value, Mapping):
                raise ValueError("option materialization record is malformed")
            materialization = OptionMaterialization.from_dict(value)
            self._validate_persisted_materialization(notebook_id, materialization)
            key = (materialization.option_id, materialization.option_revision)
            existing = materializations.get(key)
            if existing is not None and existing != materialization:
                raise ValueError(
                    "conflicting option materialization for "
                    f"{materialization.option_id}@{materialization.option_revision}"
                )
            materializations[key] = materialization
        return materializations

    def _materialization_revision(
        self, notebook_id: str, materialization: OptionMaterialization
    ) -> tuple[Notebook, OptionView, NotebookOptionRevision]:
        """Resolve immutable materialization pins against persisted Notebook state."""

        notebook = self.get_notebook(notebook_id)
        if materialization.run_family_id != notebook.run_family_id:
            raise ValueError("materialization run_family_id does not match Notebook")

        view = self.read_option(notebook_id, materialization.option_id)
        revision = next(
            (
                candidate
                for candidate in view.revisions
                if candidate.option_revision == materialization.option_revision
            ),
            None,
        )
        if revision is None:
            raise ValueError("materialization option_revision does not exist")
        if not revision.materializable:
            raise OptionLegacyUnverified(
                f"option {materialization.option_id} revision "
                f"{materialization.option_revision} is legacy and cannot be materialized",
                option_id=materialization.option_id,
                option_revision=materialization.option_revision,
                contract_version=revision.contract_version,
            )

        pins = {
            "proposal_id": revision.typed_proposal_id,
            "proposal_revision": revision.typed_proposal_revision,
            "freshness_dependency_fingerprint": revision.freshness_dependency_fingerprint,
            "generation_context_id": revision.generation_context_id,
        }
        for field, expected in pins.items():
            if getattr(materialization, field) != expected:
                raise ValueError(f"materialization {field} does not match option revision")
        return notebook, view, revision

    def _validate_persisted_materialization(
        self, notebook_id: str, materialization: OptionMaterialization
    ) -> None:
        """Fail closed on malformed, conflicting, or foreign persisted records."""

        self._materialization_revision(notebook_id, materialization)

    def _validate_new_materialization(
        self, notebook_id: str, materialization: OptionMaterialization
    ) -> None:
        _, view, revision = self._materialization_revision(notebook_id, materialization)
        if view.current_revision.option_revision != revision.option_revision:
            raise ValueError("materialization option_revision is not current")
        if view.lifecycle_status != "selected":
            raise ValueError("materialization requires a selected option")

    def append_materialization(
        self, notebook_id: str, materialization: OptionMaterialization
    ) -> None:
        if not isinstance(materialization, OptionMaterialization):
            raise ValueError("materialization must be an OptionMaterialization")
        key = (materialization.option_id, materialization.option_revision)
        with self._lock:
            existing = self._materializations(notebook_id).get(key)
            if existing is not None:
                if existing != materialization:
                    raise ValueError(
                        "conflicting option materialization for "
                        f"{materialization.option_id}@{materialization.option_revision}"
                    )
                return
            self._validate_new_materialization(notebook_id, materialization)
            append_jsonl_atomic(
                self._notebook_path(notebook_id),
                {
                    "record_type": RECORD_OPTION_MATERIALIZATION,
                    "recorded_at": notebook_timestamp(),
                    "materialization": materialization.to_dict(),
                },
            )

    def read_materialization(
        self, notebook_id: str, option_id: str, option_revision: int
    ) -> OptionMaterialization | None:
        with self._lock:
            return self._materializations(notebook_id).get((option_id, option_revision))


    def _pending_batches(self, notebook_id, records=None):
        path = self._notebook_path(notebook_id)
        version = _file_version(path)
        cached = getattr(self, "_publication", None)
        if cached and cached[0] == path and cached[1] == version:
            return cached[2]
        pending = {}
        for row in self._notebook_records(notebook_id) if records is None else records:
            if row["record_type"] == "option_batch_started":
                pending[row["batch_id"]] = row
            elif row["record_type"] == "option_batch_published":
                pending.pop(row["batch_id"], None)
        if version != _file_version(path):
            raise OptionRevisionStale("The notebook changed during publication. Reload the options.")
        self._publication = path, version, pending
        return pending

    def _publishing(self, notebook_id, option_id):
        return any(option_id in row["option_ids"] for row in self._pending_batches(notebook_id).values())

    @contextmanager
    def planning_batch(self, notebook, option_ids, batch_id, digest, decision, prepared):
        """Serialize cohort retries across processes and publish each option as a unit."""
        notebook_id = notebook.notebook_id
        paths = {key: self._option_path(notebook_id, key) for key in option_ids}
        with self._lock, jsonl_writer(self._notebook_path(notebook_id)) as write:
            records = self._notebook_records(notebook_id)
            if notebook != self._fold_notebook(records):
                raise OptionRevisionStale("The notebook changed during planning. Refresh its context.")
            self._check_recommendation(records, decision, (
                (item.draft.option_id, item.proposal_hash, item.draft.evidence_refs) for item in prepared))
            pending = self._pending_batches(notebook_id, records)
            for batch, row in pending.items():
                if (batch == batch_id and (digest is None or row["cohort_sha256"] != digest)
                        or batch != batch_id and not paths.keys().isdisjoint(row["option_ids"])):
                    raise OptionRevisionStale("Resume the interrupted option batch before replanning these options.")
            views = {key: self._read_option(notebook_id, key) if path.exists() else None
                     for key, path in paths.items()}

            def commit(revisions):
                if decision is not None:
                    self._store_decision(records, decision, write)
                if len(revisions) > 1 and batch_id not in pending:
                    write({"record_type": "option_batch_started", "recorded_at": notebook_timestamp(),
                           "batch_id": batch_id, "cohort_sha256": digest,
                           "option_ids": [item.revision.option_id for item in revisions]})
                for stored in revisions:
                    key = stored.revision.option_id
                    with jsonl_writer(paths[key], batch=True) as publish:
                        if _file_version(paths[key]) != getattr(views[key], "journal_version", None):
                            raise OptionRevisionStale("the option changed during planning", option_id=key)
                        publish(_initial_records(stored) if views[key] is None else [
                            {"recorded_at": notebook_timestamp(), **stored.to_dict()}])

                if len(revisions) > 1 or batch_id in pending:
                    write({"record_type": "option_batch_published", "recorded_at": notebook_timestamp(),
                           "batch_id": batch_id})

            yield views, commit

    def append_option_record(
        self, notebook_id: str, option_id: str, record: Mapping[str, Any], *, expected: OptionView | None = None
    ) -> None:
        self.append_option_records(notebook_id, option_id, (record,), expected=expected)

    def append_option_records(self, notebook_id, option_id, records, *, expected, dispatch=None):
        path = self._option_path(notebook_id, option_id)
        with self._lock, jsonl_writer(path, batch=True) as publish:
            if self._publishing(notebook_id, option_id):
                raise OptionRevisionStale("Resume the interrupted batch before changing this option.")
            changed = expected is not None and expected.journal_version != _file_version(path)
            if expected is not None and (expected.option_id != option_id or expected.notebook_id != notebook_id
                                        or not expected.journal_version or (changed and dispatch is None)):
                raise OptionRevisionStale("the option changed before the transition", option_id=option_id)
            if dispatch is not None:
                if (dispatch["option_id"] != option_id or dispatch["record_type"] != "capability_dispatch_receipt"
                        or dispatch["option_revision"] != expected.current_revision.option_revision):
                    raise OptionRevisionStale("the gateway receipt changed option", option_id=option_id)
                records = (dispatch,) if changed else (dispatch, *records)
            publish([{"recorded_at": notebook_timestamp(), **record} for record in records])
            return not changed

    def planning_summaries(self, notebook_id):
        """Preserve the last published input to a replan, even after a partial write."""
        with self._lock:
            pending = self._pending_batches(notebook_id)
            hidden = {key: batch for batch, row in pending.items() for key in row["option_ids"]}
            summaries = []
            for key in sorted(self._option_ids(notebook_id)):
                view = self._read_option(notebook_id, key)
                versions = view.stored_revisions
                if view.current_revision.batch_id == hidden.get(key):
                    versions = versions[:-1]
                if versions:
                    stored = versions[-1]
                    summaries.append({
                        "option_id": key, "batch": view.batch_id, "rank": view.rank,
                        "option_revision": stored.revision.option_revision, "lifecycle_status": view.lifecycle_status,
                        "canonical_proposal_hash": stored.canonical_proposal_hash,
                    })
            if pending != self._pending_batches(notebook_id):
                raise OptionRevisionStale("Options changed while planning. Reload the notebook.")
            return summaries

    def _option_ids(self, notebook_id):
        directory = self.notebook_dir(notebook_id) / OPTIONS_DIRNAME
        return {path.stem for path in directory.glob("*.jsonl")}

    def option_ids(self, notebook_id: str) -> list[str]:
        with self._lock:
            ids = self._option_ids(notebook_id)
            for group in self._pending_batches(notebook_id).values():
                ids.difference_update(group["option_ids"])
            return sorted(ids)

    def read_option(self, notebook_id: str, option_id: str) -> OptionView:
        with self._lock:
            view = self._read_option(notebook_id, option_id)
            if self._publishing(notebook_id, option_id):
                raise OptionRevisionStale("Resume the interrupted batch before using this option.", option_id=option_id)
            return view

    def _read_option(self, notebook_id: str, option_id: str) -> OptionView:
        path = self._option_path(notebook_id, option_id)
        try:
            with self._lock:
                version = _file_version(path)
                records = list(iter_jsonl(path, strict=True))
                if version != _file_version(path):
                    raise ValueError("the option changed during the read")
            return self._fold_option(notebook_id, option_id, records, version)
        except (ValueError, KeyError, TypeError) as error:
            raise OptionRevisionStale(
                "The option journal is incomplete or inconsistent. Reconcile it before continuing.",
                option_id=option_id, reason="option_journal_invalid") from error

    @staticmethod
    def _fold_option(notebook_id, option_id, records, version):
        if not records:
            raise OptionNotFound(f"unknown option: {option_id}", option_id=option_id)

        header: dict[str, Any] | None = None
        stored: list[StoredRevision] = []
        lifecycle: list[dict[str, Any]] = []
        executions: list[dict[str, Any]] = []
        results: list[dict[str, Any]] = []
        for record in records:
            kind = record.get("record_type")
            if record.get("option_id", option_id) != option_id:
                raise ValueError("another option occurs in this journal")
            if kind == RECORD_OPTION:
                if header is not None or record["notebook_id"] != notebook_id:
                    raise ValueError("an option has only one initial notebook")
                header = record
            elif kind == RECORD_REVISION:
                row = StoredRevision.from_dict(record)
                if row.revision.notebook_id != notebook_id or row.revision.option_revision != len(stored) + 1:
                    raise ValueError("option revisions must be contiguous and in the same notebook")
                stored.append(row)
            elif kind == RECORD_LIFECYCLE:
                lifecycle.append(record)
            elif kind == RECORD_EXECUTION:
                executions.append(record)
            elif kind == RECORD_EXECUTION_RESULT:
                results.append(record)
        if header is None or not stored or not lifecycle:
            raise OptionNotFound(
                f"option log for {option_id} is incomplete", option_id=option_id
            )
        return OptionView(
            option_id=option_id,
            notebook_id=notebook_id,
            batch_id=str(header["batch_id"]),
            rank=int(header["rank"]),
            created_at=str(header["created_at"]),
            stored_revisions=tuple(stored), journal_version=version,
            lifecycle_history=tuple(lifecycle),
            executions=tuple(executions),
            execution_results=tuple(results),
        )


__all__ = [
    "NOTEBOOK_DIRNAME",
    "Notebook",
    "NotebookStore",
    "OptionView",
    "ProjectionSource",
    "RECORD_EXECUTION",
    "RECORD_EXECUTION_RESULT",
    "RECORD_LIFECYCLE",
    "RECORD_OPTION",
    "RECORD_REVISION",
    "StoredRevision",
    "WorkflowSource",
    "dataset_workflow_source_pin",
    "reserve_dataset_upload_workflow_source",
]

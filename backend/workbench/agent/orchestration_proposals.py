"""orchestration proposals: methods over the existing shared state."""
from __future__ import annotations
import json
import re
from pathlib import Path
from typing import Any, Iterable
from ..services.rerun_service import RerunService, RerunServiceError, RerunSource, RerunSubmissionRequest
from ..api_errors import WorkbenchAPIError
from ..services.operation_service import ProposalLifecycle
from . import operation_requests
from .operation_requests import OperationRequest, OperationReceipt
from .proposals import ProposalInvocation, ProposalRevision
from .proposal_text import bounded_audit_content
from .tools import ToolVisibleError
from .operation_handlers.proposal_arguments import _overrides_from_proposal_changes, _require_editable_rerun_target

_EXCLUSION = re.compile(r"\b(?:exclud\w*|without|remov\w*|drop(?:s|ped|ping)?|omit\w*|except(?:ing)?)\b(.{1,80})", re.I)


def _letters(text: str) -> str:
    return re.sub(r"[^0-9a-z]+", "", text.lower())


def _only_lists_values(steps, columns: set[str]) -> bool:
    """Every step tabulates nothing but these columns: a look at how a value is spelled, not an analysis."""
    return all(isinstance(step, dict) and step.get("operation_id") == "statistical.explore"
               and isinstance(spec := step.get("spec"), dict) and spec.get("operation") == "tabulate"
               and not spec.get("options") and spec.get("selected_columns")
               and set(map(str, spec["selected_columns"])) <= columns for step in steps)


class OrchestrationProposals(ProposalLifecycle):
    def _operation_chain(self, session_id: str, target: dict[str, Any]) -> str:
        """Bind Main operations to a project-owned source without changing its role."""
        import hashlib
        from .chains import ensure_chain_root

        metadata = self.repository.get_metadata(session_id)
        if metadata["role"] == "chain":
            return str(metadata["chain_id"])
        source_run_id = str(target["run_id"])
        identity = hashlib.sha256(f"{session_id}:{source_run_id}".encode()).hexdigest()[:24]
        chain_id = f"main_source_{identity}"
        ensure_chain_root(self.repository.root, runs_root=self.data_operation_project_root / "runs",
            chain_id=chain_id, active_head_run_id=source_run_id, agent_session_id=session_id)
        return chain_id

    def _preflight_workflow_columns(self, arguments: dict[str, Any], *, effects=None, resolved=None) -> tuple[str | None, Any, set[str]]:
        """Check workflow columns and automatic group counts before admission.

        Confirmation compiles against the same columns; in QRData 40 all 12 stuck operations
        passed the proposal and only failed here, so the Agent never heard why.
        """

        steps = (arguments.get("changes") or {}).get("steps")
        target = arguments.get("target") or {}
        if not isinstance(steps, list) or not target.get("run_id") or not target.get("node_ref"):
            return None, None, set()
        from ..statistical_exploration import resolve_statistical_source
        from ..services.operation_catalog import check_direct_inputs
        from .workflow_contracts import validate_workflow_steps

        project_root = Path(getattr(self.context_provider, "project_root", self.repository.root.parent)).expanduser().resolve()
        try:
            source, frame = resolved or resolve_statistical_source(
                project_root, source_run_id=str(target["run_id"]), source_node_id=str(target["node_ref"]),
                source_artifact_id=str(target["artifact_id"]))
        except (OSError, ValueError, KeyError):
            return None, None, set()  # Confirmation resolves the source for itself and reports any failure there.
        from ..contracts.common.errors import OperationValidationError

        try:
            normalized = validate_workflow_steps(steps, available_columns=list(frame.columns))
        except OperationValidationError as missing:
            decisive = (self._preflight_pack_steps(arguments, frame=frame, existing_only=True)
                        if "missing column(s)" in str(missing) else None)
            if decisive is None:
                raise
            raise OperationValidationError(f"{missing} Also, with the columns that exist, {decisive}") from missing
        checked = check_direct_inputs(frame, normalized, project_root=project_root, target=target, effects=effects)
        return source["source_sha256"], frame, checked

    def _proposal_source_frame(self, target: dict[str, Any]) -> Any:
        """Resolve the source and its verified frame from the same descriptor."""
        from ..data_operations import resolve_data_column_cast_source

        root = getattr(self.context_provider, "project_root", self.repository.root.parent)
        try:
            source, frame = resolve_data_column_cast_source(
                root, source_run_id=str(target["run_id"]), source_node_id=str(target["node_ref"]))
        except (OSError, ValueError, KeyError):
            return None
        if target.get("artifact_id") not in (None, source["source_artifact_id"]):
            raise ToolVisibleError("The selected dataset changed. Inspect its current artifact.")
        return frame

    def _preflight_pack_steps(self, arguments: dict[str, Any], *, frame=None, existing_only=False, checked=()) -> str | None:
        from ..services.workflow_requests import preflight_unchecked_inputs

        steps = (arguments.get("changes") or {}).get("steps")
        target = arguments.get("target") or {}
        if isinstance(steps, list) and target.get("run_id") and target.get("node_ref"):
            return preflight_unchecked_inputs(
                steps, checked, lambda: frame if frame is not None else self._proposal_source_frame(target),
                existing_only=existing_only,
            )

    def _latest_user_text(self, session_id: str) -> str:
        """The person's most recent message; Workbench continuations are not user messages."""

        try:
            content = self.repository.last_user_text(session_id)
            return content if isinstance(content, str) else ""
        except (KeyError, ValueError, OSError):
            return ""

    def _preflight_claimed_exclusions(self, arguments: dict[str, Any], request_text: str = "", *, frame=None) -> None:
        """Refuse a plan whose stated effect, or the request it answers, excludes a data value no step filters.

        QRData 397 (2026-11-02): expected_effect said "excluding Palm Beach county", no step
        filtered anything, and the answer reported a fit on all 67 counties as the fit without it.
        In the 3724e8b2 round the plan no longer said it, but the request did ("we fit the model
        without Palm Beach county") and the answer again claimed the exclusion: the prompt's 68
        counties against 67 rows led the model to believe the row was already gone.
        Only a plan with no filtering step at all is refused, so an exclusion written by row
        position or by another column still passes, and so does a plan that only lists the values of the
        column the exclusion names, which is how the stored spelling is found.
        """

        texts = [str(text) for text in arguments.get("expected_effect") or () if isinstance(text, str)]
        phrases = [(match.group(1), "expected_effect says it excludes")
                   for text in texts for match in _EXCLUSION.finditer(text)]
        phrases += [(match.group(1), "the request asks to exclude") for match in _EXCLUSION.finditer(request_text or "")]
        steps = (arguments.get("changes") or {}).get("steps")
        target = arguments.get("target") or {}
        if not phrases or not isinstance(steps, list) or not target.get("run_id") or not target.get("node_ref"):
            return
        encoded = json.dumps(steps, ensure_ascii=False)
        if any(isinstance(step, dict) and str(step.get("operation_id", "")).startswith("data.") for step in steps) \
                or any(key in encoded for key in ('"filters"', '"exclude', '"subset')):
            return
        from ..contracts.common.errors import OperationValidationError

        if frame is None:
            frame = self._proposal_source_frame(target)
        if frame is None:
            return
        mentions = []
        wanted = set()
        for phrase, said in phrases:
            # Whole words only, joined as the data may spell them: "Palm Beach" names PalmBeach.
            words = re.findall(r"[0-9a-z]+", phrase.lower())
            spoken = {"".join(words[start:stop]) for start in range(len(words))
                      for stop in range(start + 1, min(start + 5, len(words) + 1))}
            mentions.append((spoken, said))
            wanted.update(spoken)
        values: dict[str, tuple[str, str]] = {}
        for column in frame.columns:
            series = frame[column]
            if series.dtype.kind in "biufcmM":
                continue
            distinct = series.dropna().astype(str).unique()
            if len(distinct) > 5000:
                continue
            for value in distinct:
                key = _letters(value)
                if len(key) >= 3 and key in wanted:
                    values.setdefault(key, (str(column), str(value)))
        named = {column for spoken, _ in mentions for key, (column, _) in values.items() if key in spoken}
        if _only_lists_values(steps, named):
            return
        for spoken, said in mentions:
            for key, (column, value) in values.items():
                if key in spoken:
                    # State what the data holds: in the 55ce11c1 round the model believed the value was
                    # already gone, dropped the claim from expected_effect, and claimed it again in its answer.
                    present = int((frame[column].astype(str) == value).sum())
                    raise OperationValidationError(
                        f"{said} {value!r} (column {column}), but the source still has "
                        f"{present} of {len(frame)} rows with {column} = {value!r} and no step filters anything. "
                        f"Add a data.subset step with filters [{{\"column\": \"{column}\", \"op\": \"ne\", "
                        f"\"value\": \"{value}\"}}] and fit on its output. If the exclusion is not intended, "
                        f"say so and do not report the result as excluding {value!r}."
                    )

    def _preflight_model_rerun_declarations(
        self, arguments: dict[str, Any], *, metadata_edit: bool = False, source=None
    ) -> str | None:
        """Bind the submitted model inputs and reject ineffective declarations."""
        from ..model_options import ModelOptionsError
        from ..services.run_service import RerunDeclarationError
        from .operation_handlers.proposal_arguments import _reject_model_options

        project = getattr(self.context_provider, "project_root", None)
        target = arguments.get("target") or {}
        run = target.get("run_id")
        if project is None or not isinstance(run, str) or not run:
            return None
        source = source or RerunSource(project, run)
        changes = _overrides_from_proposal_changes(dict(arguments.get("changes") or {}))
        try:
            _require_editable_rerun_target(source.root, run, arguments, source)
            request = RerunSubmissionRequest(run, target.get("node_ref"), changes, metadata_edit=metadata_edit)
            return RerunService(project).review(request, source)
        except ToolVisibleError:
            raise
        except (RerunServiceError, WorkbenchAPIError, OSError, ValueError) as exc:
            if isinstance(exc, RerunServiceError):
                if isinstance(exc.__cause__, ModelOptionsError):
                    _reject_model_options(exc.__cause__, changes.get("model_options") or {})
                if isinstance(exc.__cause__, RerunDeclarationError) or exc.code == "invalid_overrides":
                    raise ToolVisibleError(f"{exc.code}: {exc}") from exc
            raise ToolVisibleError(
                "MODEL_RERUN_SOURCE_UNAVAILABLE: Cannot verify the saved inputs for the selected run. "
                "No proposal was created. Inspect the source run and restore its registered inputs/upload, "
                "or select another rerunnable model. Do not retry the unchanged request."
            ) from exc

    def admit_operation_request(
        self,
        request: OperationRequest,
        *,
        chain_id: str,
        session_id: str | None = None,
        command_id: str | None = None,
        proposal_id: str | None = None,
        invocation: ProposalInvocation | None = None,
        plan_only: bool = False,
        allowed_operations=None,
    ) -> OperationReceipt:
        """Admit a typed request under a server-selected Chain session."""

        if session_id is None:
            session_id, _agent = self._chain(chain_id)
        fit_scope = None
        from .proposals import is_single_fit, table_request
        parts = request.operation_id, request.changes, request.preconditions
        table = not plan_only and table_request(*parts)
        if not plan_only and (table or is_single_fit(*parts)):
            from ..canonical import sha256_canonical
            from .permissions import Rules
            rules = self.permission_rules or Rules()
            def ordered(entries):
                return sorted((r.permission_class.value, r.operation_id or "") for r in entries)
            plan = self._current_plan(session_id)
            question = self.repository.last_user_entry(session_id) if table else None
            fit_scope = sha256_canonical({
                **({"question_id": question.entry_id} if question else {}),
                "mode": self.execution_mode, "policy": self.execution_policy,
                "rules": {name: ordered(getattr(rules, name)) for name in ("allow", "ask", "deny")},
                "grants": ordered(self.session_grants.entries if self.session_grants else []),
                "allowed_operations": sorted(allowed_operations) if allowed_operations is not None else None,
                "plan": [plan.plan_id, plan.approved_version, plan.allowed_classes, plan.delivery_request_sha256] if plan else None,
            })
        return operation_requests.admit(
            request,
            chain_id=chain_id,
            session_id=session_id,
            command_id=command_id,
            proposal_id=proposal_id,
            repository=self.repository,
            operation_registry=self.operation_registry,
            proposal_store=self.proposal_store,
            events=self.events,
            invocation=invocation,
            plan_only=plan_only, fit_scope=fit_scope,
        )

    def prior_fit_result(self, request, session_id, chain_id):
        """Read a completed pre-index fit from this session's real approval and operation."""
        from .chains import session_owns_chain
        from .proposals import fit_identity, is_single_fit

        if (not is_single_fit(request.operation_id, request.changes, request.preconditions)
                or not session_owns_chain(self.repository, session_id=session_id, chain_id=chain_id)):
            return None
        candidates = self.repository.operation_confirmations(
            session_id, operation_id=request.operation_id, exclude_prefix="proposal_fit_")
        if not candidates:
            return None
        identity = fit_identity(dict(vars(request), session_id=session_id, chain_id=chain_id,
                                     evidence_refs=list(request.evidence_refs), risks=list(request.risks)))
        for payload in candidates:
            confirmed = payload["confirmation"]
            if confirmed.get("session_id") != session_id or confirmed.get("chain_id") != chain_id:
                continue
            proposal = self.proposal_store.latest_revision(confirmed["proposal_id"])
            if proposal.matches_fit(identity):
                operation_requests.validate(request, self.operation_registry.require(request.operation_id, request.operation_version))
                return self.confirmed_fit_receipt(proposal, legacy=payload)
        return None

    @staticmethod
    def _fit_result(record):
        from ..repository.operation_records import completed_steps

        steps = completed_steps(record)
        completed = steps is not None
        branches = [{k: branch[k] for k in ("branch_id", "model_id", "run_id") if k in branch}
                    for step in (steps or {}).values() if step.get("status") == "completed"
                    for branch in step.get("model_branches") or () if isinstance(branch, dict)]
        run_ids = {branch["run_id"] for branch in branches if branch.get("run_id")}
        run_id = record.outputs.get("run_id") or record.outputs.get("target_run_id")
        if not run_id and len(run_ids) == 1:
            run_id = run_ids.pop()
        return {"proposal_id": record.proposal_id, "executed": completed,
                "operation": {"record_id": record.record_id, "status": record.status,
                              "run_id": run_id if completed else None,
                              "model_branches": branches, "error": record.error}, "reused": True,
                "guidance": ("Read the registered result of this approved fit using its operation record." if completed
                             else "Inspect the existing operation and reconcile its state before retrying.")}

    def confirmed_fit_receipt(self, proposal, *, legacy=None, upload=None):
        from ..operation_approvals import is_uploaded_fit
        from ..research_contracts import same_request

        from ..repository.proposals import INDEXED_PREFIXES

        if legacy is None and not proposal.proposal_id.startswith(INDEXED_PREFIXES):
            return None
        try:
            confirmation = self.proposal_store.latest_confirmation(proposal.proposal_id)
            if confirmation is None and legacy is None:
                return None
            if (not confirmation or confirmation.status != "confirmed" or confirmation.fingerprint != proposal.fingerprint
                    or confirmation.command_id != proposal.command_id
                    or legacy is not None and not same_request(confirmation.to_dict(), legacy["confirmation"])):
                raise ValueError("The fit confirmation changed.")
            record = self.operation_store.for_confirmation(confirmation)
            if record is None and legacy is None:
                return {"proposal_id": proposal.proposal_id, "executed": False, "status": "confirmed",
                        "guidance": "This fit is approved and awaits its execution record."}
            if (not record or not record.matches_confirmation(confirmation) or record.command_id != confirmation.command_id
                    or legacy is not None and legacy.get("operation_record_id") != record.record_id):
                raise ValueError("The fit record changed.")
            if record.status == "completed":
                if proposal.proposal_id.startswith("proposal_table_"):
                    from ..services.research_history import verify_workflow_reuse
                    from ..services.workflow_operations import require_workflow_effect

                    root = self.operation_store.root.parent
                    state, draft = require_workflow_effect(root, record, proposal, confirmation)
                    verify_workflow_reuse(root, draft, state)
                    addresses = [{"step_id": step.step_id, "run_id": step.produced_dataset["run_id"],
                                  "node_id": step.produced_dataset["node_ref"]} for step in state.steps.values()]
                    return {**self._fit_result(record), "datasets": addresses,
                            "guidance": "Already completed. Use these registered addresses with show_dataset_rows."}
                self.require_fit_effect(record, proposal, confirmation)
                if is_uploaded_fit(record):
                    from .genesis_upload import binding, fit_receipt
                    draft = upload or binding(self.repository, record.agent_session_id, proposal)
                    effect = fit_receipt(self.operation_store.root.parent, record, draft,
                                         record.execution["execution_key"], record.execution["bindings"]["run_id"])
                    if not same_request(effect.outputs, record.outputs):
                        raise ValueError("The uploaded fit result changed.")
            return self._fit_result(record)
        except (KeyError, TypeError, ValueError, OSError, RuntimeError, AttributeError) as exc:
            from ..refusals import refuse

            raise refuse(ToolVisibleError, "Reconcile the existing operation with its approval and execution receipts.",
                         decide="Keep the existing operation and ask the user to review its history before retrying.") from exc

    def revise_proposal(
        self,
        proposal_id: str,
        *,
        base_revision: int,
        changes: dict[str, Any],
        expected_effect: Iterable[str] | None = None,
        risks: Iterable[str] | None = None,
    ) -> ProposalRevision:
        latest = self.proposal_store.latest_revision(proposal_id)
        definition = self.operation_registry.require(
            latest.operation_id,
            latest.operation_version,
        )
        definition.validate(
            target=latest.target,
            preconditions=latest.preconditions,
            changes=changes,
        )
        if latest.operation_id == "operation.multi_step":
            from ..data_operation_registry import get_data_operation

            if any((entry := get_data_operation(step["operation_id"])) and entry.impact
                   for change in (latest.changes, changes) for step in change["steps"]
                   if step["operation_id"].startswith("data.")):
                effects = []
                self._preflight_workflow_columns({"target": latest.target, "changes": changes}, effects=effects)
                expected_effect = [*effects, *(expected_effect or ())]
        revised = self.proposal_store.revise(
            proposal_id,
            base_revision=base_revision,
            changes=changes,
            expected_effect=expected_effect,
            risks=risks,
        )
        self.repository.append_once(
            revised.session_id,
            "custom_message",
            {
                "message_type": "operation_proposal_revision",
                "audience": "model",
                "content": bounded_audit_content(revised.to_dict()),
                "proposal": revised.to_dict(),
            },
            key=revised.proposal_id, stage=f"operation_proposal_revision:{revised.revision}",
        )
        self.events.emit(
            revised.session_id,
            "proposal_revision",
            revised.to_dict(),
            command_id=revised.command_id,
        )
        return revised

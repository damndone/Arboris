"""Deterministic Notebook planning transitions; never calls a model or Core."""

from __future__ import annotations

import json
import math
import time
from copy import deepcopy
from typing import Any
from uuid import uuid4

from ..phases import PhaseRequest, PhaseStep, RecordedProviderError
from ..context_compiler import (
    freshness_dependency_fingerprint,
    generation_context_hash,
    notebook_planning_workbench_context,
)
from ...notebook.evidence import DataEvidencePackV1, InspectionRequest
from ...notebook.evidence import COMPARISON_INSPECTIONS, INSPECTION_IDS, comparison_evidence_pack, comparison_evidence_payload
from ...canonical import sha256_canonical
from ...research_contracts import same_request
from ...notebook.artifacts import (
    ARTIFACT_VOCABULARY_VERSION,
    CAPABILITY_ARTIFACT_VOCABULARY_VERSION,
    DECLARED_ARTIFACT_TYPES,
)
from ...contracts.workflow.recipes import recipe_contract_for_model_type
from .types import (
    NotebookPlanningUnavailable,
    NotebookPlanningTimeout,
    NotebookNoEligibleCapability,
    NotebookPlanningContractError,
    PlanningResult,
    PlanningRefusal,
)
from .normalize import (
    _interaction_mode,
    _has_complete_baseline_evidence,
    _inspection_requests,
    _canonicalize_provider_option_batch,
    _parse_submissions,
    _parse_planning_refusal,
    _evidence_citation_policy,
    _append_evidence_pack,
    _execution_pins,
    _typed_operation_contracts,
)
from .corrections import _append_contract_correction
from .provider_contract import INSPECT, _notebook_tools_for
from .validation import _validate_submissions, _published_artifact_types

MAX_PLANNING_MESSAGE_CHARS = 1024 * 1024


def _model_capability_catalog(catalog, context_payload):
    """Reference identical wire contracts already carried by this packet."""
    workflow = context_payload["typed_operation_contracts"].get("operation.multi_step")
    if workflow is None:
        return catalog
    step_contracts = workflow["step_vocabulary"]["step_operations"]
    projected = dict(catalog)
    for operation_id, entry in catalog.items():
        contract = entry.get("workflow_step_contract")
        if (
            not isinstance(contract, dict)
            or operation_id not in step_contracts
            or "workflow_step_contract_ref" in entry
        ):
            continue
        # Compare JSON values, including types that Python equality can conflate.
        if json.dumps(contract, sort_keys=True) != json.dumps(step_contracts[operation_id], sort_keys=True):
            continue
        compact = dict(entry)
        del compact["workflow_step_contract"]
        token = operation_id.replace("~", "~0").replace("/", "~1")
        compact["workflow_step_contract_ref"] = (
            "/context/typed_operation_contracts/operation.multi_step/step_vocabulary/step_operations/"
            + token
        )
        projected[operation_id] = compact
    return projected


def _resolved(pack):
    return {record.inspection_id for record in pack.records if record.status in {"completed", "partial"}}


class NotebookPlanningPhase:
    replay_safe = False

    def __init__(self, *, context, initial_evidence, capability_catalog,
                 artifact_types_by_capability, inspection_executor, recommendation_validator,
                 operation_registry, proposal_validator, available_inspections,
                 max_inspection_rounds, max_contract_corrections, model_timeout_s,
                 planning_timeout_s, request_config, episode_id=None):
        self.context = context
        self.capability_catalog = dict(capability_catalog)
        self.artifact_types_by_capability = artifact_types_by_capability
        self.inspection_executor = inspection_executor
        self.recommendation_validator = recommendation_validator
        self.operation_registry = operation_registry
        self.proposal_validator = proposal_validator
        interaction_mode = _interaction_mode(context)
        self.result_blind = interaction_mode == "plan"
        allowed = COMPARISON_INSPECTIONS if self.result_blind else INSPECTION_IDS
        self.available_inspections = frozenset(available_inspections).intersection(allowed)
        self.max_inspection_rounds = max_inspection_rounds
        self.max_contract_corrections = max_contract_corrections
        self.model_timeout_s = model_timeout_s
        self.planning_timeout_s = planning_timeout_s
        self.request_config = dict(request_config)
        if episode_id is not None and (type(episode_id) is not str or not episode_id):
            raise NotebookPlanningContractError("planning episode_id must be a non-empty string")
        self._bound_episode = episode_id
        self.episode_id = uuid4().hex if episode_id is None else episode_id
        self.deadline = None if planning_timeout_s is None else time.monotonic() + planning_timeout_s
        self.total_budget_limited = False
        self.round_number = 0
        self.inspection_rounds = 0
        self.contract_corrections = 0
        self.evidence = comparison_evidence_pack(initial_evidence) if self.result_blind else initial_evidence
        self.requests_seen = []
        self.terminal_inspection_ids = _resolved(self.evidence)
        max_options = 1 if interaction_mode == "action" else 3
        catalog = self.capability_catalog or {name: {} for name in context.available_capabilities}
        catalog = {
            capability_id: dict(declaration)
            for capability_id, declaration in catalog.items()
        }
        for capability_id, declaration in catalog.items():
            contract = recipe_contract_for_model_type(
                declaration.get("model_type", capability_id)
            )
            if contract is not None:
                declaration["recipe_contract"] = contract.to_payload()
        if not catalog:
            raise NotebookNoEligibleCapability("no registered executable Notebook capability is available")
        context_payload = notebook_planning_workbench_context(context, result_blind=self.result_blind)
        context_payload["interaction_mode"] = interaction_mode
        context_payload["execution_pins"] = self._execution_pins(context)
        inspections = sorted(self._active_inspections())
        context_payload["available_inspection_ids"] = inspections
        context_payload["typed_operation_contracts"] = self._typed_operation_contracts(context)
        context_payload["artifact_vocabulary"] = {
            "version": ARTIFACT_VOCABULARY_VERSION,
            "declared_artifact_types": dict(DECLARED_ARTIFACT_TYPES),
            "capability_version": CAPABILITY_ARTIFACT_VOCABULARY_VERSION,
            "capability_artifact_types": {
                capability_id: dict(kinds)
                for capability_id in sorted(catalog)
                if (kinds := self._published_artifact_types(capability_id))
            },
            "required_expectations_must_use_declared_ids": True,
        }
        if self.result_blind:
            context_payload["model_projection_hash"] = "sha256:" + sha256_canonical(context_payload)
        messages: list[dict[str, Any]] = [
            {
                "role": "system",
                "content": (
                    (
                        "Plan mode: submit one to three genuinely distinct, non-duplicate "
                        "executable paths. Do not force three options: submit one when the "
                        "evidence does not support meaningful alternatives, and say why. "
                        if interaction_mode == "plan"
                        else
                        "Action mode: the user chose direct specification checking. Submit exactly "
                        "one typed, editable Draft path with rank 1. Do not create alternatives, "
                        "call it a recommendation, or execute it. Treat the user's goal as the "
                        "requested specification; list only evidence-backed necessary assumptions "
                        "and limitations. "
                    )
                    + (
                        "Result-blind comparison: compare question fit, data support, assumptions, cost and domain practice, "
                        "in that order. Never rank substantive specifications by significance, R-squared or fitted effects. "
                        "Raw source rows and post-fit evidence are withheld; forecast score comparison is unavailable "
                        "until evaluation-set sealing is verified. User-supplied goals are not certified result-free. "
                        if self.result_blind else ""
                    )
                    + "Use only the three typed Notebook tools. Never invent metrics or executable capability ids. "
                    "When the request cannot be safely or honestly turned into a registered executable plan, "
                    "call decline_notebook_plan with one published reason_code and a concise user-facing message; "
                    "a refusal is terminal and must not be combined with a submission. "
                    "Treat completed evidence already supplied in the initial Evidence Pack as sufficient. "
                    f"{self._inspection_instructions(inspections)}"
                    "Submitted typed options must cite completed evidence refs. Comparative claims are "
                    "bound by the option's structured evidence_refs; do not use unsupported prose. "
                    "Evidence with status partial or failed is non-citable. A partial bounded inspection is "
                    "terminal for that inspection id: describe its omissions as a limitation, but do not "
                    "request it again merely to remove a declared cap. "
                    "Copy execution_pins exactly: for a standalone dataset proposal use model.genesis and set "
                    "target.dataset_source_id exactly to context.projection_source.upload_sha256; for a "
                    "dataset-rooted operation.multi_step use its target_exact and preconditions_exact instead. "
                    "A RecipeContract always remains a dataset-rooted model.genesis proposal when the "
                    "Notebook projection is a dataset, even after that Notebook has an active result head: "
                    "copy the dataset genesis pin and do not turn an ETS or ARMA/GARCH Recipe into a "
                    "model.rerun merely because a prior result is visible. "
                    "For a run proposal copy the active-head and node pins without rewriting them. For model.genesis, "
                    "changes may contain only table_params, model_params, or model_options, each as an object; "
                    "put model-specific fields inside one of those objects, never directly in changes. "
                    "For model.genesis, model_params must include an evidence-backed model_type. "
                    "Use the server-published capability form for that family: x is non-empty only "
                    "when the selected family requires covariates; DID families instead require their "
                    "published entity, time, and cohort or treatment-path columns. Do not add OLS "
                    "covariance fields to a DID family. "
                    "When context.typed_operation_contracts publishes operation.multi_step, use it for a "
                    "typed statistical workflow that needs declared categorical terms, polynomial terms, "
                    "or declared post-estimation steps. Copy its target_exact and preconditions_exact "
                    "verbatim, and use only its published step vocabulary. Every entry in changes.steps "
                    "has exactly this outer envelope: step_id, operation_id, spec, plus optional "
                    "depends_on and expected_artifacts. Omit depends_on when a step has no prerequisite; "
                    "otherwise depends_on must be a JSON array of exact earlier step_id strings, for example "
                    "[\"source_step\"], never a string, object, or branch_id. Put every operation-specific field inside spec; "
                    "never place model, exploration, or adapter fields beside spec. Do not replace a categorical "
                    "term with a numeric code or omit a requested polynomial/post-estimation step. "
                    "Each completed model.genesis branch automatically materializes residuals_vs_<predictor> and "
                    "fitted_vs_<predictor> diagnostic figures for its declared predictor columns. When the user "
                    "requests residuals versus a declared predictor, include that predictor in the branch and describe "
                    "the persisted diagnostic figure; do not claim that a separate scatter step is required. "
                    "capability_id identifies the primary server-published analytical capability, never "
                    "the operation.multi_step envelope. For a workflow with model.genesis it may name one "
                    "declared model_family; for a P7-only workflow it must name one P7 operation_id that "
                    "is actually present in changes.steps. Every model.genesis step must "
                    "use a server-published model_family; panel_ols requires entity_col or time_col, and "
                    "clustered panel_ols requires entity_col. "
                    "For OLS, the server-owned Agent envelope is model_options.covariance and its only "
                    "published values are robust, clustered, and unadjusted. For model.genesis, the "
                    "legacy model_params.covariance field is also accepted for human/Draft compatibility, "
                    "but a typed Agent option should use model_options.covariance so the contract binding "
                    "and rerun path remain inspectable. "
                    "For model.custom, capability_id selects a server-published planner projection; "
                    "changes may contain only operation, input_handle, parameters, and consumer_slots. "
                    "The server injects capability_ref and binding_ref. Never invent entrypoints, source "
                    "paths, dependency refs, trust tiers, admission refs, or executable permissions. "
                    "A custom option is experimental/high-risk by default and still requires the existing "
                    "Proposal/Risk authorization and containment gateway; it is never an automatic fallback. "
                    "For a regression model, y and x must be exact column names present in completed profile/sample evidence. "
                    "For a RecipeContract, do not submit regression y/x fields: use its exact model_options time/value fields. "
                    "Every time-series Recipe must have model_options.time_index_semantics resolved before Draft validation. "
                    "You may omit that field only when the current context includes an eligible approved memory default "
                    "for the same Recipe; the server then applies its exact registered value and provenance. "
                    "Without that exact current default, set model_options.time_index_semantics explicitly. "
                    "Use regular_calendar only when completed evidence establishes constant elapsed intervals; "
                    "otherwise use observation_order and state that index interpretation as an assumption for user confirmation. "
                    "Never submit recipe_contract.server_owned_option_fields; the server binds those fields to the typed dataset target. "
                    "if the target is not supported by evidence, do not submit the option. "
                    "Use only published model_options fields and nesting from the selected capability's "
                    "model_options_vocabulary, option policy or Recipe. A rerun patch leaves other settings intact. "
                    "Submit covariance separately if the model declares only the top-level field. "
                    "Resolve workflow_step_contract_ref as a JSON Pointer into the packet containing the "
                    "capability catalog. Use the referenced full contract for the workflow step specification. "
                    "Omit model_options when the selected model declares no options. "
                    "Do not claim missingness is random, a model is superior, or a diagnostic is clean unless "
                    "the completed evidence record explicitly supports that claim. If evidence cannot separate "
                    "options, submit the options as tied/insufficient evidence rather than forcing a winner. "
                    "Only declare required artifacts whose ids appear in context.artifact_vocabulary; "
                    "for a capability with a capability_artifact_types entry, declare its listed "
                    "primary result artifact as required; if an artifact is not published there, "
                    "omit it rather than inventing an id."
                ),
            },
            {
                "role": "user",
                "content": json.dumps(
                    {
                        "context": context_payload,
                        "capability_catalog": _model_capability_catalog(catalog, context_payload),
                        "evidence": self._model_evidence(),
                        "evidence_citation_policy": self._evidence_citation_policy(
                            self.evidence
                        ),
                    },
                    ensure_ascii=False,
                ),
            },
        ]
        self.catalog = catalog
        self.max_options = max_options
        self.initial_messages = messages

    _evidence_citation_policy = staticmethod(_evidence_citation_policy)
    _append_evidence_pack = staticmethod(_append_evidence_pack)
    _append_contract_correction = staticmethod(_append_contract_correction)
    _execution_pins = staticmethod(_execution_pins)
    _typed_operation_contracts = staticmethod(_typed_operation_contracts)

    def _published_artifact_types(self, capability_id):
        return _published_artifact_types(capability_id, self.artifact_types_by_capability)

    def _validate_submissions(self, context, evidence, submissions, catalog, *, max_options):
        return _validate_submissions(context, evidence, submissions, catalog,
            operation_registry=self.operation_registry, proposal_validator=self.proposal_validator,
            artifact_types_by_capability=self.artifact_types_by_capability, max_options=max_options)

    def _model_evidence(self):
        return comparison_evidence_payload(self.evidence) if self.result_blind else self.evidence.to_dict()

    def _inspection_instructions(self, inspections):
        if not inspections:
            return "No additional inspections are available. "
        return (f"For up to {self.max_inspection_rounds} inspection turns use one to five distinct ids from "
                f"{', '.join(inspections)} only to fill evidence gaps. Use dataset:active or run:active "
                "for the current projection. Do not repeat completed inspections. ")

    def _active_inspections(self):
        if (self.inspection_executor is None or self.inspection_rounds >= self.max_inspection_rounds
                or _has_complete_baseline_evidence(self.evidence)):
            return ()
        return self.available_inspections

    def request(self, transcript):
        if self.round_number >= self.max_inspection_rounds + 1 + self.max_contract_corrections:
            raise NotebookPlanningContractError("planning loop did not submit an option batch")
        remaining = None if self.deadline is None else self.deadline - time.monotonic()
        if remaining is not None and remaining <= 0:
            self.total_budget_limited = True
            raise self.failure("timeout")
        self.total_budget_limited = remaining is not None and remaining < self.model_timeout_s
        self.round_number += 1
        messages = list(transcript) if transcript else list(self.initial_messages)
        # Refuse oversize input rather than truncating executable contracts or
        # an approval identity. Applies also to restored/correction messages.
        if any(len(json.dumps(message, ensure_ascii=False)) > MAX_PLANNING_MESSAGE_CHARS for message in messages):
            raise NotebookPlanningContractError("planning message budget exceeded")
        return PhaseRequest(
            messages=messages,
            tools=_notebook_tools_for(self.max_options, self._active_inspections()),
            model_config=dict(self.request_config),
            provider_timeout_s=self.model_timeout_s if remaining is None else min(self.model_timeout_s, remaining),
        )

    def failure(self, reason, error=None):
        if reason == "timeout":
            if self.total_budget_limited:
                return NotebookPlanningTimeout(f"Notebook planning exceeded the {self.planning_timeout_s:g}s total budget")
            return NotebookPlanningTimeout(f"Notebook planning provider exceeded {self.model_timeout_s:g}s")
        if reason == "budget":
            return NotebookPlanningContractError("planning loop did not submit an option batch")
        if isinstance(error, NotebookPlanningUnavailable):
            return error
        error_type = error.original_type if isinstance(error, RecordedProviderError) else type(error).__name__
        return NotebookPlanningUnavailable(f"model provider failed: {error_type}")

    def _contract(self, episode):
        return {"schema_version": 1, "episode_id": episode, "context_id": self.context.context_id,
            "comparison_profile": "result-blind-comparison/v1" if self.result_blind else None,
            "context_fingerprint": freshness_dependency_fingerprint(self.context),
            "batch_id": f"batch_agent_{self.context.context_id}_{episode}",
            "catalog": self.catalog, "request_config": dict(self.request_config),
            "model_timeout_s": self.model_timeout_s, "planning_timeout_s": self.planning_timeout_s,
            "max_inspection_rounds":self.max_inspection_rounds,
            "max_contract_corrections":self.max_contract_corrections,
            "available_inspections": sorted(self.available_inspections)}

    def checkpoint(self):
        return {**self._contract(self.episode_id), "checkpointed_at":time.time(),
            "remaining_wall_s": None if self.deadline is None else max(0.0, self.deadline - time.monotonic()),
            "rounds": self.round_number, "inspection_rounds": self.inspection_rounds,
            "contract_corrections": self.contract_corrections, "evidence": self.evidence.to_dict(),
            "requests_seen": [{"inspection_id": r.inspection_id, "target_ref": r.target_ref,
                "arguments": dict(r.arguments)} for r in self.requests_seen],
            "terminal_inspection_ids": sorted(self.terminal_inspection_ids)}

    def restore_checkpoint(self, checkpoint):
        """Validate the complete snapshot before changing counters or evidence."""
        evidence = _checkpoint_evidence(checkpoint)
        self._restore(checkpoint, comparison_evidence_pack(evidence) if self.result_blind else evidence)

    def _restore(self, checkpoint, evidence):
        episode = checkpoint.get("episode_id")
        if not isinstance(episode, str) or not episode or self._bound_episode not in (None, episode):
            raise NotebookPlanningContractError("planning episode changed")
        for key, expected in self._contract(episode).items():
            if not same_request(checkpoint.get(key), expected):
                if key == "comparison_profile" and self.result_blind:
                    raise NotebookPlanningContractError("legacy comparison transcript is not certified result-blind; start a new comparison")
                raise NotebookPlanningContractError("planning runtime contract changed: " + key)
        limits = {"rounds": self.max_inspection_rounds + self.max_contract_corrections + 1,
                  "inspection_rounds": self.max_inspection_rounds, "contract_corrections": self.max_contract_corrections}
        for key, maximum in limits.items():
            count = checkpoint.get(key)
            if type(count) is not int or not 0 <= count <= maximum:
                raise NotebookPlanningContractError("invalid planning counter: " + key)
        try:
            if not isinstance(checkpoint["requests_seen"], list):
                raise ValueError
            seen = [InspectionRequest(**item) for item in checkpoint["requests_seen"]]
            seen_ids = {r.inspection_id for r in seen}
            terminal = _resolved(evidence)
            if (checkpoint["terminal_inspection_ids"] != sorted(terminal) or len(seen_ids) != len(seen)
                    or not seen_ids <= terminal.intersection(self.available_inspections)
                    or len(seen) > 5 * checkpoint["inspection_rounds"]):
                raise ValueError
            remaining, saved_at = checkpoint["remaining_wall_s"], checkpoint["checkpointed_at"]
            if type(saved_at) not in (int, float) or not math.isfinite(saved_at):
                raise ValueError
            deadline = None
            if self.planning_timeout_s is not None:
                if type(remaining) not in (int, float) or not 0 <= remaining <= self.planning_timeout_s:
                    raise ValueError
                deadline = time.monotonic() + max(0, remaining - max(0, time.time() - saved_at))
            elif remaining is not None:
                raise ValueError
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            raise NotebookPlanningContractError("invalid planning checkpoint") from exc
        self._bound_episode = self.episode_id = episode
        self.round_number = checkpoint["rounds"]
        self.inspection_rounds = checkpoint["inspection_rounds"]
        self.contract_corrections = checkpoint["contract_corrections"]
        self.evidence = evidence
        self.requests_seen, self.terminal_inspection_ids, self.deadline = seen, terminal, deadline

    def _finish(self, state, messages, result):
        return PhaseStep(state, tuple(messages), result, {
            "episode_id": self.episode_id, "status": state,
            "option_ids": [item.option_id for item in result.submissions],
            **({"reason_code": result.reason_code, "message": str(result.message)[:320]}
               if isinstance(result, PlanningRefusal) else {}),
        })

    def _correction(self, error, *, call=None, messages=(), cause=None):
        if self.contract_corrections >= self.max_contract_corrections:
            if cause is not None:
                raise error from cause
            raise error
        self.contract_corrections += 1
        reply = list(messages)
        self._append_contract_correction(reply, call=call or {}, error=error, context=self.context,
            evidence=self.evidence, correction_number=self.contract_corrections, inspections=self._active_inspections())
        return PhaseStep("continue", tuple(reply))

    async def consume(self, events, *, error=None):
        if error is not None:
            raise self.failure("timeout" if isinstance(error, TimeoutError) else "provider", error) from error
        calls, done = [], False
        for event in events:
            if event.type == "error":
                if event.error == "provider_tool_arguments_invalid":
                    return self._correction(NotebookPlanningContractError("provider tool-call arguments were not valid JSON"))
                raise NotebookPlanningUnavailable(event.error or "model provider failed")
            if event.type == "done":
                done = True
            if event.type == "tool_call_delta" and event.tool_call:
                calls.append(event.tool_call)
        if not done:
            raise NotebookPlanningUnavailable("model provider returned no completion")
        if len(calls) != 1:
            reason = ("planning turn must contain exactly one typed tool call" if calls
                      else "text-only planning completion is not accepted")
            return self._correction(NotebookPlanningContractError(reason))
        call, = calls
        tool_id = call.get("tool_id")
        arguments = call.get("arguments")
        if tool_id == INSPECT:
            if not self._active_inspections():
                return self._correction(NotebookPlanningContractError("inspection is not available: no active inspection"))
            try:
                pending, reused = self._inspection_batch(arguments)
            except NotebookPlanningContractError as error:
                return self._correction(error, call=call)
            return await self._inspect(call, pending, reused)
        try:
            if tool_id == "decline_notebook_plan":
                result = _parse_planning_refusal(arguments, requests_seen=tuple(self.requests_seen),
                                                 evidence=self.evidence, rounds=self.round_number)
                return self._finish("refused", (), result)
            if tool_id != "submit_notebook_option_batch":
                raise NotebookPlanningContractError(f"unknown Notebook planning tool: {tool_id}")
            normalized = _canonicalize_provider_option_batch(arguments, evidence=self.evidence, catalog=self.catalog)
            submissions = _parse_submissions(normalized, max_options=self.max_options)
            submissions = self._validate_submissions(
                self.context, self.evidence, submissions, self.catalog, max_options=self.max_options)
        except NotebookPlanningContractError as error:
            return self._correction(error, call=call)
        return self._recommend(call, submissions)

    def _inspection_batch(self, arguments):
        requests = _inspection_requests(arguments)
        unavailable = {r.inspection_id for r in requests}.difference(self.available_inspections)
        if unavailable:
            raise NotebookPlanningContractError("inspection is not available: " + ", ".join(sorted(unavailable))
                                                + "; available: " + ", ".join(sorted(self.available_inspections)))
        known = {r.inspection_id: r for r in reversed(self.requests_seen)}
        pending, reused = [], set()
        for request in requests:
            key = request.inspection_id
            if key in known:
                original = known[key]
                if original.target_ref != request.target_ref or not same_request(original.arguments, request.arguments):
                    raise NotebookPlanningContractError("duplicate inspection id has conflicting arguments")
                reused.add(key)
            elif key in self.terminal_inspection_ids:
                if (request.target_ref != "run:active" or request.arguments or self.context.active_head_run_id is None
                        or self.evidence.source_id != f"run:{self.context.active_head_run_id}"):
                    raise NotebookPlanningContractError("duplicate inspection request")
                reused.add(key)
            else:
                pending.append(request)
            known[key] = request
        return tuple(pending), sorted(reused)

    async def _inspect(self, call, pending, reused):
        failures = []
        if pending:
            if self.inspection_executor is None:
                raise NotebookPlanningUnavailable("inspection executor is not configured")
            result = self.inspection_executor(pending, self.evidence)
            pack = await result if hasattr(result, "__await__") else result
            if not isinstance(pack, DataEvidencePackV1):
                raise NotebookPlanningContractError("inspection executor returned no Evidence Pack")
            if self.result_blind:
                pack = comparison_evidence_pack(pack)
            self.inspection_rounds += 1
            self.evidence = self._append_evidence_pack(self.evidence, pack)
            resolved = _resolved(pack)
            self.requests_seen.extend(r for r in pending if r.inspection_id in resolved)
            self.terminal_inspection_ids.update(resolved)
            failures = sorted({r.failure_code for r in pack.records if r.status == "failed" and r.failure_code})
        receipt = {"evidence": self._model_evidence(), "evidence_citation_policy": self._evidence_citation_policy(self.evidence),
                   "reused_inspection_ids": reused}
        messages = ({"role": "assistant", "tool_calls": [call]},
                    {"role": "tool", "tool_call_id": call.get("tool_call_id", "inspection"),
                     "content": json.dumps(receipt, ensure_ascii=False)})
        if failures:
            error = NotebookPlanningContractError("inspection evidence failed: " + ", ".join(failures))
            return self._correction(error, messages=messages)
        return PhaseStep("continue", messages)

    def _recommend(self, call, submissions):
        from ..notebook.producer import option_drafts_from_submissions

        try:
            decision = self.recommendation_validator.decide(
                batch_id=f"batch_agent_{self.context.context_id}_{self.episode_id}",
                candidates=option_drafts_from_submissions(self.context, submissions),
                evidence_pack=self.evidence,
                generation_context_hash=generation_context_hash(self.context),
                freshness_dependency_fingerprint=freshness_dependency_fingerprint(self.context),
            )
            drafts = option_drafts_from_submissions(self.context, submissions, decision=decision)
        except (KeyError, TypeError, ValueError) as error:
            return self._correction(NotebookPlanningContractError("server recommendation validation failed"),
                                    call=call, cause=error)
        return self._finish("completed", (), PlanningResult(tuple(self.requests_seen), self.evidence,
                                                           submissions, drafts, decision, self.round_number))


def _checkpoint_evidence(checkpoint):
    from ...notebook.evidence import EvidenceRecord

    try:
        pack = deepcopy(checkpoint["evidence"])
        evidence = DataEvidencePackV1(pack["source_id"], tuple(EvidenceRecord(**r) for r in pack["records"]),
                                      tuple(pack["pack_omissions"]))
        if evidence.to_dict() == pack:
            return evidence
    except (KeyError, TypeError, ValueError, OverflowError) as exc:
        raise NotebookPlanningContractError("invalid planning evidence") from exc
    raise NotebookPlanningContractError("planning evidence changed")


def restore_planning_phase(planner, context, checkpoint):
    evidence = _checkpoint_evidence(checkpoint)
    phase = planner.create_phase(context=context, initial_evidence=evidence, episode_id=checkpoint.get("episode_id"))
    phase._restore(checkpoint, phase.evidence)
    return phase

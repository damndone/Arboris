"""Finishing a turn: proposals, completion re-checks, numeric repair and draft withdrawal."""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Mapping
from typing import Any

from .. import method_check, numeric_grounding
from ..turn_messages import detect_language, matches_language, proposal_summary


class FinishMixin:
    """Part of AgentCore; see agent/core.py."""

    def _prepare_completion_candidate(self, payload, *, model_text):
        from ..completion import enforce_request_scope, partial_notice
        from ..completion_status import applies_to_request, decide, model_marker_evidence, report_only

        if self.completion_check is None:
            return
        question = getattr(self, "_user_text", None)
        language = detect_language(question)
        check = payload.get("completion_check")
        if check is None and (payload.get("stop_reason") != "stop" or payload.get("error")):
            payload["analysis_completion"] = model_marker_evidence(model_text)
            decide(payload, language)
            return
        if check is None:
            check = enforce_request_scope(self.completion_check(), question)
            payload["completion_check"] = check
            if not payload["content"].strip() and check.get("status") == "partial" and check.get("analysis_request_sha256"):
                payload["content"] = partial_notice(check, language)
        if (not self.completion_reports_enabled and "bound_by_workbench" not in check
                and "analysis_request_sha256" not in check):
            payload["analysis_completion"] = {**model_marker_evidence(model_text),
                                              "status": "model_evidence_only", "server_marker": False}
            return
        if (check.get("status") == "requirements_met" and not check.get("missing")
                and (answer := check.get("approved_result_answer")) and payload.get("stop_reason") == "stop" and not any(
                payload.get(key) for key in ("error", "tool_calls", "numeric_check", "method_check"))):
            generated = set(answer.split("\n\n"))
            narrative = [part for part in payload["content"].strip().split("\n\n") if part and part not in generated]
            payload["content"] = answer if check.get("fit_report_request_sha256") else "\n\n".join([answer, *narrative])
        current = applies_to_request(check, question)
        if current and payload.get("stop_reason") == "stop" and check.get("method_choices"):
            from ...analysis_ledger import record_method_choice_once
            for choice in check["method_choices"]:
                record_method_choice_once(self.repository.root.parent, session_id=self.session_id, choice=choice,
                                          request_sha256=check["analysis_request_sha256"][0])
        payload["analysis_completion"] = model_marker_evidence(model_text)
        decide(payload, language, current_request=current,
               await_review=self.research_review_context is not None and self.research_review_mode() == "auto")
        if (current and payload.get("stop_reason") == "stop" and not payload.get("error")
                and self.completion_reports_enabled and report_only(check) and not payload.get("numeric_check")
                and not payload.get("method_check") and not self._abort_requested):
            payload["completion_report_pending"] = True

    def _finish_proposal_ready(self, content: str, command_id: str | None, *, analysis_completion=None, plan_summary=None) -> str:
        # A proposal is already persisted, reviewable, and gated by
        # explicit user confirmation. Requiring a further provider
        # completion turn can only waste budget and turn a usable
        # proposal into a misleading max-steps failure.
        # The model's pre-tool narration is often in another
        # language than the question; the reply the user reads is
        # written from the persisted proposal instead.
        language = detect_language(getattr(self, "_user_text", None))
        summary = plan_summary or (
            proposal_summary(self._ready_proposal, language)
            if self._ready_proposal is not None
            else ""
        )
        if summary or not content:
            narration = content if matches_language(content, language) else ""
            if self.completion_check is not None:
                from ..completion import qualify_completion_claims
                narration = qualify_completion_claims(narration,
                    "等待审批" if language == "zh" else "awaiting confirmation")
            if narration and numeric_grounding.check(
                narration, self.context_builder.build(self.session_id).messages
            ):
                # The proposal summary is written from the proposal
                # itself; narration with an unsupported number is dropped.
                narration = ""
            content = "\n\n".join(
                part for part in (narration, summary) if part
            ) or "proposal is ready for confirmation"
            summary_writer = self.repository.append_once if self.turn_journal else self.repository.append
            summary_entry = summary_writer(
                self.session_id,
                "message",
                {
                    "role": "assistant",
                    "content": content,
                    "stop_reason": "proposal_ready",
                    "command_id": command_id,
                    **({"analysis_completion": analysis_completion} if analysis_completion else {}),
                },
                **({"key": command_id, "stage": f"proposal_summary:{self._steps_used}"}
                   if self.turn_journal else {}),
            )
            self.events.emit(
                self.session_id,
                "message_end",
                {
                    "entry_id": summary_entry.entry_id,
                    "content": content,
                    "stop_reason": "proposal_ready",
                    "error": None,
                },
                command_id=command_id,
            )
        self.events.emit(
            self.session_id,
            "agent_end",
            {"stop_reason": "proposal_ready"},
            command_id=command_id,
        )
        self._active_turn_started = False
        return content

    def _recheck_completion(self, payload, entry):
        """An interrupted publication must not reuse an obsolete evidence check."""
        if self.completion_check is None:
            return payload, entry
        from ..completion import publication, partial_notice, enforce_request_scope
        from ..completion_status import candidate_content, decide, same_delivery_request

        question = getattr(self, "_user_text", None)
        result = enforce_request_scope(self.completion_check(), question)
        previous = payload.get("completion_check") or {}
        state = payload.get("analysis_completion")
        if state and state.get("status") == "model_evidence_only":
            state = None
        current_request = state is not None and same_delivery_request(previous, result, question)
        unchanged = result == previous
        if unchanged and (state is None or current_request
                          or (state.get("status") in {"question", "out_of_scope"} and not state.get("server_marker")
                              and not payload.get("completion_report_pending") and not payload.get("review_pending"))):
            return payload, entry
        language = detect_language(question)
        original = candidate_content(payload)
        evidence_changed = previous.get("verified_manifest_sha256") != result.get("verified_manifest_sha256")
        recheck_partial = result.get("status") == "partial" and (
            previous.get("status") == "requirements_met" or evidence_changed)
        if (previous.get("status") == "partial" and result.get("status") == "requirements_met"
                and result.get("approved_result_answer")):
            content = result["approved_result_answer"]
        elif unchanged or (state is not None and not current_request and not recheck_partial):
            content = original
        elif previous.get("status") == "partial":
            if result["status"] == "partial":
                # Preserve the explanatory draft only while its checked products
                # are unchanged. Changed source/results need a fresh report, not
                # a replay of findings grounded in an older evidence snapshot.
                content = (publication(original, result, language,
                                       request_text=getattr(self, "_user_text", ""))
                           if result.get("verified_manifest_sha256") == previous.get("verified_manifest_sha256")
                           else partial_notice(result, language))
            elif language == "zh":
                content = "交付证据现已核验齐全。方法适用性、推断有效性和报告结论仍需分别审查。"
            else:
                content = ("Required delivery evidence is now verified. Method suitability, inference validity "
                           "and report conclusions still require separate review.")
        else:
            content = publication(original, result, language,
                                  request_text=getattr(self, "_user_text", ""))
        if (result.get("status") == "partial" and any(previous.get(key) and previous[key] != result.get(key)
                for key in ("interim_report", "effect_fit_candidates", "selected_question_report"))):
            content = partial_notice(result, language)
        if (previous.get("approved_result_answer") and original.startswith(previous["approved_result_answer"])
                and (evidence_changed or previous["approved_result_answer"] != result.get("approved_result_answer"))):
            content = result.get("approved_result_answer") or (
                "请重新核对当前结果后再引用先前答复。" if language == "zh" else
                "Recheck the current results before citing the earlier answer.")
        reviewed = {**payload, "content": content, "completion_check": result}
        if state is not None:
            from ..research_review import publication_blocked
            decide(reviewed, language, current_request=current_request,
                   await_review=bool(reviewed.get("review_pending")),
                   review_blocked=publication_blocked(reviewed.get("research_review")))
            if not current_request:
                reviewed.pop("review_pending", None)
                reviewed.pop("completion_report_pending", None)
        if (current_request and previous.get("status") == "requirements_met"
                and result.get("status") == "requirements_met"
                and previous.get("verified_manifest_sha256") != result.get("verified_manifest_sha256")):
            reviewed["content"] = ("交付证据已改变。请根据当前报告重新核对先前答复。" if language == "zh"
                                   else "The delivery evidence changed. The earlier answer needs a fresh check against the current report.")
            reviewed.pop("review_pending", None)
            decide(reviewed, language, review_blocked=True)
        if reviewed != payload:
            digest = hashlib.sha256(json.dumps(reviewed, sort_keys=True).encode()).hexdigest()
            entry = self.repository.append_once(self.session_id, "analysis_candidate" if reviewed.get("review_pending") else "message", reviewed,
                key=self._active_command_id, stage="completion_recheck:" + digest)
        return reviewed, entry

    async def _finish_assistant(self, payload, entry, *, request_id, context_fingerprint, tool_context,
                                completion_checked=False):
        command_id = self._active_command_id
        if payload.get("completion_report_pending"):
            from ..completion_status import applies_to_request
            if applies_to_request(payload.get("completion_check") or {}, getattr(self, "_user_text", None)):
                from ..completion_report import advance_report
                return await advance_report(self, payload, entry, request_id=request_id,
                    context_fingerprint=context_fingerprint, tool_context=tool_context)
        if not completion_checked and payload["stop_reason"] == "stop" and not payload.get("tool_calls"):
            payload, entry = self._recheck_completion(payload, entry)
        from ..completion_operation import advance
        recovered = await advance(self, payload, entry, request_id=request_id,
                                  context_fingerprint=context_fingerprint, tool_context=tool_context)
        if recovered is not None:
            return recovered
        from ..recovery import prepare_completion_recovery, continue_completion_recovery
        from ..completion_status import report_only
        unbound_report = (self.completion_reports_enabled and report_only(payload.get("completion_check") or {})
                          and (payload.get("analysis_completion") or {}).get("status") == "out_of_scope")
        if (not unbound_report and not payload.get("completion_operation_attempted") and not payload.get("completion_report_attempted")
                and prepare_completion_recovery(self, payload, entry)):
            return await continue_completion_recovery(self, payload, entry, request_id=request_id,
                context_fingerprint=context_fingerprint, tool_context=tool_context)
        if payload.get("review_pending"):
            from ..research_review import start_review
            return await start_review(self, payload, entry, request_id=request_id,
                context_fingerprint=context_fingerprint, tool_context=tool_context)
        if payload.get("review_revision"):
            from ..research_review import continue_after_review
            return await continue_after_review(self, payload, entry, command_id=command_id,
                context_fingerprint=context_fingerprint, tool_context=tool_context)
        from ..completion_saved_report import published_report
        report = published_report(payload)
        content, finish_reason = payload["content"], payload["stop_reason"]
        error = payload.get("error")
        tool_calls = {str(call.get("tool_call_id", "")): call for call in payload.get("tool_calls", [])}
        if finish_reason == "aborted":
            self.events.emit(
                self.session_id,
                "aborted",
                {"request_id": request_id},
                command_id=command_id,
            )
        elif finish_reason == "error":
            self.events.emit(
                self.session_id,
                "error",
                {"request_id": request_id, "error": error},
                command_id=command_id,
            )
        self.events.emit(
            self.session_id,
            "message_end",
            {
                "entry_id": entry.entry_id,
                "content": content,
                "stop_reason": finish_reason,
                "error": error,
                **({"saved_report": report} if report else {}),
            },
            command_id=command_id,
        )
        if finish_reason == "aborted":
            self._final_status = "cancelled"
        elif finish_reason == "error":
            self._final_status = "failed"
        self._active_request_id = None
        self._active_message_started = False
        if finish_reason == "tool_calls" and tool_calls:
            if self.tool_runtime is None:
                error = "tool_runtime_unavailable"
            else:
                from ..tool_batches import partition, run_reads, run_single
                confirmation_ready = False
                plan_summary = None
                recovery_stopped = False
                prepared = {}
                calls = list(tool_calls.values())
                groups = {id(group[0]): group for group in partition(self, calls) if len(group) > 1}
                for tool_call in calls:
                    tool_id = str(tool_call.get("tool_id", ""))
                    batch = groups.get(id(tool_call))
                    if batch is not None and not recovery_stopped:
                        task = asyncio.create_task(run_reads(self, batch, tool_context=tool_context))
                        self._active_tool_task = task
                        try:
                            prepared.update(await task)
                        finally:
                            if self._active_tool_task is task:
                                self._active_tool_task = None
                    result, recovery = (prepared.pop(tool_call["tool_call_id"]) if tool_call["tool_call_id"] in prepared else
                        await run_single(self, tool_call, tool_context=tool_context, skip=recovery_stopped))
                    recovery_stopped = recovery_stopped or bool(recovery and recovery["exhausted"])
                    if not result.ok and result.error in {
                        "agent_aborted",
                        "agent_timeout",
                        "tool_runtime_error",
                    }:
                        return self._persist_terminal_error(result.error)
                    if self._abort_requested:
                        return self._persist_terminal_error(
                            "agent_timeout" if self._timeout_requested else "agent_aborted"
                        )
                    fingerprint = self._tool_call_fingerprint(tool_call)
                    if fingerprint == self._last_tool_call_fingerprint:
                        self._consecutive_identical_tool_calls += 1
                    else:
                        self._last_tool_call_fingerprint = fingerprint
                        self._consecutive_identical_tool_calls = 1
                    if (
                        self._consecutive_identical_tool_calls
                        >= self._budget.max_consecutive_identical_tool_calls
                    ):
                        self.events.emit(
                            self.session_id,
                            "loop_guard",
                            {
                                "tool_id": tool_id,
                                "repetition_count": self._consecutive_identical_tool_calls,
                                "reason": "identical_tool_call",
                            },
                            command_id=command_id,
                        )
                        return self._persist_terminal_error(
                            "repeated_tool_call_limit"
                        )
                    self._tools_used.append(result.tool_id)
                    if not result.ok:
                        details = result.error_details or []
                        first = details[0] if details and isinstance(details[0], Mapping) else {}
                        self._last_tool_failure = str(first.get("message") or result.error or "")[:300]
                    if self._is_confirmation_ready(result):
                        if result.tool_id == "update_plan" and result.output.get("follow_up"):
                            from ..plan_followup import review_summary
                            plan_summary = review_summary(result.output["follow_up"], result.output["plan"],
                                                          detect_language(self._user_text))
                        if result.tool_id == "update_plan" and result.output.get("uncovered_requested_outputs"):
                            from ..requested_fit_outputs import review_gaps
                            warning = review_gaps(result.output["uncovered_requested_outputs"], detect_language(self._user_text))
                            plan_summary = (plan_summary + "\n" if plan_summary else "") + warning
                        proposal = result.output.get("proposal")
                        if isinstance(proposal, Mapping):
                            self._ready_proposal = proposal
                    confirmation_ready = confirmation_ready or self._is_confirmation_ready(result)
                if any(call.get("tool_id") == "delegate_plan_step" for call in calls):
                    from ..delegation import CHILD_CALLS, charge_key
                    spent = self.repository.count_on_branch(self.session_id, entry_type="delegated_allowance",
                                                            key=charge_key(command_id, self._steps_used))
                    self._steps_used += CHILD_CALLS * spent
                if recovery_stopped:
                    return self._persist_terminal_error("analysis_recovery_limit")
                self.events.emit(
                    self.session_id,
                    "turn_end",
                    {
                        "stop_reason": (
                            "proposal_ready" if confirmation_ready else "tool_calls"
                        )
                    },
                    command_id=command_id,
                )
                self.events.emit(
                    self.session_id,
                    "save_point",
                    {"entry_id": entry.entry_id, "context_fingerprint": context_fingerprint},
                    command_id=command_id,
                )
                if confirmation_ready:
                    return self._finish_proposal_ready(content, command_id, plan_summary=plan_summary)
                self._active_turn_started = False
                if self._steer_queue:
                    # The person steered while tools ran: their words go in now,
                    # at this tool boundary, before the next model call (v1.9.1).
                    steer_text = self._steer_queue.popleft()
                    self.events.emit(
                        self.session_id,
                        "queue_update",
                        {"queue": "steer", "applied": True, "content": steer_text},
                        command_id=command_id,
                    )
                    return await self._run_turn(steer_text, append_user=True, tool_context=tool_context)
                return await self._run_turn(
                    None,
                    append_user=False,
                    tool_context=tool_context,
                )
        self.events.emit(
            self.session_id,
            "turn_end",
            {"stop_reason": finish_reason},
            command_id=command_id,
        )
        self.events.emit(
            self.session_id,
            "save_point",
            {"entry_id": entry.entry_id, "context_fingerprint": context_fingerprint},
            command_id=command_id,
        )
        self.events.emit(
            self.session_id,
            "agent_end",
            {"stop_reason": finish_reason},
            command_id=command_id,
        )
        self._active_turn_started = False
        # Headless callers need the same explicit truncation explanation that
        # was persisted and emitted to the UI; failed status remains separate.
        return content if finish_reason == "stop" or error == "provider_output_limit" else ""

    def _has_step_left(self) -> bool:
        return self._budget.max_steps is None or self._steps_used < self._budget.max_steps

    def _final_numeric_content(self, content, findings, *, evidence, language, from_image, command_id):
        from ..completion_iv_claims import corrected_first_stage

        if not from_image and self._numeric_repairs_left == 0:
            replacement = corrected_first_stage(content, evidence, language)
            if replacement is not None:
                self.repository.append_once(self.session_id, "custom_message", {
                    "message_type": "withdrawn_iv_diagnostic", "audience": "audit",
                    "command_id": command_id, "content": content,
                    "findings": [finding.to_dict() for finding in findings],
                }, key=command_id, stage=f"iv_diagnostic:{self._steps_used}")
                content, unavailable = replacement
                findings = numeric_grounding.check(content, evidence)
                if unavailable:
                    label = "第一阶段诊断未核实" if language == "zh" else "Unverified first-stage diagnostic"
                    marker = numeric_grounding.Finding(label)
                    if not findings:
                        return content, (marker,)
                    findings = (*findings, marker)
        if findings:
            content += "\n\n" + numeric_grounding.unverified_note(findings, language, image=from_image)
        return content, findings

    async def _withdraw_draft(
        self,
        content: str,
        findings: tuple[numeric_grounding.Finding, ...],
        *,
        command_id: str,
        context: Any,
        tool_context: dict[str, Any] | None,
    ) -> str:
        """Keep a reply whose numbers match no result from reaching the user as
        an answer: record it as a withdrawn draft, tell the model which numbers
        failed and their closest real values, and ask for the answer again."""

        self._numeric_repairs_left -= 1
        repair = {"content": content, "unverified": [finding.to_dict() for finding in findings],
                  "correction": numeric_grounding.correction_message(findings),
                  "context_fingerprint": context.fingerprint}
        if self.turn_journal:
            self.turn_journal.save(self, "repair", repair=repair)
        return await self._finish_numeric_repair(repair, command_id=command_id, tool_context=tool_context)

    def _method_repairs_used(self, command_id) -> int:
        return sum(1 for entry in self.repository.get_branch(self.session_id)
                   if entry.entry_type == "custom_message" and entry.payload.get("message_type") == method_check.MESSAGE_NAME
                   and (entry.payload.get("metadata") or {}).get("command_id") == command_id)

    async def _withdraw_for_method(self, content, evidence, *, command_id, context, tool_context) -> str:
        """Keep a reply whose estimate rests only on a fit whose family does not serve the
        outcome from reaching the person; tell the model which families serve it and how to refit."""
        denied = getattr(self, "operation_denied", None)
        repair = {"kind": method_check.MESSAGE_NAME, "content": content, "evidence": dict(evidence),
                  "correction": method_check.correction_message(
                      evidence, new_specification_denied=bool(denied and denied("model.genesis"))),
                  "context_fingerprint": context.fingerprint}
        if self.turn_journal:
            self.turn_journal.save(self, "repair", repair=repair)
        return await self._finish_numeric_repair(repair, command_id=command_id, tool_context=tool_context)

    async def _finish_numeric_repair(self, repair, *, command_id, tool_context):
        content = repair["content"]
        method = repair.get("kind") == method_check.MESSAGE_NAME
        name = method_check.MESSAGE_NAME if method else "numeric_check"
        record = {"unserved": repair["evidence"]} if method else {"unverified": repair["unverified"]}
        writer = self.repository.append_once if self.turn_journal else self.repository.append
        entry = writer(
            self.session_id,
            "message",
            {
                "role": "assistant",
                "content": content,
                "stop_reason": "revised",
                "command_id": command_id,
                name: record,
            },
            **({"key": command_id, "stage": f"withdrawn:{self._steps_used}"} if self.turn_journal else {}),
        )
        self.events.emit(
            self.session_id,
            "message_end",
            {"entry_id": entry.entry_id, "content": content, "stop_reason": "revised", "error": None},
            command_id=command_id,
        )
        writer(
            self.session_id,
            "custom_message",
            {
                "message_type": name,
                "audience": "model",
                "model_role": "user",
                "name": method_check.MESSAGE_NAME if method else numeric_grounding.CHECK_MESSAGE_NAME,
                "content": repair["correction"],
                "metadata": {**record, **({"command_id": command_id} if method else {})},
            },
            **({"key": command_id, "stage": f"{name}_correction:{self._steps_used}" if method
                else f"numeric_correction:{self._steps_used}"} if self.turn_journal else {}),
        )
        self.events.emit(
            self.session_id,
            name,
            {"entry_id": entry.entry_id, **record},
            command_id=command_id,
        )
        self.events.emit(self.session_id, "turn_end", {"stop_reason": "revised"}, command_id=command_id)
        self.events.emit(
            self.session_id,
            "save_point",
            {"entry_id": entry.entry_id, "context_fingerprint": repair["context_fingerprint"]},
            command_id=command_id,
        )
        self._active_request_id = None
        self._active_message_started = False
        self._active_turn_started = False
        if self.turn_journal:
            self.turn_journal.save(self, "ready")
        return await self._run_turn(None, append_user=False, tool_context=tool_context)

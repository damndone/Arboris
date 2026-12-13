"""One model turn: request, stream, tool calls and the loop guard."""

from __future__ import annotations

import asyncio
import json
from contextlib import aclosing
from dataclasses import replace
from typing import Any
from uuid import uuid4

from .. import (causal_choice_check, convention_check, convention_field_check, method_check, numeric_grounding,
                period_check, proportion_check)
from ..model import GeminiToolRequest, LLMRequestBudgetExceeded, ModelRequest, ModelStreamEvent, tool_continuation_scope
from ..prefetch_design import PREFETCH_NAMES, PROFILE_TOOLS, correction_evidence, observe_design_delivery
from ..request_details import DETAIL_TOOL, request_messages, requested_details
from ..phases import PhaseStep
from ..turn_messages import detect_language, interrupted_reply_note, provider_failure_message


class TurnLoopMixin:
    """Part of AgentCore; see agent/core.py."""

    def _initial_plan_context_recorded(self, command_id: str) -> bool:
        recorded = self.repository.get_branch(self.session_id, payload_entry_types=frozenset({"custom_message"}))
        return any(entry.idempotency and entry.idempotency["key"] == command_id
                   and entry.idempotency["stage"] == "initial_plan_context" for entry in recorded)

    def _initial_plan_tool(self, command_id: str, text: str | None):
        if self.initial_plan_context is None or self._steps_used >= 2:
            return None
        tool = next((tool for tool in self.tools if tool.get("tool_id") == "update_plan"), None)
        if tool is None:
            return None
        if self._initial_plan_context_recorded(command_id):
            return tool
        if self._steps_used or not text:
            return None
        content = self.initial_plan_context(text)
        if content is None:
            return None
        self.repository.append_once(self.session_id, "custom_message", {
            "message_type": "agent_initial_plan_context", "audience": "model",
            "name": "workbench_initial_plan", "content": content,
        }, key=command_id, stage="initial_plan_context")
        return tool

    async def _ordinary_request(self, context, normal_tools, *, detail_view, can_read_prefetch,
                                fit_contract, command_id, continuation, plan):
        expanded, full_protocol = set(), False
        if detail_view:
            expanded, selected, full_protocol = requested_details(context.messages)
            offered = {tool["tool_id"] for tool in normal_tools}
            agent_tools = {tool["tool_id"] for tool in self.tools} | offered
            normal_messages = request_messages(context, self.repository, self.session_id, agent_tools, selected)
        else:
            from ..context import project_published_contracts

            context = project_published_contracts(context, normal_tools)
            normal_messages = context.messages
        if not can_read_prefetch:
            normal_messages = [m for m in normal_messages if m.get("role") != "system"
                               or m.get("name") not in PREFETCH_NAMES]
        two_period_target = getattr(self, "two_period_contract_target", None)
        if (two_period_target and detail_view
                and any(m.get("name") == "workbench_data_prefetch" and
                        '"two_group_two_period_did"' in m.get("content", "") for m in normal_messages)):
            from ..prefetch_design import delivered_design_advice, focused_fit_recovery
            from ..request_projection import continues_two_period_fit, first_fit_contract

            initial_packet = normal_messages[-1].get("name") == "workbench_data_prefetch"
            target = two_period_target(command_id, offered)
            prior_ref = None
            if target and not initial_packet and (
                    continues_two_period_fit(normal_messages, normal_tools, target)
                    or (normal_messages[-1].get("name") == "workbench_completion_recovery"
                        and focused_fit_recovery(self.repository, self.session_id, command_id, self._user_text))):
                receipt = delivered_design_advice(self.repository, self.session_id, source=target)
                prior_ref = (receipt or {}).get("fit_ref")
            if target and (initial_packet or prior_ref):
                contract = await first_fit_contract(self.tool_runtime, normal_tools, self.session_id, target,
                                                    playbook="two_group_two_period", command_id=command_id)
                if (contract and two_period_target(command_id, {tool["tool_id"] for tool in self.tools}) == target
                        and (initial_packet or json.loads(contract["content"])["observations"]["fit_ref"] == prior_ref)):
                    fit_contract = contract
        if detail_view and self._steps_used == 0 and "delegate_plan_step" in offered:
            from ..request_projection import approved_research_step_addresses
            addresses = approved_research_step_addresses(plan)
            if addresses:
                normal_messages = [*normal_messages[:-1], addresses, *normal_messages[-1:]]
        if fit_contract is not None:
            normal_messages = [*normal_messages, fit_contract]
        request_type = GeminiToolRequest if continuation is not None else ModelRequest
        return context, request_type(messages=normal_messages, tools=normal_tools,
            expanded_tool_schemas=frozenset(expanded), full_workflow_protocol=full_protocol,
            **({"continuation": continuation} if continuation is not None else {}))

    async def _run_turn(
        self,
        text: str | None,
        *,
        append_user: bool,
        tool_context: dict[str, Any] | None = None,
    ) -> str:
        with tool_continuation_scope(self.adapter, owner=self, repository=self.repository, session=self.session_id,
                                     command=self._active_command_id, ordinary=self._core_phase is None) as continuation:
            return await self._run_turn_step(text, append_user=append_user, tool_context=tool_context,
                                             continuation=continuation)

    async def _run_turn_step(self, text, *, append_user, tool_context, continuation) -> str:
        repair = getattr(self, "_resume_repair", None)
        if repair is not None:
            self._resume_repair = None
            return await self._finish_numeric_repair(repair["repair"],
                command_id=self._active_command_id, tool_context=tool_context)
        recovery = getattr(self, "_resume_assistant", None)
        if recovery is not None:
            self._resume_assistant = None
            entry = self.turn_journal.assistant_message(recovery["assistant"], self._steps_used)
            return await self._finish_assistant(recovery["assistant"], entry,
                request_id=recovery["request_id"], context_fingerprint=recovery["context_fingerprint"],
                tool_context=tool_context)
        command_id = self._active_command_id or uuid4().hex
        self.events.emit(
            self.session_id,
            "agent_start",
            {"phase": "turn", "command_id": command_id},
            command_id=command_id,
        )
        self.events.emit(
            self.session_id,
            "turn_start",
            {"append_user": append_user},
            command_id=command_id,
        )
        self._active_turn_started = True
        if append_user:
            if text is None:
                raise ValueError("prompt text is required")
            if self.turn_journal:
                self.turn_journal.append_user(self, text)
            else:
                self.repository.append(
                    self.session_id, "message",
                    {"role": "user", "content": text, "command_id": command_id},
                )

        active_phase = self._core_phase
        available = {tool.get("tool_id") for tool in self.tools}
        can_read_prefetch = {"inspect_data_schema", "inspect_node_context"} <= available
        initial_plan_tool = self._initial_plan_tool(command_id, text) if active_phase is None and can_read_prefetch else None
        prefetch = getattr(self, "first_turn_prefetch", None)
        fit_contract = None
        if (prefetch is not None and active_phase is None and initial_plan_tool is None and append_user
                and text and self._steps_used == 0 and can_read_prefetch):
            content = prefetch(text)
            if content is not None:
                packet = json.loads(content)
                facts = packet["context"]["observations"]
                source = facts["source"]
                fit_target = facts.pop("fit_contract_target", None)
                fit_denied = facts.pop("fit_contract_denied", False)
                signature = facts.pop("inspect_profile_source", None)
                if fit_target or fit_denied or signature:
                    content = json.dumps(packet, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
                    if (signature and PROFILE_TOOLS <= available and self.tool_runtime is not None
                            and not getattr(self, "_proposals_closed", False)):
                        from ..request_projection import first_profile_address
                        fit_contract = await first_profile_address(
                            self.tool_runtime, self.repository.root.parent, self.session_id, source, signature)
                    elif (fit_target or fit_denied) and {"inspect_operation_contract", "run_operation"} <= available:
                        from ..request_projection import first_fit_contract
                        fit_contract = await first_fit_contract(
                            self.tool_runtime, self.tools, self.session_id, fit_target, denied=fit_denied)
                self.repository.append_once(self.session_id, "custom_message", {
                    "message_type": "agent_data_prefetch", "audience": "model",
                    "name": "workbench_data_prefetch", "content": content,
                    "metadata": {"source_run_id": source["run_id"],
                                 **({"request_command": command_id} if facts.get("method_request_scope") else {})},
                }, key=command_id, stage="first_turn_prefetch")
        if not append_user and active_phase is None and self._steps_used == 0 and can_read_prefetch:
            refit = getattr(self, "_probability_prefetch", None)
            if refit:
                packet = json.loads(refit[1])
                facts = packet["context"]["observations"]
                if facts.get("refit_read_scope") and facts.get("probability_change"):
                    packet["context"]["observations"] = {k: facts[k] for k in (
                        "schema", "content_role", "source", "model", "refit_read_scope", "probability_change")}
                    self.repository.append_once(self.session_id, "custom_message", {
                        "message_type": "agent_refit_prefetch", "audience": "model", "name": "workbench_data_prefetch",
                        "content": json.dumps(packet, ensure_ascii=False, separators=(",", ":"), sort_keys=True),
                        "metadata": {"source_run_id": facts["source"]["run_id"]},
                    }, key=command_id, stage="refit_prefetch")
        detail_view = active_phase is None and initial_plan_tool is None and DETAIL_TOOL in available
        build_options = {"chronological_state": True} if detail_view else {}
        progressive_ask = (self.progressive and detail_view and self.initial_plan_context is None
                           and not getattr(self, "_proposals_closed", False) and self.research_review_mode() == "ask")
        if progressive_ask and self._steps_used == 1:
            build_options["review_command_id"] = command_id
        context = self.context_builder.build(self.session_id, **build_options)
        from ..research_review import requested as review_requested
        if append_user and active_phase is None and self.research_review_context is not None and review_requested(text):
            from ..research_review import requested_review
            return await requested_review(self, context=context, command_id=command_id, tool_context=tool_context)
        self._active_context_fingerprint = context.fingerprint
        try:
            phase_request = active_phase.request(self._phase_messages) if active_phase is not None else None
        except Exception:
            self._final_status = "failed"
            self._phase_checkpoint(active_phase, "failed")
            raise
        if isinstance(phase_request, PhaseStep):
            if self.turn_journal:
                self.turn_journal.save(self, "phase_applied", phase_step={
                    "next":phase_request.next, "append_messages":list(phase_request.append_messages),
                    "public_result":dict(phase_request.public_result)})
            return await self._apply_phase_step(active_phase, phase_request,
                episode_id=active_phase.episode_id, tool_context=tool_context)
        if (
            self._budget.max_steps is not None
            and self._steps_used >= self._budget.max_steps
        ):
            if active_phase is not None:
                self._final_status = "failed"
                self._phase_checkpoint(active_phase, "failed")
                raise active_phase.failure("budget")
            return self._persist_terminal_error("max_steps_exceeded")
        if phase_request is not None and not self._phase_messages:
            self._phase_messages = [dict(message) for message in phase_request.messages]
            for message in self._phase_messages:
                self.repository.append(self.session_id, "phase_message", {
                    "episode_id": active_phase.episode_id, "message": message,
                })
        normal_tools = ([] if getattr(self, "_proposals_closed", False) else
                        ([initial_plan_tool] if initial_plan_tool is not None else self.tools))
        discovery = False

        async def prepare(snapshot):
            nonlocal discovery
            plan = None
            if detail_view and normal_tools and (progressive_ask or not self._steps_used and "delegate_plan_step" in available):
                from ..plans import PlanStore
                plan = PlanStore(self.repository.root).current(self.session_id)
            current, ordinary = await self._ordinary_request(snapshot, normal_tools, detail_view=detail_view,
                can_read_prefetch=can_read_prefetch, fit_contract=fit_contract, command_id=command_id,
                continuation=continuation, plan=plan)
            if progressive_ask and normal_tools:
                from ..progressive import discovery_request, plan_forms

                lookup = getattr(self, "confirmed_term_evidence", None)
                restored = None
                if (lookup and self._steps_used == 0 and not snapshot.continuing_completed_result
                        and len(snapshot.confirmed_fits) == 1
                        and not ordinary.full_workflow_protocol and not ordinary.expanded_tool_schemas
                        and any(t["tool_id"] == "inspect_project_model_coefficients" for t in normal_tools)):
                    restored = await asyncio.to_thread(lookup, ordinary.messages)
                    if restored:
                        ordinary = replace(ordinary, messages=restored)
                scoped, discovery = discovery_request(ordinary, self._steps_used, plan=plan, verified_followup=bool(restored),
                                                       recovery_followup=snapshot.recovery_followup,
                                                       completed_result=snapshot.continuing_completed_result,
                                                       inline_results=snapshot.inline_results)
                return current, plan_forms(scoped, plan)
            return current, ordinary

        if phase_request is None:
            snapshot = context
            context, request = await prepare(snapshot)
            if self.compaction_policy is not None and initial_plan_tool is None:
                tokens = self.request_input_tokens(request, snapshot.messages)
                if self.compaction_policy.should_compact(tokens):
                    async def rebuild():
                        nonlocal context, request
                        current = self.context_builder.build(self.session_id, **build_options)
                        context, request = await prepare(current)
                        return self.request_input_tokens(request, current.messages)

                    await self.compact("auto", tokens_before=tokens, command_id=command_id, measure_after=rebuild)
        else:
            request = ModelRequest(messages=phase_request.messages, tools=phase_request.tools,
                                   response_schema=phase_request.response_schema)
        self._active_context_fingerprint = context.fingerprint
        wait_s = self._provider_request_wait_s(phase_request.provider_timeout_s if phase_request is not None else None)
        provider_step = self._steps_used + 1
        request_started = False
        request_started_at = None

        def check_request_budget():
            try:
                self._check_provider_request_budget(wait_s)
            except LLMRequestBudgetExceeded as exc:
                exc.request_started = request_started
                raise

        check_request_budget()

        def on_request_start():
            nonlocal request_started, request_started_at
            if not request_started:
                request_started_at = self._turn_budget_elapsed()
                self._steps_used += 1
                if self.turn_journal:
                    self.turn_journal.save(self, "provider", **({"request_budget": {
                        "required_s": wait_s, "timeout_s": self._budget.timeout_s,
                    }} if wait_s else {}))
                request_started = True

        model_config = phase_request.model_config if phase_request is not None else {}
        named_choice = getattr(self.adapter, "supports_named_tool_choice", None)
        if initial_plan_tool is not None and callable(named_choice) and named_choice():
            model_config = {"tool_choice": {"type": "function", "function": {"name": "update_plan"}}}
        request = replace(request,
            model_config=model_config,
            abort_event=self._new_abort_event(),
            turn_key=command_id,
            check_request_budget=check_request_budget,
            on_request_start=on_request_start,
        )
        self._active_request_id = request.request_id
        # Local/scripted adapters have no HTTP boundary. The actual HTTP adapter
        # checkpoints only after pacing, immediately before reservation/send.
        if not getattr(self.adapter, "defer_request_start", False):
            on_request_start()
        self.events.emit(
            self.session_id,
            "message_start",
            {"role": "assistant", "request_id": request.request_id},
            command_id=command_id,
        )
        self._active_message_started = True
        chunks: list[str] = []
        output_started = False
        reasoning: ModelStreamEvent | None = None
        tool_calls: dict[str, dict[str, Any]] = {}
        finish_reason = "stop"
        error: str | None = None
        phase_events = []
        phase_error = None
        if active_phase is not None:
            self._phase_checkpoint(active_phase, "running")
        try:
            async with (
                observe_design_delivery(self.repository, self.session_id, request.request_id,
                                        enabled=prefetch is not None and phase_request is None),
                aclosing(self._provider_events(
                    request, timeout_s=phase_request.provider_timeout_s if phase_request is not None else None,
                    provider_step=provider_step,
                )) as stream,
            ):
                async for event in stream:
                    if active_phase is not None:
                        phase_events.append(event)
                    if self._abort_requested:
                        finish_reason = "aborted"
                        break
                    if (not output_started and event.type in {"text_delta", "activity"}
                            and (event.type == "activity" or event.delta.strip())):
                        output_started = True
                        if self.completion_check is not None or event.type == "activity":
                            self.events.emit(self.session_id, "message_progress", {
                                "request_id": request.request_id, "stage": "receiving",
                                "validation_pending": self.completion_check is not None,
                            }, command_id=command_id)
                    if event.type == "text_delta":
                        chunks.append(event.delta)
                        if self.completion_check is None:
                            self.events.emit(
                                self.session_id, "message_update",
                                {"delta": event.delta, "request_id": request.request_id},
                                command_id=command_id,
                            )
                    elif event.type in {"tool_call_start", "tool_call_delta"}:
                        if event.tool_call is not None:
                            call = dict(event.tool_call)
                            call_id = str(call.get("tool_call_id", uuid4().hex))
                            current = tool_calls.setdefault(call_id, {})
                            current.update(call)
                    elif event.type == "reasoning":
                        reasoning = event  # private: kept for the provider, never emitted
                    elif event.type == "done":
                        finish_reason = event.finish_reason or "stop"
                        if active_phase is None:
                            break
                    elif event.type == "retry":
                        # Recorded so a flaky provider is visible, not only survived.
                        self.events.emit(
                            self.session_id,
                            "provider_retry",
                            {"request_id": request.request_id, "error": event.error},
                            command_id=command_id,
                        )
                    elif event.type == "error":
                        finish_reason = "error"
                        error = event.error or "provider_error"
                        break
        except LLMRequestBudgetExceeded:
            raise
        except Exception as exc:  # Provider errors become durable turn state.
            finish_reason = "error"
            error = type(exc).__name__
            phase_error = exc

        # A provider may close immediately when abort_event is set, with no next
        # event for the loop's cancellation check. EOF must not turn that stop into
        # a completed command or consume the steering still queued on it.
        if self._abort_requested:
            finish_reason, error = "aborted", None
        elif finish_reason != "error":
            self._observe_completed_request(request_started_at)

        if active_phase is not None:
            return await self._consume_phase(active_phase, phase_events, phase_error, tool_context=tool_context)

        if finish_reason == "length":
            # Usage was still received by the provider-event boundary, but a
            # truncated reply or tool request is not a successful turn.
            finish_reason, error = "error", "provider_output_limit"

        if finish_reason == "tool_calls" and tool_calls and self.tool_runtime is None:
            finish_reason = "error"
            error = "tool_runtime_unavailable"

        if (
            finish_reason == "error"
            and error is not None
            and "context_overflow" in error
            and not chunks
            and not tool_calls
            and self.compaction_policy is not None
            and not self._overflow_retried
        ):
            # The provider refused the request as too long: compact once and
            # resend (pi's overflow recovery). Nothing was said yet.
            self._overflow_retried = True
            self._active_request_id = None
            self._active_message_started = False
            tokens = self.context_tokens(context.messages)
            if await self.compact("overflow", tokens_before=tokens, command_id=command_id) is not None:
                return await self._run_turn(None, append_user=False, tool_context=tool_context)

        if (finish_reason == "error" and error == "provider_tool_arguments_invalid"
                and not self._argument_corrected and self._has_step_left()):
            # The provider ended a tool call with arguments that are not JSON, so
            # nothing ran. One bounded correction per command instead of failing the
            # turn (paid fix4 round, survival, Ask: a whole nudge turn was lost).
            self._argument_corrected = True
            self._active_request_id = None
            self._active_message_started = False
            self.repository.append(self.session_id, "custom_message", {
                "message_type": "tool_arguments_correction", "audience": "model", "model_role": "user",
                "name": "workbench_tool_arguments",
                "content": ("[Workbench -- an automatic message, not from the user] Your last tool call's "
                            "arguments were not valid JSON, so nothing ran. Send that call again with valid "
                            "JSON arguments, or continue without it."),
            })
            return await self._run_turn(None, append_user=False, tool_context=tool_context)

        model_text = "".join(chunks)
        content = model_text
        if error == "provider_output_limit":
            note = provider_failure_message(detect_language(getattr(self, '_user_text', None)), error)
            content = f"{content}\n\n{note}" if content.strip() else note
        elif finish_reason == "error" and not content.strip() and not tool_calls and error != "tool_runtime_unavailable":
            # An empty failed turn reads as a hang; say what happened instead.
            content = provider_failure_message(detect_language(getattr(self, "_user_text", None)), str(error))
        elif finish_reason == "error" and content.strip() and error not in {"aborted", "tool_runtime_unavailable"}:
            content = f"{content}\n\n{interrupted_reply_note(detect_language(getattr(self, '_user_text', None)))}"
        report_intent = (tool_context or {}).get("report_intent")
        if report_intent and finish_reason == "stop" and not tool_calls:
            from ..report_intent import has_saved_version
            if not has_saved_version(self.repository, self.session_id, command_id, report_intent):
                finish_reason, error = "error", "report_version_unverified"
                content = ("本次请求没有已通过校验的报告保存回执。"
                           if detect_language(getattr(self, "_user_text", None)) == "zh"
                           else "No validated journal report was saved for this request.")
        completion_result = None
        completion_failure = None
        from ..completion import claims_completion, enforce_request_scope, qualify_protocol_markers
        if self.completion_check is not None and content.strip() and finish_reason == 'error':
            completion_result, notice, completion_failure = self._terminal_completion_notice()
            if completion_failure is not None:
                content += '\n\n' + notice
        elif (self.completion_check is not None and content.strip()
                and ((finish_reason == "stop" and not tool_calls)
                     or claims_completion(content))):
            completion_result = enforce_request_scope(self.completion_check(), getattr(self, '_user_text', ''))
        if completion_result is not None and completion_result.get("status") != "requirements_met":
            content = qualify_protocol_markers(content, "交付状态待核验" if detect_language(
                getattr(self, "_user_text", None)) == "zh" else "delivery status unverified",
                getattr(self, "_user_text", None))
        if finish_reason == "stop" and not tool_calls and content.strip():
            evidence = correction_evidence(context.messages, project=self.repository.root.parent,
                                           config=getattr(self.adapter, "config", None), can_read=can_read_prefetch)
            from ..numeric_grounding_contrasts import reconcile_contrast_claims, remove_unverified_restatements
            revised = reconcile_contrast_claims(content, evidence, detect_language(getattr(self, "_user_text", None)))
            if (completion_result and completion_result.get("status") == "requirements_met"
                    and completion_result.get("approved_result_answer") and not completion_result.get("missing")):
                revised = remove_unverified_restatements(revised, completion_result.get("approved_result_contrasts"))
            if revised != content:
                self.repository.append_once(self.session_id, "custom_message", {
                    "message_type": "withdrawn_contrast_claim", "audience": "audit", "content": model_text,
                    "command_id": command_id,
                }, key=command_id, stage=f"contrast_claim:{self._steps_used}")
                content = revised
        if (finish_reason == "stop" and not tool_calls and content.strip() and self._has_step_left()
                and self._method_repairs_used(command_id) < method_check.MAX_REPAIRS):
            unserved = method_check.finding(content, evidence)
            if unserved is not None:
                return await self._withdraw_for_method(content, unserved, command_id=command_id,
                                                       context=context, tool_context=tool_context)
        question = getattr(self, "_user_text", "") or ""
        for check, found in ((convention_check, lambda: convention_check.finding(question, content, evidence)),
                             (convention_field_check, lambda: convention_field_check.finding(question, content, evidence)),
                             (period_check, lambda: period_check.finding(question, content, evidence)),
                             (causal_choice_check, lambda: causal_choice_check.finding(question, content, evidence)),
                             (proportion_check, lambda: proportion_check.finding(question, content, evidence))):
            if (finish_reason == "stop" and not tool_calls and content.strip() and self._has_step_left()
                    and self._method_repairs_used(command_id, check.MESSAGE_NAME) < check.MAX_REPAIRS
                    and (evidence_found := found()) is not None):
                return await self._withdraw_for_method(content, evidence_found, command_id=command_id,
                                                       context=context, tool_context=tool_context, check=check)
        numeric_findings: tuple[numeric_grounding.Finding, ...] = ()
        numeric_check_failed = False
        if finish_reason == "stop" and not tool_calls and content.strip():
            try:
                numeric_findings = numeric_grounding.check(content, evidence)
            except Exception:  # A broken check must not pass numbers as checked.
                numeric_check_failed = True
                language = detect_language(getattr(self, "_user_text", None))
                content = f"{content}\n\n{numeric_grounding.unchecked_note(language)}"
            from_image = numeric_grounding.image_in_this_turn(context.messages)
            if numeric_findings:
                language = detect_language(getattr(self, "_user_text", None))
                content, numeric_findings = self._final_numeric_content(
                    content, numeric_findings, evidence=evidence, language=language,
                    from_image=from_image, command_id=command_id,
                )
        payload: dict[str, Any] = {
            "role": "assistant",
            "content": content,
            "stop_reason": finish_reason,
            "command_id": command_id,
        }
        if completion_result is not None:
            payload["completion_check"] = completion_result
        if completion_failure is not None:
            payload['completion_check_error'] = completion_failure
        if numeric_findings:
            payload["numeric_check"] = {"unverified": [finding.to_dict() for finding in numeric_findings]}
        elif numeric_check_failed:
            payload["numeric_check"] = {"error": "the numeric check could not run"}
        if tool_calls:
            payload["tool_calls"] = list(tool_calls.values())
            if self.progressive:
                payload["offered_tools"] = [tool["tool_id"] for tool in request.tools]
                payload["discovery"] = discovery
        if reasoning is not None and reasoning.delta and finish_reason != "aborted":
            payload["reasoning_content"] = reasoning.delta
            payload["reasoning_source"] = dict(reasoning.reasoning_source or {})
        if error is not None:
            payload["error"] = error
        if (finish_reason == "stop" and not tool_calls) or finish_reason in {"error", "aborted"}:
            self._prepare_completion_candidate(payload, model_text=model_text)
        from ..research_review import needed as review_needed
        if review_needed(self, payload):
            payload["review_pending"] = True
        if self.turn_journal:
            entry = self.turn_journal.assistant(self, payload, request_id=request.request_id,
                                                context_fingerprint=context.fingerprint)
        else:
            entry = self.repository.append(self.session_id, "analysis_candidate" if payload.get("review_pending") else "message", payload)
        return await self._finish_assistant(payload, entry, request_id=request.request_id,
                                            context_fingerprint=context.fingerprint, tool_context=tool_context, completion_checked=True)

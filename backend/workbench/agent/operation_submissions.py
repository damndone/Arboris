"""Bind one tool submission to a canonical request. Execution and approval always reread authority."""
from __future__ import annotations

import json
import re
from contextlib import nullcontext
from functools import cached_property
from pathlib import Path

from ..refusals import refuse, refusal_fix
from . import plan_binding
from .operation_requests import OperationRequest
from .operations import is_rerun_operation
from .playbook_chains import expand_workflow_playbook
from .proposals import ProposalInvocation
from .tools import ToolPermissionError, ToolVisibleError


_AUTO_WORKFLOW_PLAN_REQUIRED = {
    "executed": False,
    "plan_required": True,
    "guidance": (
        "Auto within plan needs an approved plan before a workflow can run. "
        "Call update_plan with the research question, criteria fixed before seeing results, and typed steps. "
        "For exact parameter checks use prepare_only: true. The Workbench binds the request to its matching "
        "open step. Resume execution after the person approves the plan."
    ),
}


PROPOSAL_ID = re.compile(r"proposal_[0-9a-f]{32}")


def _unrunnable_step_reason(plan, step, named_step):
    """Say why plan_step_id cannot run here and what to send instead."""
    if step is None:
        if PROPOSAL_ID.fullmatch(str(named_step)):
            return (f"{named_step!r} is a proposal_id, not a plan step. To run that request, send the same typed "
                    "operation without prepare_only and without plan_step_id.")
        open_steps = [s.step_id for s in plan.steps if s.status in {"pending", "awaiting"}] if plan else []
        return (f"The plan has no step {named_step!r}. Open steps: {', '.join(open_steps) or 'none'}. "
                "Send the typed operation without plan_step_id, or use update_plan first.")
    if step.status not in {"pending", "awaiting"}:
        return (f"Step {named_step!r} is {step.status}; it cannot run again. Read its recorded result, or send a "
                "typed operation without plan_step_id for new work.")
    return (f"Step {named_step!r} has no prepared operation. Send its typed operation (operation_id, target, "
            "preconditions, changes) without plan_step_id.")


class OperationSubmission:
    def __init__(self, owner, session_id, agent, context):
        if context.session_id != session_id:
            raise ValueError("tool session is outside the registered chain scope")
        self.owner, self.session_id = owner, session_id
        self.agent, self.metadata = agent, context.metadata
        self.rerun_source = None

    @cached_property
    def selection_plan(self):
        """A single snapshot for request selection only. It grants no permission to run."""
        return self.owner._current_plan(self.session_id)

    def _select(self, arguments):
        from .tools import tool_note

        named = arguments.get("plan_step_id")
        step = None
        if named is not None:
            plan = self.selection_plan
            step = next((item for item in plan.steps if item.step_id == named), None) if plan else None
            if (step and step.proposal_ref is None and step.status in {"pending", "awaiting"}
                    and "proposal_ref" not in arguments and isinstance(arguments.get("operation_id"), str)
                    and isinstance(arguments.get("changes"), dict)):
                tool_note(f"Plan step {named!r} had no prepared request, so plan_step_id was set aside and the typed "
                          "operation was submitted as sent; it binds to the open plan step its operations cover.")
                arguments = {k: v for k, v in arguments.items() if k != "plan_step_id"}
                named = None
        if "method_choice_reasons" in arguments and ("proposal_ref" in arguments or "plan_step_id" in arguments):
            raise refuse(ToolVisibleError, "A prepared proposal already fixes its method choices.",
                         decide="Use the prepared methods or propose a separate request for review.")
        if named is None and "proposal_ref" not in arguments:
            return arguments, None, None
        from .plans import PlanProposalRef

        if named is not None:
            if step is None or step.proposal_ref is None or step.status not in {"pending", "awaiting"}:
                raise refuse(ToolVisibleError, _unrunnable_step_reason(self.selection_plan, step, named),
                             decide="Select an open prepared step or submit a complete new operation.")
            ref = step.proposal_ref
        else:
            ref = PlanProposalRef.from_dict(arguments["proposal_ref"])
        proposal = self._resolve_prepared_proposal(arguments, ref)
        return proposal.to_dict(), proposal, named

    def _resolve_prepared_proposal(self, arguments, ref):
        from .plan_preflight import PlanBindingError, resolve_proposal
        session_id = self.session_id
        try:
            bound_proposal = resolve_proposal(self.owner.repository, session_id, ref)
        except PlanBindingError as exc:
            raise refuse(ToolVisibleError, str(exc),
                         **(refusal_fix(exc) or {"decide": "Confirm the current proposal revision before selecting it again."})) from exc
        if any(k in arguments and arguments[k] != getattr(bound_proposal, k)
               for k in ("operation_id", "operation_version")):
            raise refuse(ToolVisibleError, "The supplied operation differs from the referenced proposal.",
                         decide="Choose the referenced operation or send a new unbound request.")
        if arguments.keys() & {"target", "changes", "preconditions", "evidence_refs", "expected_effect", "risks"}:
            prepared = vars(OperationRequest.from_arguments(bound_proposal.to_dict()))
            supplied = {key: arguments.get(key, value) for key, value in prepared.items()}
            canonical = self.owner._canonicalize_proposal_arguments(
                bound_proposal.operation_id, supplied, session_id=session_id, chain_id=bound_proposal.chain_id)
            if differences := plan_binding.request_differences(bound_proposal, canonical):
                fields = ", ".join(differences)
                raise refuse(ToolVisibleError, f"The supplied request differs from the referenced proposal in {fields}. To run the "
                    "prepared step, send only plan_step_id or proposal_ref; to run a different request, "
                    "omit both and send the typed operation.",
                             decide="Run the unchanged proposal or submit the edited operation separately.")
            if plan_binding.described_differently(bound_proposal, canonical):
                from .tools import tool_note

                tool_note("This is the prepared request in other words. It runs, and is shown to the person, as it was prepared.")
        return bound_proposal

    def _prepared_match(self, arguments):
        session_id = self.session_id
        from .plan_preflight import PlanBindingError, operation_ids, resolve_proposal

        plan = self.selection_plan
        if plan is None:
            return None
        request = OperationRequest.from_arguments(arguments)
        operations = sorted(operation_ids(request))
        match = None
        for step in plan.steps:
            if (step.proposal_ref is None or step.status not in {"pending", "awaiting"}
                    or sorted(step.operation_ids) != operations):
                continue
            try:
                proposal = resolve_proposal(self.owner.repository, session_id, step.proposal_ref)
            except PlanBindingError:
                continue
            if plan_binding.matches_request(proposal, request):
                if match is not None:
                    return None
                match = proposal
        return match

    def _expand(self, arguments, proposal):
        session_id = self.session_id
        intent = arguments.get("intent")
        if intent is not None:
            from ..research_actions import intent_allowed
            from .permission_config import read_policies

            if not intent_allowed(intent, read_policies(self.owner.repository.root.parent, self.owner.permission_rules)):
                raise ToolPermissionError("Project permission required to compose the requested operations.")
            arguments = {"operation_id": "operation.multi_step", "target": arguments["source"], "preconditions": {},
                         "changes": {}, "evidence_refs": [], "expected_effect": [], "risks": []}
        fit_ref = arguments.get("fit_ref")
        if fit_ref is not None:
            command = self.metadata.get("command_id")
            offered = self.agent.tool_catalog.names
            resolve = getattr(self.agent, "two_period_contract_target", None)
            target = resolve(command, offered) if command and resolve else None
            if not target:
                raise refuse(ToolVisibleError, "The fit reference is unavailable for this command and selected source.",
                             decide="Inspect the active source and select a fit from the current command.")
            target = {key: target[key] for key in ("run_id", "node_ref")}
            arguments = {"operation_id": "operation.multi_step", "target": target, "preconditions": {},
                         "changes": {"playbook": arguments["playbook"]}, "evidence_refs": [],
                         "expected_effect": ["Compare the four cell means and estimate the DID interaction."],
                         "risks": []}
        referenced = "request_ref" in arguments
        if referenced:
            from .operation_request_refs import resolve_completion_request
            arguments = resolve_completion_request(self.owner, session_id=session_id, request_ref=arguments["request_ref"])
        elif proposal is None and intent is None and fit_ref is None:
            arguments = self.owner._bind_server_known_fields(
                arguments, session_id=session_id, select_plan=lambda: self.selection_plan)
        return arguments, intent, fit_ref, referenced

    def _bind(self, arguments, proposal, plan_only):
        session_id = self.session_id
        arguments, intent, fit_ref, referenced = self._expand(arguments, proposal)
        if referenced:
            bound_target, bound_preconditions = dict(arguments["target"]), dict(arguments["preconditions"])
        operation_id = str(arguments["operation_id"])
        contrast_digest = None
        playbook = arguments.get("changes", {}).get("playbook", {})
        if operation_id == "operation.multi_step" and playbook.get("id") == "logit_change_report":
            prefetch = getattr(self.agent, "_probability_prefetch", None)
            arguments = expand_workflow_playbook(arguments, packet=prefetch[1] if prefetch else None)
            contrast_digest = arguments["preconditions"]["source_artifact_fingerprint"]
        if session_id == self.owner.main_session_id:
            run = arguments["target"].get("run_id")
            self.owner._check_project_target(session_id, run)
            self.metadata["operation_run_id"] = run
        bound_design = intent is not None or operation_id == "operation.multi_step" and playbook.get("id") == "two_group_two_period"
        if proposal is not None:
            operation_chain = proposal.chain_id
        else:
            if plan_only or bound_design:
                run_id = arguments["target"]["run_id"]
                if Path(run_id).name != run_id or run_id.startswith(".") or "\\" in run_id:
                    raise refuse(ToolVisibleError, "Plan preparation needs a project run identifier.",
                                 decide="Use a run identifier from the current project.")
            operation_chain = self.owner._operation_chain(session_id, arguments["target"])
            if plan_only or bound_design:
                if not bound_design:
                    arguments = expand_workflow_playbook(arguments)
                arguments = self.owner._bind_plan_workflow_source(arguments, session_id, operation_chain)
                if operation_id == "operation.multi_step":
                    arguments = self.owner._bind_model_references(arguments, session_id=session_id,
                                                            chain_id=operation_chain)
                if fit_ref is not None:
                    from .playbook_chains import verify_fit_reference
                    verify_fit_reference(self.owner.repository, session_id, self.metadata.get("command_id"), arguments, fit_ref)
                if contrast_digest and arguments["preconditions"]["source_artifact_fingerprint"] != contrast_digest:
                    raise refuse(ToolVisibleError, "The selected contrast source changed.",
                                 decide="Review the updated source and prepare a new contrast before execution.")
            else:
                if operation_id == "model.rerun":
                    from ..services.rerun_service import RerunSource

                    project = getattr(self.owner.context_provider, "project_root", None)
                    if project is not None:
                        self.rerun_source = RerunSource(project, arguments["target"].get("run_id"))
                arguments = self.owner._canonicalize_proposal_arguments(
                    operation_id, arguments, session_id=session_id, chain_id=operation_chain, source=self.rerun_source,
                )
        if referenced and (arguments["target"] != bound_target or arguments["preconditions"] != bound_preconditions):
            from .operation_request_refs import _fail
            raise _fail("canonical source or preconditions changed")
        return arguments, operation_chain, bound_design, intent, contrast_digest, referenced

    def _check_scope(self, arguments):
        operation_id, metadata = str(arguments["operation_id"]), self.metadata
        allowed_operations = None
        if "allowed_operations" in metadata:
            allowed_operations = {
                str(item) for item in (metadata.get("allowed_operations") or [])
            }
            if operation_id not in allowed_operations:
                raise PermissionError("operation_not_allowed")
        command_context_fingerprint = metadata.get("context_fingerprint")
        if (
            command_context_fingerprint is not None
            and arguments["preconditions"].get("context_fingerprint")
            != command_context_fingerprint
        ):
            raise ValueError("context_fingerprint_mismatch")
        command_id = metadata.get("command_id")
        if command_id is not None and not isinstance(command_id, str):
            raise ValueError("invalid_command_id")
        invocation = (ProposalInvocation(invocation_id=metadata["invocation_id"],
            provider_step=metadata["provider_step"], tool_call_id=metadata["tool_call_id"])
            if metadata.get("invocation_id") is not None else None)
        return command_id, invocation, allowed_operations

    async def submit(self, arguments):
        session_id = self.session_id
        plan_only = arguments.get("prepare_only") is True
        arguments, proposal, named_step = self._select(arguments)
        arguments, chain, bound_design, intent, digest, referenced = self._bind(arguments, proposal, plan_only)
        server_report = (referenced and self.metadata.get("completion_report") is True
            and [step["operation_id"] for step in arguments["changes"]["steps"]] == ["report.compose"])
        command, invocation, allowed = self._check_scope(arguments)
        admission = dict(chain_id=chain, session_id=session_id, command_id=command, invocation=invocation)
        frame = None
        if bound_design:
            from ..research_intents import bind_workflow

            arguments, digest, frame = bind_workflow(arguments, intent, self.owner.data_operation_project_root)
        denial = self.owner._operation_policy_denial(arguments, allowed_operations=allowed)
        if denial is not None:
            return denial
        resolved = None
        if not referenced and proposal is None:
            if not bound_design and arguments["operation_id"] == "operation.multi_step":
                from ..services.pack_registry import bind_proposal_source

                arguments, resolved = bind_proposal_source(arguments, self.owner.data_operation_project_root)
                if plan_only and resolved is not None:
                    self.owner._preflight_workflow_columns(arguments, resolved=resolved)
            from .completion_method_choice import bind_declarations
            arguments = bind_declarations(self.owner, session_id, arguments, select_plan=lambda: self.selection_plan)
        if proposal is None and not plan_only:
            proposal = self._prepared_match(arguments)
        if proposal is not None or plan_only:
            del frame
            if plan_only:
                return self._prepare(arguments, proposal, admission)
            return await self.owner._run_bound_plan_proposal(proposal, session_id, named_step=named_step,
                                                              server_report=server_report)
        operation_id = str(arguments["operation_id"])
        cluster = self.owner._clustered_analysis_loop_intent(arguments, self.rerun_source) if operation_id == "model.rerun" else None
        if cluster is not None:
            return await self._clustered_rerun(arguments, chain, cluster)
        if "result_id" in arguments["target"]:
            raise refuse(ToolVisibleError, "target.result_id is only supported for the clustered OLS Analysis Loop",
                         decide="Use the reviewed clustered rerun target or omit the result selector.")
        current_plan = None
        if operation_id == "operation.multi_step" and self.owner.execution_mode == "auto":
            current_plan = self.selection_plan
            if not plan_binding.can_present_workflow(current_plan):
                return dict(_AUTO_WORKFLOW_PLAN_REQUIRED)
        request, arguments = self._checked_request(arguments, operation_id, bound_design, digest, frame, resolved)
        del frame, resolved
        return await self._admit(request, arguments, current_plan, server_report, {**admission, "allowed_operations": allowed})

    def _prepare(self, arguments, bound_proposal, admission):
        session_id = self.session_id
        from .plan_preflight import operation_ids
        from .plans import PlanProposalRef

        proposal = bound_proposal or self.owner.admit_operation_request(OperationRequest.from_arguments(arguments),
            plan_only=True, **admission).proposal
        if self.owner._permission_request(proposal, within_budget=True).selection_conflict:
            from .analysis_integrity import SELECTION_REFUSAL

            return {"executed": False, "prepared": False, "denied": True, "proposal_id": proposal.proposal_id,
                    "reason": SELECTION_REFUSAL, "guidance": SELECTION_REFUSAL}
        plan = plan_binding.bind_current(self.owner.plan_store, proposal, remember_in=self.owner.repository)
        ref = PlanProposalRef.of(proposal)
        step = next((s for s in plan.steps if s.proposal_ref == ref), None) if plan else None
        receipt = {"prepared": True, "proposal_ref": ref.to_dict(), "operation_ids": operation_ids(proposal)}
        if step or (plan is None and self.owner.execution_mode != "auto"):
            receipt.update(self.owner._preparation_review(session_id, proposal, step=step,
                                                    completion=plan.completion if plan else None))
        else:
            named = [step.get("step_id") for step in (proposal.changes or {}).get("steps") or ()
                     if isinstance(step, dict) and isinstance(step.get("step_id"), str)]
            receipt["guidance"] = ("No plan step is bound to this prepared request. A proposal_id is not a "
                                   "plan_step_id. With update_plan, give one open plan step the step_id "
                                   + (f"{named[0]} " if len(named) == 1 else "of this workflow step ")
                                   + "and operation_ids " + json.dumps(sorted(operation_ids(proposal)))
                                   + ", or revise a plan step with this proposal_ref; either binds it to "
                                   "this request, which then runs with that plan_step_id.")
        return receipt

    async def _clustered_rerun(self, arguments, operation_chain, cluster_variable):
        session_id, metadata = self.session_id, self.metadata
        proposal, details = self.owner._prepare_analysis_loop_proposal_from_agent_arguments(
            chain_id=operation_chain,
            session_id=session_id,
            arguments=arguments, cluster_variable=cluster_variable, review=self.rerun_source,
            metadata=metadata,
        )
        if proposal.status == "confirmed":
            return {**details, "proposal_id": proposal.proposal_id, "executed": False,
                    "analysis_loop": {**details["analysis_loop"], "status": proposal.status},
                    "guidance": "This proposal was confirmed. Check its operation before continuing."}
        outcome = await self.owner._run_or_await_confirmation(proposal, session_id=session_id)
        status = ("pending" if outcome.get("requires_confirmation") else
                  "denied" if outcome.get("denied") else
                  outcome.get("operation", {}).get("status", "failed"))
        return {**outcome, **details, "analysis_loop": {**details["analysis_loop"], "status": status}}

    def _checked_request(self, arguments, operation_id, bound_design, contrast_digest, frame, resolved=None):
        session_id = self.session_id
        preconditions = dict(arguments["preconditions"])
        if is_rerun_operation(operation_id):
            preconditions.pop("rerun_input_fingerprint", None)
            input_fingerprint = self.owner._preflight_model_rerun_declarations(
                arguments, metadata_edit=operation_id == "metadata.edit", source=self.rerun_source
            )
            if input_fingerprint is not None:
                preconditions["rerun_input_fingerprint"] = input_fingerprint
        if operation_id == "operation.multi_step":
            source_sha = contrast_digest
            checked = set()
            if not bound_design:
                effects = []
                source_sha, frame, checked = self.owner._preflight_workflow_columns(arguments, effects=effects, resolved=resolved)
                if effects:
                    arguments = {**arguments, "expected_effect": [*effects, *arguments["expected_effect"]]}
                if contrast_digest and source_sha != contrast_digest:
                    raise refuse(ToolVisibleError, "The selected contrast source changed.",
                                 decide="Review the updated source and prepare a new contrast before execution.")
            else:
                from ..services.operation_catalog import preflighted_steps

                checked = preflighted_steps(preconditions["research"]["input_checks"])
            if source_sha is not None:
                if preconditions.get("source_artifact_fingerprint", source_sha) != source_sha:
                    raise refuse(ToolVisibleError, "The workflow source changed.",
                                 decide="Inspect the current input and prepare a new request before review.")
                preconditions["source_artifact_fingerprint"] = source_sha
            self.owner._preflight_pack_steps(arguments, frame=frame, checked=checked)
            self.owner._preflight_claimed_exclusions(arguments, self.owner._latest_user_text(session_id), frame=frame)
            if source_sha is not None and self.owner.execution_mode == "ask":
                steps = arguments["changes"]["steps"]
                if any(s["spec"].get("result_refs") for s in steps) and (root := self.owner.data_operation_project_root):
                    from .report_sources import check_report_references
                    check_report_references(root, steps)
        return OperationRequest.from_arguments(
            {**arguments, "operation_id": operation_id, "preconditions": preconditions}), arguments

    async def _admit(self, request, arguments, current_plan, server_report, admission):
        session_id = self.session_id
        if current_plan is not None:
            report_recovery = self.owner._auto_plan_report_recovery(request, plan=current_plan, session_id=session_id)
            if report_recovery is not None:
                return report_recovery
        if server_report and (pending := plan_binding.pending_report(self.owner.repository, session_id, arguments)):
            return {"requires_confirmation": True, "proposal": pending.to_dict(),
                    "confirmation_reason": "This report already awaits your confirmation."}
        if previous := self.owner.prior_fit_result(request, session_id, admission["chain_id"]):
            return previous
        guard = self.owner.plan_store.locked(session_id) if current_plan is not None else nullcontext()
        with guard as active:
            if active != current_plan:
                return dict(_AUTO_WORKFLOW_PLAN_REQUIRED)
            receipt = self.owner.admit_operation_request(request, **admission)
        proposal = receipt.proposal
        if previous := self.owner.confirmed_fit_receipt(proposal):
            return previous
        outcome = await self.owner._run_or_await_confirmation(proposal, session_id=session_id, server_report=server_report)
        if outcome.get("requires_confirmation"):
            plan_binding.bind_current(self.owner.plan_store, proposal)
        return outcome

"""orchestration permissions: methods over the existing shared state."""
from __future__ import annotations

from typing import Any

from ..services.research_history import proposal_matches_plan_source


def _dataset_disclosure(entries, project_root, record):
    from ..analysis_ledger import upload_sha

    source = next((e.get("source_upload_sha256") for e in reversed(entries)
                   if e.get("record_id") == record.record_id), None)
    source = source or upload_sha(project_root, record.target.get("run_id"))
    return _test_disclosure(entries, {source: [record.target.get("run_id")]}) if source else {}


def _test_disclosure(entries, sources, unknown=()):
    from ..analysis_ledger import inferential_count

    field = "inferential_tests_run_on_this_dataset"
    counts = [{"run_ids": runs, field: inferential_count(entries, source_upload_sha256=source)}
              for source, runs in sources.items()]
    disclosure = {field: counts[0][field]} if len(counts) == 1 and not unknown else {"dataset_counts": counts}
    if unknown:
        disclosure["unknown_dataset_runs"] = unknown
    disclosure["dataset_guidance"] = ("When reporting a p-value, disclose the project-wide count on this data "
                                      "(including model fits and manual tests). Offer Holm or BH for related tests.")
    return disclosure


def result_test_disclosure(project_root, runs):
    from ..analysis_ledger import read, upload_sha
    from .context_tools_support.requests import _PROJECT_RUN_ID_RE

    sources, unknown = {}, []
    for run in runs:
        source = upload_sha(project_root, run) if _PROJECT_RUN_ID_RE.fullmatch(run) else None
        if source:
            sources.setdefault(source, []).append(run)
        else:
            unknown.append(run)
    return _test_disclosure(read(project_root) if sources else (), sources, unknown) if runs else {}


class OrchestrationPermissions:

    def _current_plan(self, session_id: str):
        try:
            return self.plan_store.current(session_id)
        except (OSError, ValueError, KeyError):
            return None

    def known_plan_operations(self) -> set[str]:
        from .workflow_contracts import WORKFLOW_STEP_SPEC_CONTRACTS

        return set(WORKFLOW_STEP_SPEC_CONTRACTS) | set(
            self.operation_registry.chain_tool_operation_ids()
        )

    def operation_denied(self, operation_id: str, changes: dict[str, Any] | None = None) -> bool:
        """Check a known operation and its declared workflow steps against project rules."""
        from . import permissions

        rules = self.permission_rules or permissions.Rules()
        if not rules.deny:
            return False
        try:
            definition = self.operation_registry.require(operation_id, "v1")
        except Exception:  # noqa: BLE001 - an unknown operation is simply not named
            return False
        request = permissions.request_for_operation(operation_id, changes or {}, risk_level=definition.risk_level)
        mode = permissions.Mode.AUTO if self.execution_mode == "auto" else permissions.Mode.ASK
        return permissions.decide(mode, request, rules).outcome == permissions.Outcome.DENY

    def _operation_policy_denial(self, arguments, *, allowed_operations=None):
        """Refuse a project-denied request before it becomes a review card."""
        from . import permissions

        rules = self.permission_rules or permissions.Rules()
        if not rules.deny:
            return None
        definition = self.operation_registry.require(arguments["operation_id"], arguments.get("operation_version", "v1"))
        request = permissions.request_for_operation(definition.operation_id, arguments["changes"],
                                                    risk_level=definition.risk_level)
        mode = permissions.Mode.AUTO if self.execution_mode == "auto" else permissions.Mode.ASK
        decision = permissions.decide(mode, request, rules)
        if decision.outcome != permissions.Outcome.DENY:
            return None

        blocked = list(dict.fromkeys(part.operation_id for part in request.components
                                    if permissions.decide(mode, part, rules).outcome == permissions.Outcome.DENY))
        denied = {
            "executed": False, "denied": True, "reason": decision.reason,
            "blocked_operations": blocked or [request.operation_id],
            "guidance": "No proposal was created. Do not resubmit the denied operation or ask for approval.",
        }
        if (blocked == ["model.genesis"]
                and not any(rule.operation_id and any(rule.matches(part)
                            for part in (request, *request.components)) for rule in rules.deny)
                and (allowed_operations is None or "model.rerun" in allowed_operations)):
            rerun = self.operation_registry.require("model.rerun")
            refit = permissions.request_for_operation(rerun.operation_id, {}, risk_level=rerun.risk_level)
            if permissions.decide(mode, refit, rules).outcome != permissions.Outcome.DENY:
                from ..services.rerun_service import editable_rerun_nodes
                run_id = arguments["target"]["run_id"]
                try:
                    nodes = [node for node in editable_rerun_nodes(
                        getattr(self.context_provider, "project_root", None), run_id) if node.startswith("model:")]
                except Exception:
                    nodes = []
                # binary_logit.open.r3 (7821c4c7): told to refit only a model matching its intended
                # specification (with added controls), the Agent never refitted the existing model
                # with Logit, which answers the question, and ran only tests.
                denied["recovery"] = {
                    "inspection_tool": "inspect_operation_contract",
                    "operation_id": "model.rerun",
                    "source_run_id": run_id,
                    **({"model_nodes": nodes} if nodes else {}),
                    "guidance": (
                        "model.rerun refits a verified existing model on this exact dataset: it keeps that "
                        "model's outcome, predictors, terms and sample, and may change its estimator "
                        "(model_type) to a family declared for the outcome. Inspect its contract with "
                        "node_id set to the existing model node"
                        + (f" ({', '.join(nodes)})" if nodes else "") + ". If that refit answers the "
                        "research question, propose it; it has its own permission and approval. Predictors "
                        "or terms the existing model lacks stay blocked: state them as a limitation, never "
                        "as completed. Run post-estimation only against the new fitted result."
                    ),
                }
        return denied

    def _ask_plan_refit_recovery(self, chain_id, metadata):
        """Project the declared workflow member through the normal denial policy."""
        if not all("v1" in self.operation_registry.versions(op) for op in ("operation.multi_step", "model.rerun")):
            return None
        allowed_operations = metadata.get("allowed_operations", None)
        if "allowed_operations" in metadata and not allowed_operations:
            return None
        try:
            head = self._resolve_chain_head(chain_id, None)
        except (OSError, ValueError):
            return None
        if not head:
            return None
        denial = self._operation_policy_denial({
            "operation_id": "operation.multi_step", "target": {"run_id": head},
            "changes": {"steps": [{"operation_id": "model.genesis"}]},
        }, allowed_operations=allowed_operations)
        recovery = (denial or {}).get("recovery")
        if recovery and recovery.get("model_nodes"):
            return recovery
        return None

    def _auto_plan_report_recovery(self, operation, *, plan, session_id, plan_source_verified=False):
        """Check a report that would receive credit under the approved analysis plan."""
        if self.execution_mode != "auto" or plan is None or not plan.completion:
            return None
        if operation.operation_id != "operation.multi_step" or plan.completion.get("scope", "analysis") != "analysis":
            return None
        steps = operation.changes.get("steps") or ()
        operation_ids = [step["operation_id"] for step in steps]
        if "report.compose" not in operation_ids:
            return None
        project_root = getattr(self.context_provider, "project_root", None)
        if project_root is None:
            return None
        if not plan_source_verified:
            from .plans import scope_for

            if not scope_for(plan, operation_ids)["in_plan"]:
                return None
            if not proposal_matches_plan_source(project_root, operation, plan.completion["source"]):
                return None

        from .report_sources import validate_plan_report_sources
        from .workflow import WorkflowExecutionError
        from .workflow_contracts import validate_workflow_steps

        try:
            validate_plan_report_sources(project_root, operation.target, validate_workflow_steps(steps))
        except WorkflowExecutionError as exc:
            reason = str(exc)
        else:
            return None

        from .delivery import delivery_check, delivery_digest

        check = delivery_check(project_root, plan, session_id=session_id)
        return {
            "executed": False,
            "error_code": "PLAN_REPORT_RESULT_REFS_REQUIRED",
            "guidance": reason + " Follow the delivery check to select evidence or obtain its exact report request.",
            "delivery_check": delivery_digest(check),
        }

    async def _run_or_await_confirmation(self, proposal: Any, *, session_id: str,
                                         checked_plan=None, bound_preflight_ready: bool = False,
                                         server_report: bool = False) -> dict[str, Any]:
        """Run what the person's mode, rules and grants allow; leave the rest for them.

        The model receives an executed operation's results in the same turn, so
        it answers with the numbers instead of asking for a click.
        """

        from ..analysis_ledger import inferential_count, read as read_ledger
        from . import permissions
        from .read_only_policy import ACTOR, decide as read_only_budget

        project_root = getattr(self.context_provider, "project_root", None)
        prior = inferential_count(read_ledger(project_root), session_id=session_id) if project_root else 0
        plan = self._current_plan(session_id)
        source_mismatch = False
        if plan is not None:
            from .plans import PlanProposalRef, proposal_scope

            if checked_plan is None and plan.status == "approved" and self.execution_mode == "auto":
                ref = PlanProposalRef.of(proposal)
                bound = next((step for step in plan.steps if step.proposal_ref == ref
                              and step.status in {"pending", "awaiting"}), None)
                if bound is not None:
                    check = self._check_prepared_request(session_id, proposal, step=bound, completion=plan.completion)
                    checked_plan = plan
                    bound_preflight_ready = check["status"] == "ready"
            self.plan_scope, source_mismatch = proposal_scope(plan, proposal, project_root,
                auto=self.execution_mode == "auto", ready=bound_preflight_ready and checked_plan == plan)
        elif self.plan_scope and "proposal_ref" in self.plan_scope:
            self.plan_scope = None
        budget = read_only_budget(proposal.operation_id, proposal.changes, prior_inferential_steps=prior)
        request = self._permission_request(proposal, within_budget=True)
        if request.permission_class == permissions.PermissionClass.ANALYZE:
            # Read-only analysis has its own limits (steps per workflow, tests per
            # conversation), because many tests is where p-hacking lives.
            from dataclasses import replace

            request = replace(request, within_budget=request.within_budget and budget.allowed)
        configured_rules = self.permission_rules or permissions.Rules()
        rules = permissions.with_execution_policy(configured_rules, self.execution_policy)
        mode = permissions.Mode(self.execution_mode if self.execution_mode in {"ask", "auto"} else "ask")
        decision = permissions.decide(mode, request, rules, self.session_grants or permissions.Grants())
        if (mode == permissions.Mode.AUTO and proposal.operation_id == "operation.multi_step"
                and decision.outcome == permissions.Outcome.ALLOW and (plan is None or plan.status != "approved")):
            decision = permissions.Decision(permissions.Outcome.ASK, "Confirm this workflow outside an active approved plan.")
        if server_report and decision.outcome == permissions.Outcome.ALLOW:
            if mode != permissions.Mode.AUTO:
                decision = permissions.Decision(permissions.Outcome.ASK, "Confirm assembly of the delivery report.")
            elif not (request.in_plan and request.within_budget and request.class_allowed_by_plan):
                decision = permissions.Decision(permissions.Outcome.ASK,
                    "Report assembly requires an open, authorized step within the approved plan's budget.")
        if decision.outcome == permissions.Outcome.DENY:
            return {"executed": False, "denied": True, "proposal_id": proposal.proposal_id,
                    "reason": decision.reason,
                    "guidance": decision.reason if request.selection_conflict else
                    "A project rule forbids this operation. Tell the person; do not try another route to it."}
        if request.in_plan and decision.outcome == permissions.Outcome.ALLOW:
            report_recovery = self._auto_plan_report_recovery(proposal, plan=plan, session_id=session_id,
                                                             plan_source_verified=True)
            if report_recovery is not None:
                return report_recovery
        if decision.outcome == permissions.Outcome.ASK or self.read_only_runner is None or project_root is None:
            reason = decision.reason if decision.outcome == permissions.Outcome.ASK else "no runner is attached"
            spent_analysis_budget = (request.permission_class == permissions.PermissionClass.ANALYZE
                and reason == "the approved plan's budget is spent"
                and (self.plan_scope or {}).get("within_budget", True))
            if not decision.floor and not budget.allowed and (mode == permissions.Mode.ASK or spent_analysis_budget):
                # The read-only policy names what made it wait (a data change,
                # the session's test budget), which is the more useful reason.
                reason = budget.reason
            if self.execution_policy != "auto_read_only" and decision.outcome == permissions.Outcome.ASK and not decision.floor:
                # Review only explains an extra wait it introduced. Preserve
                # project, plan and budget reasons that already required ASK.
                configured_decision = permissions.decide(mode, request, configured_rules,
                                                         self.session_grants or permissions.Grants())
                reason = ("Review before execution was requested for this turn."
                          if configured_decision.outcome == permissions.Outcome.ALLOW else configured_decision.reason)
                if not budget.allowed and request.permission_class == permissions.PermissionClass.ANALYZE:
                    without_session_budget = permissions.decide(mode, replace(request, within_budget=True),
                        configured_rules, self.session_grants or permissions.Grants())
                    if without_session_budget.outcome == permissions.Outcome.ALLOW:
                        reason = budget.reason
            if source_mismatch and reason == "this step is not in the approved plan":
                reason = "The approved plan's source is a different registered dataset."
            elif reason == "this step is not in the approved plan" and (self.plan_scope or {}).get("mismatch_reason"):
                reason = self.plan_scope["mismatch_reason"]
            elif (mode == permissions.Mode.AUTO and checked_plan is not None and checked_plan == plan
                    and plan.status == "approved" and not bound_preflight_ready
                    and reason == "this step is not in the approved plan"):
                reason = "This exact proposal still has deferred parameter checks and needs your review."
            return {"requires_confirmation": True, "proposal": proposal.to_dict(), "confirmation_reason": reason,
                    **({"plan_recovery": self.plan_scope["plan_recovery"]}
                       if self.plan_scope and self.plan_scope.get("plan_recovery") else {}),
                    "permission_class": request.permission_class.value}
        actor = ACTOR if request.permission_class == permissions.PermissionClass.ANALYZE else decision.authority
        try:
            record = await (self.read_only_runner(proposal) if actor == ACTOR
                            else self.read_only_runner(proposal, actor))
        except Exception as exc:  # noqa: BLE001 - reported to the model, never swallowed
            # A tool exception would end the turn as a runtime error; the user
            # is better served by the Agent explaining what stopped the run.
            detail = getattr(exc, "message", None) or str(exc) or type(exc).__name__
            return {
                "executed": False,
                "proposal_id": proposal.proposal_id,
                "error": f"{type(exc).__name__}: {detail}",
                "guidance": (
                    "The operation could not run. Tell the user what stopped it; do not report any result."
                ),
            }
        results = []
        results_reader = getattr(self.context_provider, "executed_workflow_results", None)
        if record.status == "completed" and results_reader is not None:
            results = results_reader(record)
        plan_update_conflict = False
        if plan is not None and request.in_plan:
            from . import plans as plan_module

            try:
                plan, _ = self.plan_store.apply_receipt(session_id, record, approved_plan=plan, proposal=proposal)
            except plan_module.PlanError:
                # The operation already happened. Preserve its result and the
                # user's newer plan; do not replay or replace either of them.
                plan_update_conflict = True
        entries = read_ledger(project_root) if project_root else []
        tests_run = (inferential_count(entries, session_id=session_id) if project_root
                     else prior + (budget.inferential_steps if record.status == "completed" else 0))
        from .delivery import delivery_check, delivery_digest

        digest = delivery_digest(delivery_check(project_root, self._current_plan(session_id), session_id=session_id))
        return {
            **({"delivery_check": digest} if digest else {}),
            "executed": True,
            "authorized_by": actor,
            "authorization_reason": decision.reason,
            "proposal_id": proposal.proposal_id,
            "operation": {
                "record_id": record.record_id,
                "status": record.status,
                "error": record.error,
            },
            "results": results,
            "inferential_tests_run_this_session": tests_run,
            **(_dataset_disclosure(entries, project_root, record)
               if project_root and session_id == self.main_session_id and record.status == "completed" else {}),
            **({"plan_update_conflict": True,
                "plan_update_note": "The plan changed during execution. The operation is recorded; review its step status without rerunning it."}
               if plan_update_conflict else {}),
            "guidance": (
                "This operation ran without a confirmation ("
                + decision.reason
                + ") and is recorded in the analysis ledger. Answer from these results only; say how many "
                "tests were run in this session when you report a p-value."
                if record.status == "completed"
                else "The workflow failed; tell the user what failed from operation.error."
            ),
        }

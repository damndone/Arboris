"""orchestration tools: methods over the existing shared state."""
from __future__ import annotations
import inspect
import json
import re
from pathlib import Path
from typing import Any
from .bounds import head
from .chains import ChainHeadConflict
from .context_tools import InspectNodeContextRequest
from .playbook_chains import expand_workflow_playbook
from . import plan_binding
from .operation_requests import OperationRequest
from .operations import RERUN_OPERATIONS, is_rerun_operation
from .proposals import ProposalConfirmationError, ProposalInvocation, ProposalRevision
from .tools import ToolPermissionError, ToolRegistry, ToolVisibleError
from .toolsets import build_chain_tool_registry, plan_tool_view
from .operations import normalize_operation_target
from .operation_handlers.proposal_arguments import _canonicalize_data_columns_cast_arguments, _canonicalize_workflow_arguments, _precheck_model_options, _clustered_analysis_loop_intent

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

class OrchestrationTools:
    _clustered_analysis_loop_intent = staticmethod(_clustered_analysis_loop_intent)

    @property
    def data_operation_project_root(self) -> Path | None:
        """The project the context provider is bound to, if there is one.

        Derived rather than injected: the provider already owns the project
        identity, and a second source for it could disagree with the one the
        read-only tools answer from.
        """

        root = getattr(self.context_provider, "project_root", None)
        return Path(root) if root is not None else None


    def _canonicalize_data_columns_cast_arguments(
        self,
        arguments: dict[str, Any],
    ) -> dict[str, Any]:
        return _canonicalize_data_columns_cast_arguments(
            arguments, project_root=self.data_operation_project_root
        )


    def _canonicalize_workflow_arguments(
        self,
        arguments: dict[str, Any],
    ) -> dict[str, Any]:
        return _canonicalize_workflow_arguments(
            expand_workflow_playbook(arguments), project_root=self.data_operation_project_root
        )

    def _auto_draft_classes(self, steps):
        from .permissions import on_floor, request_for_operation
        from .plans import PLANNABLE
        from .workflow_contracts import WORKFLOW_STEP_SPEC_CONTRACTS

        classes = set()
        for operation_id in {operation for step in steps for operation in step.operation_ids}:
            if operation_id == "operation.multi_step":
                continue  # The preflight rejects wrapper IDs in place of concrete operations.
            contract = WORKFLOW_STEP_SPEC_CONTRACTS.get(operation_id) or self.operation_registry.require(operation_id)
            request = request_for_operation(operation_id, {}, risk_level=contract.risk_level)
            if request.permission_class in PLANNABLE and not on_floor(request):
                classes.add(request.permission_class.value)
        return sorted(classes)


    def _bind_workflow_preconditions(
        self, arguments: dict[str, Any], *, session_id: str, chain_id: str | None = None
    ) -> dict[str, Any]:
        """Derive a workflow's preconditions from the node it actually targets.

        A workflow runs on a dataset node, but the Agent copies preconditions
        from whatever node it inspected -- the selected model node, when the
        user had clicked one. Confirmation re-derives the fingerprint of the
        target node, so every such proposal was rejected as stale although
        nothing had changed. The backend derives them here, from the target,
        as it already does for reruns.
        """

        inspect_node = getattr(self.context_provider, "inspect_node_context", None)
        target = dict(arguments.get("target") or {})
        preconditions = dict(arguments.get("preconditions") or {})
        if inspect_node is None or not target.get("run_id") or not target.get("node_ref"):
            return arguments
        from .context_tools import InspectNodeContextRequest

        try:
            chain_id = chain_id or self.repository.get_metadata(session_id).get("chain_id")
        except (KeyError, FileNotFoundError):
            chain_id = None
        active_head = str(preconditions.get("active_head_run_id") or target["run_id"])
        if isinstance(chain_id, str) and chain_id:
            try:
                active_head = self._resolve_chain_head(chain_id, active_head)
            except ChainHeadConflict as exc:
                import json

                head = self._resolve_chain_head(chain_id, None)
                if str(target["run_id"]) == head:
                    # QRData 054 and 283 (3f281a47 round) targeted the head but miscopied it into
                    # preconditions; the inspect detour cost a call each. Fresh preconditions are
                    # still checked when it is proposed again.
                    raise ToolVisibleError(
                        f"ACTIVE_HEAD_MISMATCH: preconditions.active_head_run_id {active_head} is not the current "
                        f"head; target.run_id {head} is. The operation was not executed. Copy {head} exactly into "
                        "preconditions.active_head_run_id and propose again; target is unchanged."
                    ) from exc
                read_arguments = {"run_id": str(target["run_id"]),
                    "node_id": str(target["node_ref"]), "active_head_run_id": head}
                raise ToolVisibleError(
                    f"ACTIVE_HEAD_MISMATCH: current conversation head is {head}, not {active_head}. "
                    "The operation was not executed; target.run_id and target.node_ref remain unchanged. "
                    "Verify the original source with inspect_node_context "
                    + json.dumps(read_arguments, ensure_ascii=False)
                    + "; then re-propose only after checking that source and fresh preconditions."
                ) from exc
        snapshot = inspect_node(
            InspectNodeContextRequest(
                request_id=f"propose:{target['run_id']}",
                owner_run_id=str(target["run_id"]),
                op_node_id=str(target["node_ref"]),
                active_head_run_id=active_head,
            )
        )
        fingerprint = snapshot.get("context_fingerprint")
        if not isinstance(fingerprint, str) or not fingerprint:
            return arguments
        preconditions.update(
            context_version=snapshot["context_version"],
            context_fingerprint=fingerprint,
            owner_resolution=snapshot["owner_resolution"],
            active_head_run_id=snapshot["active_head_run_id"],
        )
        return {**arguments, "preconditions": preconditions}


    def _prepare_analysis_loop_proposal_from_agent_arguments(
        self,
        *,
        chain_id: str,
        session_id: str,
        arguments: dict[str, Any],
        metadata: dict[str, Any] | None = None,
    ) -> tuple[ProposalRevision, dict[str, Any]]:
        """Create the typed OLS proposal from backend-resolved source facts.

        The generic ``model.rerun`` registry remains available for operations
        outside v1.7.2.  A conventional-to-clustered OLS request, however,
        must enter the Analysis Loop seam so its PlanDiff binding is present
        before confirmation.  The unified operation tool preserves exact-result selection
        before applying the common permission decision.
        """

        project_root = self.data_operation_project_root
        if project_root is None:
            raise ValueError("analysis_loop_project_root_unavailable")
        provider = self.context_provider
        inspect_node = getattr(provider, "inspect_node_context", None)
        if inspect_node is None:
            raise ValueError("analysis_loop_context_provider_unavailable")

        target = dict(arguments.get("target") or {})
        source_run_id = str(
            arguments.get("source_run_id") or target.get("run_id") or ""
        )
        source_node_ref = str(
            arguments.get("source_node_ref") or target.get("node_ref") or ""
        )
        requested_active_head = str(
            arguments.get("active_head_run_id")
            or (arguments.get("preconditions") or {}).get("active_head_run_id")
            or ""
        )
        cluster_variable = str(arguments.get("cluster_variable") or "")
        if not source_run_id or not source_node_ref:
            raise ValueError("analysis_loop_source_identity_required")
        if not cluster_variable:
            raise ValueError("analysis_loop_cluster_variable_required")

        active_head_run_id = self._resolve_chain_head(
            chain_id,
            requested_active_head,
        )
        if not active_head_run_id:
            raise ValueError("analysis_loop_active_head_required")

        snapshot = inspect_node(
            InspectNodeContextRequest(
                request_id=f"analysis-loop-proposal:{source_run_id}:{source_node_ref}",
                owner_run_id=source_run_id,
                op_node_id=source_node_ref,
                active_head_run_id=str(active_head_run_id),
            )
        )
        if snapshot.get("active_head_run_id") != active_head_run_id:
            raise ValueError("analysis_loop_active_head_context_mismatch")
        context_fingerprint = str(snapshot.get("context_fingerprint") or "")
        if not context_fingerprint:
            raise ValueError("analysis_loop_context_fingerprint_missing")
        command_context_fingerprint = (metadata or {}).get("context_fingerprint")
        if (
            command_context_fingerprint is not None
            and context_fingerprint != command_context_fingerprint
        ):
            raise ValueError("context_fingerprint_mismatch")

        from ..analysis_loop.lifecycle import create_analysis_loop_proposal
        from ..analysis_loop.resolver import resolve_analysis_loop_inputs
        from ..analysis_loop.storage import PlanDiffStore
        from ..services.rerun_service import saved_rerun_input_fingerprint

        resolved = resolve_analysis_loop_inputs(
            project_root,
            run_id=source_run_id,
            cluster_variable=cluster_variable,
        )
        if resolved.source.run_id != source_run_id:
            raise ValueError("analysis_loop_source_identity_mismatch")
        try:
            input_fingerprint = saved_rerun_input_fingerprint(project_root, source_run_id)
        except FileNotFoundError:
            # Registered result history can be inspected without legacy rerun inputs.
            input_fingerprint = None
        except (OSError, TypeError, ValueError) as exc:
            raise ToolVisibleError("MODEL_RERUN_SOURCE_UNAVAILABLE: The saved inputs cannot be verified.") from exc

        proposal = create_analysis_loop_proposal(
            orchestrator=self,
            chain_id=chain_id,
            session_id=session_id,
            command_id=(metadata or {}).get("command_id"),
            plan_store=PlanDiffStore(self.repository.root, create=False),
            source=resolved.source,
            intent={
                "action_id": "ols.use_clustered_covariance_v1",
                "patch": {
                    "covariance": "clustered",
                    "cluster_variable": cluster_variable,
                },
            },
            cluster_values=resolved.cluster_values,
            model_row_ids=resolved.model_row_ids,
            requested_result_id=target.get("result_id"),
            source_context_fingerprint=context_fingerprint,
            source_identity={
                "run_id": source_run_id,
                "node_ref": source_node_ref,
                "node_hash": str(snapshot.get("node_hash") or ""),
                "forest_node_key": str(snapshot.get("forest_node_key") or ""),
            },
            active_head_run_id=str(active_head_run_id),
            owner_resolution=str(snapshot.get("owner_resolution") or ""),
            rerun_input_fingerprint=input_fingerprint,
        )
        plan_store = PlanDiffStore(self.repository.root, create=False)
        packet = plan_store.get_terminal_packet(
            str(proposal.preconditions.get("plan_logical_key") or "")
        )
        if packet is None:
            raise ValueError("analysis_loop_plan_missing")

        source_facts = {
            "run_id": resolved.source.run_id,
            "status": resolved.source.status,
            "model": resolved.source.model,
            "covariance": resolved.source.covariance,
            "contract_version": resolved.source.contract_version,
            "result_ids": list(resolved.source.result_ids),
            "primary_estimand": (
                dict(resolved.source.primary_estimand)
                if resolved.source.primary_estimand is not None
                else None
            ),
            "analysis_row_count": len(resolved.source.analysis_row_ids),
        }
        return proposal, {
            "plan_diff": packet.plan_diff.to_dict(),
            "analysis_loop": {
                "status": "pending",
                "action_id": "ols.use_clustered_covariance_v1",
                "source": source_facts,
                "plan_diff": packet.plan_diff.to_dict(),
            },
        }


    def _canonicalize_proposal_arguments(
        self,
        operation_id: str,
        arguments: dict[str, Any],
        *,
        session_id: str,
        chain_id: str | None = None,
    ) -> dict[str, Any]:
        """Re-derive canonical target/precondition facts from the backend.

        Design §5.3: the model supplies references (run id + node ref +
        active head); the backend is the source of truth for node_hash,
        forest_node_key, fingerprint, and owner_resolution. The live DeepSeek
        smoke showed the model copying the UI forest-projection key
        (`<hash>::<node_id>`) into the proposal, which the rerun validator
        then correctly rejected at execution — canonicalize at creation so a
        confirmable proposal is executable. Without a context provider (pure
        contract tests) the arguments pass through unchanged.
        """
        from .export_operations import EXPORT_OPERATIONS, bind_export
        if operation_id in EXPORT_OPERATIONS:
            return bind_export(self.data_operation_project_root, arguments)
        if operation_id == "data.columns.cast":
            return self._canonicalize_data_columns_cast_arguments(arguments)
        if operation_id == "operation.multi_step":
            return self._bind_workflow_preconditions(
                self._canonicalize_workflow_arguments(arguments), session_id=session_id, chain_id=chain_id
            )
        if self.context_provider is None or operation_id not in {*RERUN_OPERATIONS, "graph.fork"}:
            return arguments
        inspect_node = getattr(self.context_provider, "inspect_node_context", None)
        if inspect_node is None:
            return arguments
        from .context_tools import InspectNodeContextRequest

        target = dict(arguments.get("target") or {})
        preconditions = dict(arguments.get("preconditions") or {})
        metadata = self.repository.get_metadata(session_id)
        chain_id = chain_id or metadata.get("chain_id")
        if isinstance(chain_id, str) and chain_id:
            try:
                preconditions["active_head_run_id"] = self._resolve_chain_head(
                    chain_id,
                    str(preconditions.get("active_head_run_id")),
                )
            except ChainHeadConflict as exc:
                from .tools import ToolVisibleError
                raise ToolVisibleError("ACTIVE_HEAD_MISMATCH: preconditions.active_head_run_id: " + str(exc)) from exc
        snapshot = inspect_node(
            InspectNodeContextRequest(
                request_id=f"propose:{target.get('run_id')}",
                owner_run_id=str(target.get("run_id")),
                op_node_id=str(target.get("node_ref")),
                active_head_run_id=str(preconditions.get("active_head_run_id")),
            )
        )
        target["node_hash"] = snapshot["node_hash"]
        target["forest_node_key"] = snapshot["forest_node_key"]
        preconditions["context_version"] = snapshot["context_version"]
        preconditions["context_fingerprint"] = snapshot["context_fingerprint"]
        preconditions["owner_resolution"] = snapshot["owner_resolution"]
        preconditions["active_head_run_id"] = snapshot["active_head_run_id"]
        if operation_id == "model.rerun":
            self._precheck_model_options(
                owner_run_id=str(target.get("run_id")),
                changes=arguments.get("changes"),
            )
        if operation_id == "graph.fork":
            current_leaf = metadata.get("leaf_entry_id")
            if not isinstance(current_leaf, str) or not current_leaf:
                raise ValueError("graph_fork_source_entry_missing")
            supplied_entry = target.get("source_session_entry_id")
            if supplied_entry is not None and str(supplied_entry) != current_leaf:
                raise ValueError("graph_fork_source_entry_not_current_leaf")
            target["source_session_entry_id"] = current_leaf
        return {**arguments, "target": target, "preconditions": preconditions}


    def _precheck_model_options(
        self, *, owner_run_id: str, changes: Any
    ) -> None:
        _precheck_model_options(
            owner_run_id=owner_run_id,
            changes=changes,
            context_provider=self.context_provider,
        )


    def tool_registry(self, chain_id: str) -> ToolRegistry:
        """Return the allowlisted Workbench tools scoped to one chain."""

        existing = self._tool_registries.get(chain_id)
        if existing is not None:
            return existing
        session_id, _agent = self._chain(chain_id)
        context_tools = ()

        def guard_read(name, arguments, context):
            from .permission_config import permitted_reads, read_policies
            from .prefetch_design import PROFILE_READERS
            from .request_details import DETAIL_TOOL

            required = (PROFILE_READERS if name == "inspect_operation_contract"
                        and arguments.get("include_data_schema") is True else {name})
            recall = name == DETAIL_TOOL and arguments.get("references")
            references = set(context.metadata.get("request_tool_names", ())) if recall else set()
            policies = read_policies(self.repository.root.parent, self.permission_rules)
            allowed = permitted_reads(policies, required | references)
            if missing := required - allowed:
                from .permissions import Mode, Outcome, PermissionClass, Request, decide

                denied = any(decide(Mode.ASK, Request(tool, PermissionClass.READ), policy).outcome == Outcome.DENY
                             for tool in missing for policy in policies)
                raise ToolPermissionError("Project permission required before reading " + ", ".join(sorted(missing)) + ".",
                                          denied=denied)
            if recall:
                context.metadata["request_tool_names"] = sorted(references & allowed)
            if context.metadata.get("discovery") or arguments.get("research_capability"):
                context.metadata["read_policies"] = policies

        if self.context_provider is not None:
            context_tools = self.context_provider.tool_definitions(
                chain_id=chain_id,
                session_id=session_id,
                operation_registry=self.operation_registry,
            )

        if self.repository.get_metadata(session_id)["role"] == "main":
            source_tools = {"list_project_datasets", "inspect_data_schema", "inspect_node_context", "inspect_operation_contract"}
            from .genesis_upload import tools_for
            context_tools = (*tools_for(self, session_id), *self.context_provider.global_tool_definitions(session_id=session_id),
                             *(tool for tool in context_tools if tool.tool_id in source_tools))

        async def run_operation(arguments: dict[str, Any], context) -> dict[str, Any]:
            from ..contracts.common.errors import OperationValidationError

            from ..data_operations.source_cache import workflow_source_scope

            workflow = arguments.get("operation_id") == "operation.multi_step" or "intent" in arguments or "fit_ref" in arguments
            try:
                with workflow_source_scope(enabled=workflow and self.execution_mode != "auto"):
                    return await _run_operation(arguments, context)
            except OperationValidationError as exc:
                note = self._validation_followup(str(exc), arguments, session_id)
                if note is None:
                    raise
                raise OperationValidationError(f"{exc} {note}") from exc

        async def _run_operation(arguments: dict[str, Any], context) -> dict[str, Any]:
            if context.session_id != session_id:
                raise ValueError("tool session is outside the registered chain scope")
            if "method_choice_reasons" in arguments and ("proposal_ref" in arguments or "plan_step_id" in arguments):
                raise ToolVisibleError("A prepared proposal already fixes its method choices.")
            plan_only = arguments.get("prepare_only") is True
            bound_proposal = None
            named_step = arguments.get("plan_step_id")
            if "proposal_ref" in arguments or named_step is not None:
                from .plans import PlanProposalRef
                from .plan_preflight import PlanBindingError, resolve_proposal

                if named_step is not None:
                    plan = self._current_plan(session_id)
                    step = next((s for s in plan.steps if s.step_id == named_step), None) if plan else None
                    if step is None or step.proposal_ref is None or step.status not in {"pending", "awaiting"}:
                        raise ToolVisibleError(_unrunnable_step_reason(plan, step, named_step))
                    ref = step.proposal_ref
                else:
                    ref = PlanProposalRef.from_dict(arguments["proposal_ref"])
                try:
                    bound_proposal = resolve_proposal(self.repository, session_id, ref)
                except PlanBindingError as exc:
                    raise ToolVisibleError(str(exc)) from exc
                if any(k in arguments and arguments[k] != getattr(bound_proposal, k)
                       for k in ("operation_id", "operation_version")):
                    raise ToolVisibleError("The supplied operation differs from the referenced proposal.")
                if "target" in arguments:
                    canonical = self._canonicalize_proposal_arguments(bound_proposal.operation_id, arguments,
                        session_id=session_id, chain_id=bound_proposal.chain_id)
                    if not plan_binding.matches_request(bound_proposal, canonical):
                        fields = ", ".join(plan_binding.request_differences(bound_proposal, canonical)) or "its fields"
                        raise ToolVisibleError(
                            f"The supplied request differs from the referenced proposal in {fields}. To run the "
                            "prepared step, send only plan_step_id or proposal_ref; to run a different request, "
                            "omit both and send the typed operation.")
                arguments = bound_proposal.to_dict()
            intent = arguments.get("intent")
            if intent is not None:
                if intent.get("design") == "compose":
                    from ..research_actions import workflow_allowed
                    from ..research_orchestration import operation_for
                    from .permission_config import read_policies

                    operations = [operation_for(goal["capability"]) for goal in intent["goals"]]
                    if not workflow_allowed(operations, read_policies(self.repository.root.parent, self.permission_rules)):
                        raise ToolPermissionError("Project permission required to compose the requested operations.")
                arguments = {"operation_id": "operation.multi_step", "target": arguments["source"], "preconditions": {},
                             "changes": {}, "evidence_refs": [], "expected_effect": [], "risks": []}
            fit_ref = arguments.get("fit_ref")
            if fit_ref is not None:
                command = context.metadata.get("command_id")
                offered = {tool["tool_id"] for tool in _agent.tools}
                resolve = getattr(_agent, "two_period_contract_target", None)
                target = resolve(command, offered) if command and resolve else None
                if not target:
                    raise ToolVisibleError("The fit reference is unavailable for this command and selected source.")
                target = {key: target[key] for key in ("run_id", "node_ref")}
                arguments = {"operation_id": "operation.multi_step", "target": target, "preconditions": {},
                             "changes": {"playbook": arguments["playbook"]}, "evidence_refs": [],
                             "expected_effect": ["Compare the four cell means and estimate the DID interaction."],
                             "risks": []}
            referenced = "request_ref" in arguments
            if referenced:
                from .operation_request_refs import resolve_completion_request
                arguments = resolve_completion_request(self, session_id=session_id, request_ref=arguments["request_ref"])
                bound_target, bound_preconditions = dict(arguments["target"]), dict(arguments["preconditions"])
            operation_id = str(arguments["operation_id"])
            contrast_digest = None
            playbook = arguments.get("changes", {}).get("playbook", {})
            if operation_id == "operation.multi_step" and playbook.get("id") == "logit_change_report":
                prefetch = getattr(_agent, "_probability_prefetch", None)
                arguments = expand_workflow_playbook(arguments, packet=prefetch[1] if prefetch else None)
                contrast_digest = arguments["preconditions"]["source_artifact_fingerprint"]
            bound_design = intent is not None or operation_id == "operation.multi_step" and playbook.get("id") == "two_group_two_period"
            if bound_proposal is not None:
                operation_chain = bound_proposal.chain_id
            else:
                if plan_only or bound_design:
                    run_id = arguments["target"]["run_id"]
                    if Path(run_id).name != run_id or run_id.startswith(".") or "\\" in run_id:
                        raise ToolVisibleError("Plan preparation needs a project run identifier.")
                operation_chain = self._operation_chain(session_id, arguments["target"])
                if plan_only or bound_design:
                    if not bound_design:
                        arguments = expand_workflow_playbook(arguments)
                    arguments = self._bind_plan_workflow_source(arguments, session_id, operation_chain)
                    if fit_ref is not None:
                        from .playbook_chains import verify_fit_reference
                        verify_fit_reference(self.repository, session_id, command, arguments, fit_ref)
                    if contrast_digest and arguments["preconditions"]["source_artifact_fingerprint"] != contrast_digest:
                        raise ToolVisibleError("The selected contrast source changed.")
                else:
                    arguments = self._canonicalize_proposal_arguments(
                        operation_id, arguments, session_id=session_id, chain_id=operation_chain,
                    )
            if referenced and (arguments["target"] != bound_target or arguments["preconditions"] != bound_preconditions):
                from .operation_request_refs import _fail
                raise _fail("canonical source or preconditions changed")
            metadata = context.metadata
            server_report = (referenced and metadata.get("completion_report") is True
                and [step["operation_id"] for step in arguments["changes"]["steps"]] == ["report.compose"])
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
            if bound_design:
                from ..research_intents import bind_workflow

                arguments, contrast_digest, frame = bind_workflow(arguments, intent, self.data_operation_project_root)
            denial = self._operation_policy_denial(arguments, allowed_operations=allowed_operations)
            if denial is not None:
                return denial
            if not referenced and bound_proposal is None:
                from .completion_method_choice import bind_declarations
                arguments = bind_declarations(self, session_id, arguments)
            if bound_proposal is None and not plan_only:
                bound_proposal = self._prepared_operation_for_request(session_id, arguments)
            if bound_design and (bound_proposal is not None or plan_only):
                del frame
            if bound_proposal is not None and not plan_only:
                return await self._run_bound_plan_proposal(bound_proposal, session_id, named_step=named_step,
                                                           server_report=server_report)
            if plan_only:
                from .plan_preflight import operation_ids
                from .plans import PlanProposalRef

                proposal = bound_proposal or self.admit_operation_request(OperationRequest.from_arguments(arguments),
                    chain_id=operation_chain, session_id=session_id, command_id=command_id,
                    invocation=invocation, plan_only=True).proposal
                plan_binding.remember_prepared(self.repository, proposal, self.plan_store.current(session_id))
                plan = plan_binding.bind_current(self.plan_store, proposal)
                ref = PlanProposalRef.of(proposal)
                step = next((s for s in plan.steps if s.proposal_ref == ref), None) if plan else None
                receipt = {"prepared": True, "proposal_ref": ref.to_dict(), "operation_ids": operation_ids(proposal)}
                if step or (plan is None and self.execution_mode != "auto"):
                    receipt.update(self._preparation_review(session_id, proposal, step=step,
                                                            completion=plan.completion if plan else None))
                else:
                    receipt["guidance"] = ("No step bound to this revision. A proposal_id is not a plan_step_id. "
                                           "Use update_plan to revise or add a matching step with this proposal_ref "
                                           "before requesting execution.")
                return receipt
            cluster_variable = self._clustered_analysis_loop_intent(arguments)
            if operation_id == "model.rerun" and cluster_variable is not None:
                proposal, details = self._prepare_analysis_loop_proposal_from_agent_arguments(
                    chain_id=operation_chain,
                    session_id=session_id,
                    arguments={
                        **arguments,
                        "source_run_id": arguments["target"]["run_id"],
                        "source_node_ref": arguments["target"]["node_ref"],
                        "active_head_run_id": arguments["preconditions"][
                            "active_head_run_id"
                        ],
                        "cluster_variable": cluster_variable,
                    },
                    metadata=metadata,
                )
                outcome = await self._run_or_await_confirmation(proposal, session_id=session_id)
                status = ("pending" if outcome.get("requires_confirmation") else
                          "denied" if outcome.get("denied") else
                          outcome.get("operation", {}).get("status", "failed"))
                return {**outcome, **details, "analysis_loop": {**details["analysis_loop"], "status": status}}
            if "result_id" in arguments["target"]:
                raise ToolVisibleError("target.result_id is only supported for the clustered OLS Analysis Loop")
            preconditions = dict(arguments["preconditions"])
            if is_rerun_operation(operation_id):
                preconditions.pop("rerun_input_fingerprint", None)
                input_fingerprint = self._preflight_model_rerun_declarations(
                    arguments, metadata_edit=operation_id == "metadata.edit"
                )
                if input_fingerprint is not None:
                    preconditions["rerun_input_fingerprint"] = input_fingerprint
            current_plan = None
            if operation_id == "operation.multi_step":
                if self.execution_mode == "auto":
                    current_plan = self._current_plan(session_id)
                    if current_plan is None or current_plan.status in {"draft", "needs_approval"}:
                        return dict(_AUTO_WORKFLOW_PLAN_REQUIRED)
                source_sha = contrast_digest
                checked = set()
                if not bound_design:
                    source_sha, frame, checked = self._preflight_workflow_columns(arguments)
                    if contrast_digest and source_sha != contrast_digest:
                        raise ToolVisibleError("The selected contrast source changed.")
                elif intent and intent.get("design") == "compose":
                    checked = {c["step_id"] for c in preconditions["research"]["input_checks"]
                               if c["status"] == "passed" or c["code"] == "UPSTREAM_SOURCE_PENDING"}
                if source_sha is not None:
                    preconditions["source_artifact_fingerprint"] = source_sha
                self._preflight_pack_steps(arguments, frame=frame, checked=checked)
                self._preflight_claimed_exclusions(arguments, self._latest_user_text(session_id), frame=frame)
                del frame
                if source_sha is not None and self.execution_mode == "ask":
                    steps = arguments["changes"]["steps"]
                    if any(s["spec"].get("result_refs") for s in steps) and (root := self.data_operation_project_root):
                        from .report_sources import check_report_references
                        check_report_references(root, steps)
            request = OperationRequest.from_arguments(
                {**arguments, "operation_id": operation_id, "preconditions": preconditions})
            if current_plan is not None:
                report_recovery = self._auto_plan_report_recovery(request, plan=current_plan, session_id=session_id)
                if report_recovery is not None:
                    return report_recovery
            if server_report and (pending := plan_binding.pending_report(self.repository, session_id, arguments)):
                return {"requires_confirmation": True, "proposal": pending.to_dict(),
                        "confirmation_reason": "This report already awaits your confirmation."}
            if previous := self.prior_fit_result(request, session_id, operation_chain):
                return previous
            receipt = self.admit_operation_request(
                request,
                chain_id=operation_chain,
                session_id=session_id,
                command_id=command_id,
                invocation=invocation, allowed_operations=allowed_operations,
            )
            proposal = receipt.proposal
            if previous := self.confirmed_fit_receipt(proposal):
                return previous
            outcome = await self._run_or_await_confirmation(proposal, session_id=session_id, server_report=server_report)
            if outcome.get("requires_confirmation"):
                plan_binding.bind_current(self.plan_store, proposal)
            return outcome

        async def update_plan(arguments: dict[str, Any], context) -> dict[str, Any]:
            from . import plans as plan_module
            from .plan_criteria import RequirementSpecError
            from .completion import source_receipt, validate_completion_evidence, CompletionEvidenceError
            from .completion_targets import contract_targets, plan_target_roles
            from .plan_preflight import PROJECT_OPERATION_DENIED, WORKFLOW_STEP_OPERATIONS_REQUIRED, check_plan
            from .task_requirements import enforce
            from dataclasses import replace

            if context.session_id != session_id:
                raise ValueError("tool session is outside the registered chain scope")
            preflight = None
            denied_steps = []
            missing_roles = None
            try:
                completion = arguments.get("completion")
                if completion is not None:
                    root = getattr(self.context_provider, "project_root", self.repository.root.parent)
                    given = completion["source"]
                    receipt = source_receipt(root, {"run_id": given["run_id"], "artifact_id": given["artifact_id"]})
                    if receipt is None and str(given["artifact_id"]).startswith("stage:"):
                        # A dataset node names its registered payload exactly (the graph owns the
                        # reference); "stage:cleaned" was refused and resent twice on 2026-11-08.
                        from ..data_operations.casts import dataset_node_artifact_id
                        resolved = dataset_node_artifact_id(root, given["run_id"], given["artifact_id"])
                        receipt = source_receipt(root, {"run_id": given["run_id"], "artifact_id": resolved}) if resolved else None
                        if receipt is not None:
                            from .tools import tool_note
                            tool_note(f"completion.source named the dataset node {given['artifact_id']}; it is bound "
                                      f"to that node's registered dataset artifact_id {resolved}.")
                    if receipt is None:
                        raise plan_module.PlanError(
                            f"completion source {given['run_id']}/{given['artifact_id']} is not a registered dataset; "
                            "name the cleaned dataset (for example artifact_id cleaned_dataset) of a run in this chain")
                    if given.get("sha256") not in (None, receipt["sha256"]):
                        from .tools import tool_note
                        wrong = sum(a != b for a, b in zip(str(given["sha256"]), receipt["sha256"]))
                        tool_note(f"completion.source.sha256 is bound from the registered dataset; the value given "
                                  f"differed in {wrong} of 64 characters and was not used.")
                    completion = {**completion, "source": receipt}
                    arguments = {**arguments, "completion": completion}
                known_operations = self.known_plan_operations()
                def revise(previous):
                    nonlocal preflight, denied_steps, missing_roles
                    effective_completion = completion if completion is not None else previous.completion if previous else None
                    if "steps" not in arguments and previous is not None:
                        # Omitted steps are kept, as an omitted question or criteria are: an update
                        # that sent only its completion was refused and resent whole (2026-11-08).
                        steps = previous.steps
                    elif "steps" not in arguments:
                        raise plan_module.PlanError("steps are required for a new plan")
                    else:
                        previous_steps = previous.steps if previous else ()
                        steps = plan_module.parse_steps(arguments["steps"], known_operations, previous_steps=previous_steps)
                        existing_ids = {s.step_id for s in previous_steps}
                        explicit = {s["step_id"].strip() for s in arguments["steps"] if "proposal_ref" in s}
                        if any(s.step_id not in existing_ids and s.step_id not in explicit for s in steps):
                            steps = plan_binding.bind_steps(steps, plan_binding.prepared_on_branch(self.repository, session_id, previous),
                                source=(effective_completion or {}).get("source"), excluded=explicit, existing_ids=existing_ids)
                    if 'completion_evidence' in arguments:
                        root = getattr(self.context_provider, 'project_root', self.repository.root.parent)
                        validate_completion_evidence(root, effective_completion, arguments['completion_evidence'])
                    requirements = self._bind_task_requirements(session_id, previous)
                    previous_targets = contract_targets(previous.completion) if previous and previous.completion else []
                    for target in contract_targets(completion):
                        if (requirements['status'] == 'verified' and target['estimand'] not in requirements['estimands']
                                and target not in previous_targets):
                            # A target is the person's requirement, not the Agent's choice: IV Auto
                            # (2026-10-31) volunteered ATE on an IV question, which no producer can
                            # certify, and spent all eight nudges on a requirement nobody had asked for.
                            raise plan_module.PlanError(
                                f"completion target {target['estimand']} was not requested by the person. Remove it and "
                                "state in your answer which quantity the method identifies under which assumptions.")
                    if completion is not None and requirements['status'] == 'verified':
                        named = contract_targets(completion)
                        requested = enforce({'scope': completion.get('scope', 'analysis'),
                            **({'targets': named} if len(named) > 1 else {'target': named[0]} if named else {}),
                            'status': 'requirements_met', 'missing': []}, requirements, source=completion['source'])
                        if previous is None and requested['missing'] == ['target:requested_estimand_unbound']:
                            missing_roles = plan_target_roles(requirements['estimands'], requirements.get('target_bindings', []))
                            raise plan_module.PlanError("target:requested_estimand_unbound. Bind every requested target.")
                        if requested['missing']:
                            raise plan_module.PlanError('Completion contract conflicts with the user request: '
                                + ', '.join(requested['missing']) + '. Keep the server-bound task requirements; only a human plan revision can narrow them.')
                    # A status update that leaves out the question or criteria keeps them:
                    # reading the omission as "now empty" made each such update a change
                    # of criteria needing approval again (paid fix2 round, panel, Auto).
                    question = (str(arguments["question"]).strip()[:1000] if "question" in arguments
                                else previous.question if previous is not None else "")
                    if "criteria" in arguments:
                        criteria, criteria_dropped = head((str(c)[:300] for c in arguments.get("criteria") or ()), 12)
                        if criteria_dropped:
                            from .tools import tool_note
                            tool_note(f"A plan keeps at most 12 criteria; the last {criteria_dropped} were not kept.")
                    else:
                        criteria = list(previous.criteria) if previous is not None else []
                    basis = previous
                    if (previous is not None and previous.completion is not None and completion is not None
                            and previous.completion.get('scope') == 'question'
                            and completion.get('scope', 'analysis') == 'analysis'
                            and requirements['status'] == 'verified' and requirements['scope'] == 'analysis'
                            and {k: v for k, v in previous.completion.items() if k not in {'scope', 'playbooks'}}
                                == {k: v for k, v in completion.items() if k not in {'scope', 'playbooks'}}):
                        # A real user expanded the task. Draft the stronger contract;
                        # preserve source/target and retire the old approval/evidence.
                        basis = replace(previous, completion=completion, completion_evidence=None,
                                        status='needs_approval' if previous.approved_version is not None else 'draft')
                    allowed_classes = arguments.get("allowed_classes")
                    if self.execution_mode == "auto" and (previous is None or previous.status == "draft"):
                        # Show the classes the concrete steps need before the person approves the draft.
                        allowed_classes = self._auto_draft_classes(steps)
                    plan = plan_module.merge(
                        basis,
                        question=question,
                        criteria=criteria,
                        steps=steps,
                        budget={k: int(v) for k, v in (arguments.get("budget") or {}).items()
                                if k in {"steps", "wall_s", "inferential"} and str(v).isdigit()},
                        allowed_classes=allowed_classes,
                        completion=arguments.get("completion"),
                        completion_evidence=arguments.get("completion_evidence"),
                    )
                    plan = replace(plan, task_requirements=requirements)
                    if not plan.question:
                        raise plan_module.PlanError("question is required")
                    has_bound_steps = any(step.proposal_ref is not None for step in plan.steps)
                    ask_rules = self.permission_rules if self.execution_mode == "ask" else None
                    if self.execution_mode == "auto" or has_bound_steps or (ask_rules and ask_rules.deny):
                        report = check_plan(self.data_operation_project_root or self.repository.root.parent,
                                            self.repository, session_id, plan, registry=self.operation_registry,
                                            rules=ask_rules if not has_bound_steps else None)
                        checks = [(step["step_id"], check) for step in report["steps"] for check in step["checks"]
                                  if check["status"] == "blocked"]
                        denied_steps = [{"step_id": step_id, "code": check["code"], "operation_id": check["operation_id"],
                                         "message": check["message"]} for step_id, check in checks
                                        if check["code"] == PROJECT_OPERATION_DENIED]
                        if self.execution_mode == "auto":
                            if any(check["code"] == WORKFLOW_STEP_OPERATIONS_REQUIRED for _, check in checks):
                                raise plan_module.PlanError(
                                    "operation.multi_step wraps a workflow. Fill operation_ids with the actual "
                                    "workflow step operation IDs from changes.steps. To bind exact parameters, "
                                    "use the operation_ids returned by run_operation with prepare_only. "
                                    "Project rules apply to each step."
                                )
                            if denied_steps:
                                operations = ", ".join(dict.fromkeys(item["operation_id"] for item in denied_steps))
                                raise plan_module.PlanError(
                                    f"The current project rules deny the planned operations: {operations}. "
                                    "Revise the plan around an allowed method only if it answers the question."
                                )
                        if denied_steps or has_bound_steps:
                            other_blockers = [{"step_id": step_id, "message": check["message"]}
                                              for step_id, check in checks if check["code"] != PROJECT_OPERATION_DENIED]
                            shown_blockers, blockers_omitted = head(other_blockers, 5)
                            preflight = {"status": report["status"], "blockers": denied_steps + shown_blockers,
                                         **({"blockers_omitted": blockers_omitted} if blockers_omitted else {})}
                    if (previous is not None and previous.approved_version is not None
                            and plan.question != previous.question):
                        from ..analysis_ledger import record_plan_event_once

                        project_root = getattr(self.context_provider, "project_root", None)
                        if project_root is None:
                            raise plan_module.PlanError("a project is required to record a question change")
                        intent = record_plan_event_once(project_root, session_id=session_id, event_type="question_change",
                                                        plan_snapshot=plan.to_dict())
                        plan = plan_module.Plan.from_dict(intent["plan_snapshot"])
                    return plan
                plan = self.plan_store.update(session_id, revise)
            except CompletionEvidenceError as exc:
                return {'saved': False, 'error': str(exc), 'error_code': exc.code,
                        'evidence_corrections': exc.corrections,
                        'guidance': 'The rejected bindings were not saved. Copy exact registered completion_ref values; '
                                    'keep existing results and recheck completion after correcting the plan.'}
            except plan_module.PlanError as exc:
                if denied_steps:
                    return {"saved": False, "error": str(exc), "preflight": {"status": "blocked", "blockers": denied_steps},
                            "guidance": "Revise the denied steps. Approval cannot override project policy."}
                if missing_roles:
                    return {"saved": False, "error": str(exc), "update_plan": missing_roles,
                            "guidance": "Resubmit the full plan with these bindings. Keep the requested scope, "
                                        "sample and method unchanged. Ask the user if a role is ambiguous."}
                if isinstance(exc.__cause__, RequirementSpecError):
                    from .contract_help import help_for

                    allowed = context.metadata.get("allowed_operations", ("model.rerun",))
                    rerun = ("v1" in self.operation_registry.versions("model.rerun")
                             and "model.rerun" in (allowed or ())
                             and not self._operation_policy_denial({"operation_id": "model.rerun", "changes": {}}))
                    return {"saved": False, "error": str(exc), "error_code": "PLAN_REQUIREMENT_INVALID",
                            "path": exc.__cause__.path,
                            "guidance": "Correct the indicated specification. Preserve the requested method, "
                                        "sample and inference. If unavailable, report the limitation."
                                        + help_for(str(exc), allow_rerun=rerun)}
                return {"saved": False, "error": str(exc),
                        "guidance": "The rejected change was not applied. Follow the error; if it requires a "
                                    "human revision, pause for takeover rather than retrying the same change."}
            needs_person = (self.execution_mode == "auto" and plan.status in {"draft", "needs_approval"}
                            and (preflight is None or preflight["status"] != "blocked"))
            reopened = plan.status == "needs_approval" and plan.approved_version is not None
            recovery = None
            if ({item["operation_id"] for item in denied_steps} == {"model.genesis"}
                    and not plan.completion and not any(step.proposal_ref for step in plan.steps)):
                recovery = self._ask_plan_refit_recovery(chain_id, context.metadata)
            method_guidance = None
            actions = {}
            if self.execution_mode == "ask" and plan.status in {"draft", "needs_approval"}:
                from .completion_probability import draft_method_guidance
                from ..research_actions import plan_actions
                method_guidance = draft_method_guidance(plan, known_operations)
                if context.metadata.get("discovery") and not preflight and not method_guidance:
                    actions = plan_actions(plan, context, _agent.tool_runtime)
            return {
                "saved": True,
                **actions,
                **({"method_guidance": method_guidance} if method_guidance else {}),
                **({"recovery": recovery} if recovery else {}),
                **({"preflight": preflight} if preflight is not None else {}),
                "plan": plan_tool_view(plan.to_dict()),
                "update_hint": ("Update plan.steps. plan.step_state is read-only. For new proposals omit plan_step_id. "
                                "Send it alone only for a step already bound to a prepared proposal."),
                **({"approval_reopened": (
                    "The approved plan's question, criteria, budget or allowed kinds changed, so it needs the "
                    "person's approval again, and the change is recorded. Question and criteria are fixed "
                    "once approved: to record progress, send update_plan without them.")} if reopened else {}),
                **({"requires_confirmation": True, "awaiting": "plan_approval"} if needs_person else {}),
                "guidance": (
                    "Revise the listed steps before proposing them. Project policy denies these operations; "
                    "person approval cannot override the denial. Choose an allowed method only if it answers the question."
                    if denied_steps else
                    "The plan contains a blocked parameter or source check. Correct the exact proposal and "
                    "update its binding before requesting plan approval."
                    if preflight and preflight["status"] == "blocked" else
                    "The plan is shown to the person, who approves it before anything in it runs. End your turn "
                    "with a short summary of the plan; you will be resumed after the approval."
                    if needs_person else
                    "The plan is shown to the person. Carry it out step by step; update it (statuses, new steps) "
                    "as results come in."
                ),
            }


        def plan_analysis(arguments, context):
            from .planning.agent_phase import create_phase

            if context.session_id != session_id:
                raise ValueError("tool session is outside the registered chain scope")
            core = self._chain(chain_id)[1]
            phase = create_phase(core=core, orchestrator=self, chain_id=chain_id, arguments=arguments)
            core.enter_phase(phase)
            return {"phase_started":True, "episode_id":phase.episode_id}

        def inspect_analysis_completion(arguments, context):
            if context.session_id != session_id:
                raise ValueError("tool session is outside the registered chain scope")
            result = self._completion_check(session_id, suggest=True)
            from .operation_request_refs import offer_completion_requests
            result = offer_completion_requests(self, session_id=session_id, result=result, metadata=context.metadata)
            if "source" in arguments:
                from .completion import source_receipt
                root = getattr(self.context_provider, "project_root", self.repository.root.parent)
                source = {key: arguments["source"][key] for key in ("run_id", "artifact_id")}
                result["source"] = source_receipt(root, source)
                given = arguments["source"].get("sha256")
                if given and isinstance(result["source"], dict) and result["source"].get("sha256") not in (None, given):
                    from .tools import tool_note
                    tool_note("source.sha256 differs from the verified dataset; use the sha256 returned here.")
            return result

        from .export_operations import proposal_tool
        from .delegation import delegation_tool
        plan = self._current_plan(session_id)
        if plan is not None and plan.approved_version is not None and plan.status in {"approved", "completed"}:
            context_tools = (*context_tools, delegation_tool(self, session_id, _agent, run_operation))
        return build_chain_tool_registry(
            read_guard=guard_read,
            context_tools=(proposal_tool(tool, run_operation, lambda: self._resolve_chain_head(chain_id, None))
                           for tool in context_tools),
            proposal_tool_schema=lambda: self.operation_registry.proposal_tool_schema(),
            update_plan=update_plan,
            run_operation=run_operation,
            plan_analysis=plan_analysis,
            inspect_analysis_completion=inspect_analysis_completion,
            normalize_target=lambda arguments: self._run_target_recorded(self._without_completed_dependencies(
                normalize_operation_target(self.operation_registry,
                    plan_binding.normalize_legacy_selector(self.repository, session_id, arguments)),
                session_id=session_id, chain_id=chain_id)),
        )

    def _without_completed_dependencies(self, arguments: dict[str, Any], *, session_id: str,
                                        chain_id: str) -> dict[str, Any]:
        from .validation_followups import reading_completed_output, without_completed_dependencies

        from functools import cache

        from .workflow_contracts import STEP_PRODUCES_DATASET

        @cache
        def finished():
            completed: set[str] = set()
            tables: dict[str, set[tuple[str, str]]] = {}
            unavailable: set[str] = set()
            for record in self.operation_store.list_records():
                if record.status != "completed" or record.chain_id != chain_id or record.agent_session_id != session_id:
                    continue
                states = ((record.outputs or {}).get("workflow_state") or {}).get("steps") or {}
                if not states:
                    continue
                steps = (getattr(record, "changes", None) or {}).get("steps") or ()
                declared = {step.get("step_id"): step.get("operation_id") for step in steps if isinstance(step, dict)}
                run_id = (getattr(record, "target", None) or {}).get("run_id")
                for step_id, state in states.items():
                    if not isinstance(state, dict) or state.get("status") != "completed":
                        continue
                    completed.add(step_id)
                    binding = state.get("produced_dataset")
                    node = binding.get("node_ref") if isinstance(binding, dict) else None
                    producer = declared.get(step_id) in STEP_PRODUCES_DATASET
                    if ((producer or step_id not in declared) and isinstance(node, str) and node
                            and isinstance(run_id, str) and run_id and binding.get("run_id", run_id) == run_id):
                        tables.setdefault(step_id, set()).add((run_id, node))
                    else:
                        unavailable.add(step_id)
                        if producer or binding is not None:
                            tables.setdefault(step_id, set())
            for step_id in unavailable.intersection(tables):
                tables[step_id] = set()
            return completed, tables

        def produced():
            return finished()[1]

        return without_completed_dependencies(reading_completed_output(arguments, produced),
                                              lambda: finished()[0], produced)

    def _run_target_recorded(self, arguments: dict[str, Any]) -> dict[str, Any]:
        """An operation on a whole run (variable metadata) is recorded from the run's record node.

        The Variable view never asks which node; the Agent named a data node and was refused 21 times in the
        live audit. Any node of the run means the run, so the target becomes the node the view uses.
        """
        from ..services.rerun_service import run_record_node
        from .tools import tool_note

        target = arguments.get("target")
        root = self.data_operation_project_root
        try:
            definition = self.operation_registry.require(str(arguments.get("operation_id")))
        except Exception:
            return arguments
        if (not definition.targets_run or root is None or not isinstance(target, dict)
                or not isinstance(target.get("run_id"), str) or not isinstance(target.get("node_ref"), str)):
            return arguments
        try:
            node = run_record_node(root, target["run_id"])
        except (FileNotFoundError, ValueError):
            return arguments
        if node is None or node == target["node_ref"]:
            return arguments
        tool_note(f"{definition.operation_id} applies to the whole run; recorded from {node}, as the Variable view "
                  f"does (given {target['node_ref']}).")
        return {**arguments, "target": {**target, "node_ref": node}}

    def _validation_followup(self, message: str, arguments: dict[str, Any], session_id: str) -> str | None:
        """Add what this session's record shows about a refused workflow: the proposal an earlier step is in."""

        from .validation_followups import earlier_step_note, unknown_step_ids

        if unknown_step_ids(message):
            return earlier_step_note(message, self.proposal_store.latest_revisions_for_session(session_id),
                                     self.proposal_store.latest_status)
        return None

    def _bind_plan_workflow_source(self, arguments, session_id, chain_id):
        from .operation_handlers.proposal_arguments import _workflow_dataset_node
        from .plan_preflight import PlanBindingError, registered_workflow_source
        from .plans import MAX_STEPS

        root = self.data_operation_project_root
        if root is None or arguments["operation_id"] != "operation.multi_step":
            raise ToolVisibleError("Plan preparation requires a project dataset workflow.")
        if len(arguments["changes"].get("steps", ())) > MAX_STEPS:
            raise ToolVisibleError(f"A plan-bound workflow can contain at most {MAX_STEPS} workflow steps.")
        target = dict(arguments["target"])
        try:
            if "steps" in arguments["changes"]:
                target["node_ref"] = _workflow_dataset_node(root, target["run_id"], target["node_ref"])
            source = registered_workflow_source(root, target)
        except (KeyError, OSError, TypeError, ValueError) as exc:
            reason = str(exc) if isinstance(exc, PlanBindingError) else "Inspect the dataset and select a registered source."
            raise ToolVisibleError(f"PLAN_SOURCE_UNAVAILABLE: {reason}") from exc
        if target.get("artifact_id") not in (None, source.artifact_id):
            from .tools import tool_note

            tool_note("The source artifact was bound from the selected dataset node. Inspect its registered identity.")
        target["artifact_id"] = source.artifact_id
        bound = self._bind_workflow_preconditions({**arguments, "target": target}, session_id=session_id, chain_id=chain_id)
        return {**bound, "preconditions": {**bound["preconditions"], "source_artifact_fingerprint": source.sha256}}

    def _prepared_operation_for_request(self, session_id, arguments):
        from .plan_preflight import PlanBindingError, operation_ids, resolve_proposal

        plan = self._current_plan(session_id)
        if plan is None:
            return None
        operations = sorted(operation_ids(OperationRequest.from_arguments(arguments)))
        matches = []
        for step in plan.steps:
            if (step.proposal_ref is None or step.status not in {"pending", "awaiting"}
                    or sorted(step.operation_ids) != operations):
                continue
            try:
                proposal = resolve_proposal(self.repository, session_id, step.proposal_ref)
            except PlanBindingError:
                continue
            if plan_binding.matches_request(proposal, arguments):
                matches.append(proposal)
        return matches[0] if len(matches) == 1 else None

    def _check_prepared_request(self, session_id, proposal, *, step=None, completion=None, bounded=False):
        """The review and activation paths share checks, never a previous check's authority."""
        from .plan_preflight import check_step, operation_ids
        from .plans import PlanProposalRef, PlanStep

        if step is None:
            step = PlanStep("prepared", "Prepared operation", tuple(operation_ids(proposal)),
                            proposal_ref=PlanProposalRef.of(proposal))
        root = self.data_operation_project_root or self.repository.root.parent
        cache = {}
        check = check_step(root, self.repository, session_id, step, registry=self.operation_registry,
                           cache=cache, completion=completion)
        if check["status"] != "blocked" and proposal.operation_id == "operation.multi_step":
            frame = next((table for source, table in cache.items() if source.view() == check.get("source")), None)
            if frame is not None or not bounded:
                self._preflight_claimed_exclusions(proposal.to_dict(), self._latest_user_text(session_id), frame=frame)
        return check

    def _preparation_review(self, session_id, proposal, *, step, completion):
        """Show bounded validation results without activating the prepared revision."""
        from ..contracts.common.errors import OperationValidationError

        try:
            check = self._check_prepared_request(session_id, proposal, step=step, completion=completion, bounded=True)
        except OperationValidationError as exc:
            check = {"status": "blocked", "checks": [{"status": "blocked", "message": str(exc)}]}
        status = check["status"]
        binding = {"plan_step_id": step.step_id} if step else {}
        if status == "blocked":
            reason = next(item["message"] for item in check["checks"] if item["status"] == "blocked")
            repair = ("Prepare a corrected request and revise this plan step with the new proposal_ref."
                      if step else "Revise the typed request before submitting it for review.")
            return {**binding, "preflight": {"status": status},
                    "guidance": f"Blocked. Do not run this revision. {repair} {reason}"}
        pending = sorted({item["code"] for item in check["checks"] if item["status"] == "deferred"})
        guidance = (f"Run the prepared step with run_operation arguments {json.dumps(binding)} "
                    "and no other field, under normal permissions." if step else
                    "Prepared only. A proposal_id is not a plan_step_id. For review send the typed request "
                    "without prepare_only. Deferred checks still apply.")
        return {**binding, "preflight": {"status": status, "deferred": pending}, "guidance": guidance}

    async def _run_bound_plan_proposal(self, proposal, session_id, *, named_step=None, server_report=False):
        from .operation_requests import publish
        from .plan_preflight import operation_ids
        from .plans import PlanProposalRef

        plan = (self._current_plan(session_id) if named_step is not None
                else plan_binding.bind_current(self.plan_store, proposal))
        ref = PlanProposalRef.of(proposal)
        step = next((item for item in (plan.steps if plan else ()) if item.proposal_ref == ref), None)
        if named_step is not None and (step is None or step.step_id != named_step):
            raise ToolVisibleError("The selected plan step changed. Review the current plan before running it.")
        if plan is None and self.execution_mode == "auto":
            return dict(_AUTO_WORKFLOW_PLAN_REQUIRED)
        if plan is not None and (step is None or step.status in {"done", "skipped", "failed"}):
            return {"executed": False, "needs_plan_step": True, "operation_ids": operation_ids(proposal),
                    "guidance": "Declare one open step for these operations or submit a new typed request for review."}
        check = self._check_prepared_request(session_id, proposal, step=step, completion=plan.completion if plan else None)
        if check["status"] == "blocked":
            reason = next(item["message"] for item in check["checks"] if item["status"] == "blocked")
            raise ToolVisibleError(f"PLAN_PREFLIGHT_BLOCKED: {reason}")
        if (proposal.operation_id == "operation.multi_step" and self.execution_mode == "auto"
                and plan.status in {"draft", "needs_approval"}):
            return dict(_AUTO_WORKFLOW_PLAN_REQUIRED)
        try:
            active = self.proposal_store.activate_plan_proposal(proposal)
        except ProposalConfirmationError as exc:
            raise ToolVisibleError(str(exc)) from exc
        if proposal.status == "plan_prepared":
            publish(active, repository=self.repository, events=self.events, activation=True)
        return await self._run_or_await_confirmation(active, session_id=session_id, checked_plan=plan,
                                                     bound_preflight_ready=check["status"] == "ready", server_report=server_report)


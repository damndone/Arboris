"""orchestration tools: methods over the existing shared state."""
from __future__ import annotations
import json
import re
from functools import partial
from pathlib import Path
from typing import Any
from .chains import ChainHeadConflict, ChainHeadUnavailable
from .playbook_chains import expand_workflow_playbook
from . import plan_binding
from .operation_submissions import OperationSubmission, _AUTO_WORKFLOW_PLAN_REQUIRED
from .operations import RERUN_OPERATIONS
from .proposals import ProposalConfirmationError, ProposalRevision
from .tools import ToolPermissionError, ToolRegistry, ToolVisibleError
from .toolsets import build_chain_tool_registry
from .plan_updates import update_analysis_plan
from .operations import normalize_operation_target
from .operation_handlers.proposal_arguments import _canonicalize_data_columns_cast_arguments, _canonicalize_workflow_arguments, _precheck_model_options, _clustered_analysis_loop_intent

def _opened_child_chain(record: dict[str, Any]) -> bool:
    """The operation put its run on a child chain of its own, so the conversation's chain head did not move."""
    execution = record.get("execution") or {}
    bindings = execution.get("bindings") or {}
    return any(isinstance(value, str) and value for value in (execution.get("child_chain_id"), bindings.get("child_chain_id")))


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

    def _bind_model_references(self, arguments: dict[str, Any], *, session_id: str,
                               chain_id: str | None) -> dict[str, Any]:
        """Bind each model reference only one fit of this workflow or conversation can mean."""
        from functools import cache
        from .model_ref_binding import bind_model_references, earlier_model_branches, refuse_earlier_branch_readers

        changes = arguments.get("changes")
        steps = changes.get("steps") if isinstance(changes, dict) else None
        root = self.data_operation_project_root
        if not isinstance(steps, list) or root is None:
            return arguments

        @cache
        def earlier():
            return earlier_model_branches(root, chain_id=chain_id or self._session_chain(session_id), session_id=session_id)

        refuse_earlier_branch_readers(steps, earlier)
        bound = bind_model_references(steps, project_root=root, target_run_id=(arguments.get("target") or {}).get("run_id"),
                                      earlier=earlier)
        return {**arguments, "changes": {**changes, "steps": bound}}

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
        cluster_variable: str,
        review=None,
        metadata: dict[str, Any] | None = None,
    ) -> tuple[ProposalRevision, dict[str, Any]]:
        """Use only the node context verified for this submission."""
        from ..analysis_loop.lifecycle import propose_clustered_rerun

        if self.data_operation_project_root is None or not callable(getattr(self.context_provider, "inspect_node_context", None)):
            raise ValueError("analysis_loop_context_provider_unavailable")
        conditions = arguments["preconditions"]
        fingerprint = conditions.get("context_fingerprint")
        if not fingerprint or (metadata or {}).get("context_fingerprint") not in (None, fingerprint):
            raise ValueError("context_fingerprint_mismatch")
        proposal, plan, source = propose_clustered_rerun(
            self, chain_id=chain_id, session_id=session_id, command_id=(metadata or {}).get("command_id"),
            target=arguments["target"], preconditions=conditions, cluster_variable=cluster_variable, review=review,
        )
        facts = {
            "run_id": source.run_id, "status": source.status, "model": source.model, "covariance": source.covariance,
            "contract_version": source.contract_version, "result_ids": list(source.result_ids),
            "primary_estimand": dict(source.primary_estimand) if source.primary_estimand is not None else None,
            "analysis_row_count": len(source.analysis_row_ids),
        }
        return proposal, {"plan_diff": plan, "analysis_loop": {
            "status": "pending", "action_id": "ols.use_clustered_covariance_v1", "source": facts, "plan_diff": plan,
        }}

    def _canonicalize_proposal_arguments(
        self,
        operation_id: str,
        arguments: dict[str, Any],
        *,
        session_id: str,
        chain_id: str | None = None,
        source=None,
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
            self._check_seen_head(arguments, session_id=session_id, chain_id=chain_id)
            return self._canonicalize_data_columns_cast_arguments(arguments)
        if operation_id == "operation.multi_step":
            return self._bind_workflow_preconditions(
                self._bind_model_references(self._canonicalize_workflow_arguments(arguments),
                                            session_id=session_id, chain_id=chain_id),
                session_id=session_id, chain_id=chain_id,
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
                raise ToolVisibleError("ACTIVE_HEAD_MISMATCH: preconditions.active_head_run_id: " + str(exc)) from exc
        snapshot = inspect_node(
            InspectNodeContextRequest(
                request_id=f"propose:{target.get('run_id')}",
                owner_run_id=str(target.get("run_id")),
                op_node_id=str(target.get("node_ref")),
                active_head_run_id=str(preconditions.get("active_head_run_id")),
            )
        )
        if snapshot.get("active_head_run_id") != preconditions.get("active_head_run_id"):
            raise ToolVisibleError("ACTIVE_HEAD_MISMATCH: Inspect the current chain head before proposing an edit.")
        target["node_hash"] = snapshot["node_hash"]
        target["forest_node_key"] = snapshot["forest_node_key"]
        preconditions["context_version"] = snapshot["context_version"]
        preconditions["context_fingerprint"] = snapshot["context_fingerprint"]
        preconditions["owner_resolution"] = snapshot["owner_resolution"]
        preconditions["active_head_run_id"] = snapshot["active_head_run_id"]
        if operation_id == "model.rerun" and source is None:
            self._precheck_model_options(
                owner_run_id=str(target.get("run_id")),
                changes=arguments.get("changes"), source=source,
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
        self, *, owner_run_id: str, changes: Any, source=None
    ) -> None:
        _precheck_model_options(
            owner_run_id=owner_run_id,
            changes=changes,
            context_provider=self.context_provider, source=source,
        )

    def _check_project_target(self, session_id, run_id):
        if session_id != self.main_session_id or not getattr(self, "_main_focus", None):
            return
        active = self._main_focus.get("run_id")
        if not run_id or run_id == active:
            return
        name = rf"(?<![A-Za-z0-9_.-]){re.escape(run_id)}(?![A-Za-z0-9_-]|\.[A-Za-z0-9])"
        if not re.search(name, self._latest_user_text(session_id)):
            from ..refusals import refuse

            other = f"ask the person to select {run_id} or write its id in a message"
            raise refuse(ToolVisibleError,
                f"ACTIVE_RUN_REQUIRED: the person has {f'run {active}' if active else 'no run'} selected. {run_id} can be "
                "changed only after the person selects it or writes its id in a message; a tool call cannot do either.",
                decide=(f"If {active} holds the data this step needs, send the step again with run_id {active}. "
                        f"If only {run_id} holds it, do not substitute: {other}.") if active else f"Stop here and {other}.")

    def tool_registry(self, chain_id: str) -> ToolRegistry:
        """Return the allowlisted Workbench tools scoped to one chain."""

        existing = self._tool_registries.get(chain_id)
        if existing is not None:
            return existing
        session_id, _agent = self._chain(chain_id)
        context_tools = ()
        active = None
        provider = self.context_provider
        if self.repository.get_metadata(session_id)["role"] == "main":
            from .context import latest_focus
            from .context_tools_support.registration import at_project_focus
            from .genesis_upload import tools_for

            if provider is None:
                raise ValueError("The main session requires a project context provider")
            self._main_focus = latest_focus(self.repository, session_id)
            active = (self._main_focus or {}).get("run_id")
            context_tools = (
                *tools_for(self, session_id),
                *provider.global_tool_definitions(session_id=session_id, notebook_service=self.notebook_service),
                *provider.tool_definitions(chain_id=chain_id, session_id=session_id,
                                           operation_registry=self.operation_registry, scope="focused" if active else "project"),
            )
            if self._main_focus:
                guard = partial(self._check_project_target, session_id)
                context_tools = tuple(at_project_focus(tool, self._main_focus, guard, self.repository.root.parent)
                                      for tool in context_tools)
        elif provider is not None:
            context_tools = provider.tool_definitions(chain_id=chain_id, session_id=session_id,
                                                      operation_registry=self.operation_registry)

        async def run_operation(arguments: dict[str, Any], context) -> dict[str, Any]:
            from ..contracts.common.errors import OperationValidationError
            from ..data_operations.source_cache import workflow_source_scope
            from .workflow_contracts import workflow_compilation

            workflow = arguments.get("operation_id") == "operation.multi_step" or "intent" in arguments or "fit_ref" in arguments
            try:
                with workflow_compilation(), workflow_source_scope(enabled=workflow and self.execution_mode != "auto"):
                    output = await OperationSubmission(self, session_id, _agent, context).submit(arguments)
                    if session_id == self.main_session_id and (run := context.metadata.get("operation_run_id")):
                        from .context import result_runs

                        runs = result_runs(output, run)
                        scope = {"run_id": runs[0]} if len(runs) == 1 else {"run_ids": runs}
                        return {**scope, **output}
                    return output
            except OperationValidationError as exc:
                note = self._validation_followup(str(exc), arguments, session_id, context.metadata)
                if note is None:
                    raise
                raise OperationValidationError(f"{exc} {note}") from exc

        from .export_operations import proposal_tool
        from .delegation import delegation_tool
        from .step_lines import with_step_lines
        plan = self._current_plan(session_id)
        if plan is not None and plan.approved_version is not None and plan.status in {"approved", "completed"}:
            context_tools = (*context_tools, delegation_tool(self, session_id, _agent, run_operation))
        return build_chain_tool_registry(
            read_guard=self._guard_tool_read,
            context_tools=(proposal_tool(tool, run_operation, lambda: active or self._resolve_chain_head(chain_id, None))
                           for tool in context_tools),
            proposal_tool_schema=lambda: self.operation_registry.proposal_tool_schema(),
            update_plan=partial(update_analysis_plan, self, session_id, chain_id, _agent),
            run_operation=run_operation,
            plan_analysis=partial(self._start_analysis_planning, session_id, chain_id),
            revalidate_option=partial(self._revalidate_notebook_option, session_id, chain_id),
            inspect_analysis_completion=partial(self._inspect_completion, session_id),
            normalize_target=lambda arguments: self._run_target_recorded(self._without_completed_dependencies(
                self._run_node_target(normalize_operation_target(self.operation_registry,
                    plan_binding.normalize_legacy_selector(self.repository, session_id, with_step_lines(arguments)))),
                session_id=session_id, chain_id=chain_id)),
        )

    def _guard_tool_read(self, name, arguments, context):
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

    def _start_analysis_planning(self, session_id, chain_id, arguments, context):
        from .planning.agent_phase import create_phase

        if context.session_id != session_id:
            raise ValueError("tool session is outside the registered chain scope")
        core = self._chain(chain_id)[1]
        phase = create_phase(core=core, orchestrator=self, chain_id=chain_id, arguments=arguments)
        core.enter_phase(phase)
        return {"phase_started":True, "episode_id":phase.episode_id}

    def _revalidate_notebook_option(self, session_id, chain_id, arguments, context):
        from ..notebook import NotebookService
        from .notebook.agent_bridge import revalidate_published_option

        if context.session_id != session_id:
            raise ValueError("tool session is outside the registered chain scope")
        service = self.notebook_service or NotebookService(self.repository.root.parent)
        return revalidate_published_option(service, self, session_id=session_id, proposal_id=arguments["proposal_id"],
                                           model_id=self._chain(chain_id)[1].model_name)

    def _inspect_completion(self, session_id, arguments, context):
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

    def _without_completed_dependencies(self, arguments: dict[str, Any], *, session_id: str,
                                        chain_id: str) -> dict[str, Any]:
        from .validation_followups import (model_owner_from_dependencies, reading_completed_output,
                                           without_completed_dependencies)

        from functools import cache

        from ..repository.operation_records import completed_steps
        from .workflow_contracts import STEP_PRODUCES_DATASET

        @cache
        def finished():
            completed: set[str] = set()
            tables: dict[str, set[tuple[str, str]]] = {}
            saved: dict[str, set[str]] = {}
            unavailable: set[str] = set()
            for record in self.operation_store.list_records():
                if record.chain_id != chain_id or record.agent_session_id != session_id:
                    continue
                states = completed_steps(record)
                if not states:
                    continue
                steps = (getattr(record, "changes", None) or {}).get("steps") or ()
                declared = {step.get("step_id"): step.get("operation_id") for step in steps if isinstance(step, dict)}
                run_id = (getattr(record, "target", None) or {}).get("run_id")
                for step_id, state in states.items():
                    if not isinstance(state, dict) or state.get("status") != "completed":
                        continue
                    completed.add(step_id)
                    saved.setdefault(step_id, set()).update(
                        item for item in state.get("artifact_ids") or () if isinstance(item, str))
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
            return completed, tables, saved

        def produced():
            return finished()[1]

        arguments = model_owner_from_dependencies(arguments, lambda: finished()[2])
        return without_completed_dependencies(reading_completed_output(arguments, produced),
                                              lambda: finished()[0], produced)

    def _bind_server_known_fields(self, arguments, *, session_id: str, select_plan=None) -> dict[str, Any]:
        """A full request gets the fields the Workbench already knows, so the Agent never copies them.

        Review notes default to empty. Where the backend binds the node context, a workflow's target
        defaults to the plan's analysis source, and active_head_run_id to the head this conversation
        last saw. A chain head that has moved since then is refused as a stale view.
        """
        from .operation_definitions import SERVER_BOUND_CONTEXT

        bound = {"evidence_refs": [], "expected_effect": [], "risks": [], **arguments}
        if bound.get("operation_id") not in SERVER_BOUND_CONTEXT:
            return bound
        seen = None
        if "target" not in bound and bound["operation_id"] == "operation.multi_step":
            plan = select_plan() if select_plan else self._current_plan(session_id)
            bound["target"], seen = self._default_workflow_target(session_id, plan)
        preconditions = bound.get("preconditions", {})
        if isinstance(preconditions, dict) and not preconditions.get("active_head_run_id"):
            head = ((bound.get("target") or {}).get("run_id") if session_id == self.main_session_id
                    and getattr(self, "_main_focus", None) else seen or self._head_seen(session_id))
            if head:
                bound["preconditions"] = {**preconditions, "active_head_run_id": head}
            elif bound["operation_id"] != "operation.multi_step":
                raise ToolVisibleError(f"{bound['operation_id']} needs the conversation head, and this conversation "
                                       "has not seen it. Read the node with inspect_node_context, then resend.")
        return bound

    def _session_chain(self, session_id: str) -> str | None:
        try:
            chain_id = self.repository.get_metadata(session_id).get("chain_id")
        except (KeyError, FileNotFoundError):
            return None
        return chain_id if isinstance(chain_id, str) and chain_id else None

    def _head_seen(self, session_id: str) -> str | None:
        """The chain head this conversation last saw, refused when the chain has moved since.

        The view is the latest of: the head a node read or the first-turn prefetch showed, and the
        run produced by this conversation's own operation on the same chain completed after it.
        A run that went to a child chain the operation opened, such as a refit, leaves this
        chain's head where it was and is not a view. Any other move, a return to an earlier
        run of this conversation included, makes the view stale; None when the conversation has
        seen no head.
        """
        from datetime import datetime

        from .operation_outcome import produced_run
        from .tool_batches import latest_disclosed_head

        chain_id = self._session_chain(session_id)
        disclosed, disclosed_at = latest_disclosed_head(self.repository, session_id)
        after = datetime.fromisoformat(disclosed_at) if disclosed_at else None
        own = []
        for record in self.operation_store.list_records():
            if (record.agent_session_id != session_id or record.status != "completed"
                    or (chain_id and record.chain_id != chain_id)):
                continue
            completed = datetime.fromisoformat(record.updated_at)
            produced = record.to_dict()
            run = produced_run(produced)
            if run and not _opened_child_chain(produced) and (after is None or completed > after):
                own.append((completed, run))
        view = max(own)[1] if own else disclosed
        if not view or not chain_id:
            return view
        try:
            current = self._resolve_chain_head(chain_id, None)
        except ChainHeadUnavailable:
            return view
        if current and current != view:
            raise ToolVisibleError(
                f"ACTIVE_HEAD_MISMATCH: the conversation head is now {current}; this conversation last saw {view}, "
                "and the head was not moved there by its own operation since. The operation was not executed. Read "
                "the node again with inspect_node_context (active_head_run_id " + current + "), then resend.")
        return view

    def _check_seen_head(self, arguments: dict[str, Any], *, session_id: str, chain_id: str | None) -> None:
        """An operation that canonicalizes its own head still runs only on the head its proposal was made on."""
        chain_id = chain_id or self._session_chain(session_id)
        seen = (arguments.get("preconditions") or {}).get("active_head_run_id")
        if not chain_id:
            return
        if not isinstance(seen, str) or not seen:
            raise ToolVisibleError(f"{arguments.get('operation_id')} needs the conversation head, and this call has "
                                   "none. Read the node with inspect_node_context, then resend.")
        try:
            self._resolve_chain_head(chain_id, seen)
        except ChainHeadConflict as exc:
            raise ToolVisibleError("ACTIVE_HEAD_MISMATCH: preconditions.active_head_run_id: " + str(exc)
                                   + " The operation was not executed. Read the node again, then resend.") from exc

    def _default_workflow_target(self, session_id: str, plan) -> tuple[dict[str, str], str | None]:
        """Pair the target with a conversation head only when that head supplied the target."""
        source = (plan.completion or {}).get("source") if plan is not None else None
        if isinstance(source, dict) and isinstance(source.get("run_id"), str) and isinstance(source.get("node_ref"), str):
            from .tools import tool_note

            tool_note(f"target was omitted: bound to the plan's analysis source, run {source['run_id']} "
                      f"node {source['node_ref']}.")
            return {"run_id": source["run_id"], "node_ref": source["node_ref"]}, None
        target = self._head_dataset_target(session_id)
        return target, target["run_id"]

    def _head_dataset_target(self, session_id: str) -> dict[str, str]:
        """Without a plan source, the one dataset the head's models were fitted on; otherwise its datasets to choose."""
        from ..lineage.model_inputs import fitted_datasets
        from ..refusals import refuse
        from .tools import tool_note

        named = "operation.multi_step needs target here: no plan names an analysis source"
        head = self._head_seen(session_id)
        root = self.data_operation_project_root
        if not head or root is None:
            raise refuse(ToolVisibleError, f"{named}, and this conversation has not read a run. Read the datasets "
                         "with next_call and set target to the run_id and dataset node_ref the workflow reads.",
                         next_call={"tool_id": "list_project_datasets", "arguments": {}})
        fitted_on, datasets = fitted_datasets(root, head)
        if len(fitted_on) == 1 or (not fitted_on and len(datasets) == 1):
            node_ref = (fitted_on or datasets)[0]
            reason = "the one dataset this head fitted its models on" if fitted_on else "the only dataset of this head"
            tool_note(f"target was omitted: bound to node {node_ref} of run {head}, {reason}.")
            return {"run_id": head, "node_ref": node_ref}
        if not datasets:
            raise refuse(ToolVisibleError, f"{named}, and run {head} has no dataset node. Read the datasets with "
                         "next_call and set target to the run_id and dataset node_ref the workflow reads.",
                         next_call={"tool_id": "list_project_datasets", "arguments": {}})
        raise refuse(ToolVisibleError, f"{named}, and run {head} has more than one dataset the workflow could read. "
                     "Choose target from choices.",
                     field="target", choices=[{"run_id": head, "node_ref": node} for node in datasets])

    def _run_node_target(self, arguments: dict[str, Any]) -> dict[str, Any]:
        """A target named by its lineage key ``<node hash>::<node id>`` is that run's node, as reads take it.

        Only when the run recorded that hash for that node; a key of another run is left to be refused.
        """
        from ..lineage.node_index import named_nodes, read_node_index

        target, root = arguments.get("target"), self.data_operation_project_root
        if root is None or not isinstance(target, dict):
            return arguments
        run, name = target.get("run_id"), target.get("node_ref")
        if not isinstance(run, str) or not run or Path(run).name != run or not isinstance(name, str) or "::" not in name:
            return arguments
        try:
            named = named_nodes(read_node_index(Path(root) / "runs" / run), name)
        except (OSError, ValueError):
            return arguments
        return {**arguments, "target": {**target, "node_ref": named[0]}} if len(named) == 1 else arguments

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

    def _validation_followup(self, message: str, arguments: dict[str, Any], session_id: str,
                             metadata: dict[str, Any] | None = None) -> str | None:
        """Add what this session's record shows about a refused workflow: the proposal an earlier step is in."""

        from .validation_followups import (REPORT_OUTSIDE_WORKFLOW, earlier_column_note, earlier_step_note,
                                           labelled_column_note, only_report_steps, unknown_step_ids)

        if ((REPORT_OUTSIDE_WORKFLOW in message or unknown_step_ids(message)) and only_report_steps(arguments)
                and (note := self._report_request_note(session_id, metadata or {})) is not None):
            return note
        if unknown_step_ids(message):
            return earlier_step_note(message, self.proposal_store.latest_revisions_for_session(session_id),
                                     self.proposal_store.latest_status)
        if "references missing column(s)" in message:
            return (labelled_column_note(message, self.data_operation_project_root, arguments.get("target"))
                    or earlier_column_note(message, self.proposal_store.latest_revisions_for_session(session_id),
                                           self.proposal_store.latest_status))
        return None

    def _report_request_note(self, session_id: str, metadata: dict[str, Any]) -> str | None:
        """The server-bound report request over this conversation's verified results, when the plan offers exactly one."""
        from .operation_request_refs import offer_completion_requests

        result = offer_completion_requests(self, session_id=session_id,
                                           result=self._completion_check(session_id, suggest=True), metadata=metadata)
        reports = [item for item in result.get("operation_requests") or ()
                   if isinstance(item, dict) and item.get("kind") == "report" and item.get("request_ref")]
        if len(reports) != 1:
            return None
        return ("A report of results that already ran is a server-bound request here, with roles from the verified "
                "results: send run_operation " + json.dumps({"request_ref": reports[0]["request_ref"]})
                + " and no other field. Nothing ran; approval still applies.")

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
            from ..services.research_history import reviewed_frame

            frame = reviewed_frame(root, cache, check.get("source"))
            if frame is not None or not bounded:
                self._preflight_claimed_exclusions(proposal.to_dict(), self._latest_user_text(session_id), frame=frame)
        return check

    def _preparation_review(self, session_id, proposal, *, step, completion):
        """Show bounded validation results without activating the prepared revision."""
        from ..contracts.common.errors import OperationValidationError

        try:
            check = self._check_prepared_request(session_id, proposal, step=step, completion=completion, bounded=True)
        except OperationValidationError as exc:
            from ..refusals import refusal_fix

            check = {"status": "blocked", "checks": [{"status": "blocked", "message": str(exc), "fix": refusal_fix(exc)}]}
        status = check["status"]
        binding = {"plan_step_id": step.step_id} if step else {}
        if status == "blocked":
            blocked = next(item for item in check["checks"] if item["status"] == "blocked")
            repair = ("Prepare a corrected request and revise this plan step with the new proposal_ref."
                      if step else "Revise the typed request before submitting it for review.")
            return {**binding, "preflight": {"status": status}, **blocked.get("fix", {}),
                    "guidance": f"Blocked. Do not run this revision. {repair} {blocked['message']}"}
        pending = sorted({item["code"] for item in check["checks"] if item["status"] == "deferred"})
        guidance = (f"Run the prepared step with run_operation arguments {json.dumps(binding)} "
                    "and no other field, under normal permissions. A card asks the person when it needs their "
                    "confirmation, so send it instead of asking for a typed reply, unless they asked only for a plan." if step else
                    "Prepared only. A proposal_id is not a plan_step_id. For review send the typed request "
                    "without prepare_only. Deferred checks still apply.")
        from ..services.operation_presentation import reviewed_effects

        effects = reviewed_effects(check["checks"])
        return {**binding, "preflight": {"status": status, "deferred": pending,
                                         **({"effects": effects} if effects else {})}, "guidance": guidance}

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
            blocked = next(item for item in check["checks"] if item["status"] == "blocked")
            error = ToolVisibleError(f"PLAN_PREFLIGHT_BLOCKED: {blocked['message']}")
            error.refusal_fix = blocked.get("fix", {})
            raise error
        if (proposal.operation_id == "operation.multi_step" and self.execution_mode == "auto"
                and not plan_binding.can_present_workflow(plan)):
            return dict(_AUTO_WORKFLOW_PLAN_REQUIRED)
        try:
            with self.plan_store.locked(session_id) as current:
                if current != plan:
                    if self.execution_mode == "auto":
                        return dict(_AUTO_WORKFLOW_PLAN_REQUIRED)
                    from ..refusals import refuse
                    raise refuse(ToolVisibleError, "The selected plan changed.",
                                 decide="Review the new plan and select the intended step again.")
                with plan_binding.locked_preparation(self.repository, session_id, ref):
                    active = self.proposal_store.activate_plan_proposal(proposal)
        except ProposalConfirmationError as exc:
            raise ToolVisibleError(str(exc)) from exc
        if proposal.status == "plan_prepared":
            publish(active, repository=self.repository, events=self.events, activation=True)
        return await self._run_or_await_confirmation(active, session_id=session_id, checked_plan=plan,
                                                     bound_preflight_ready=check["status"] == "ready", server_report=server_report)


"""WorkbenchOrchestrator: state ownership and public entry point."""
from __future__ import annotations
import asyncio
from pathlib import Path
from collections.abc import Awaitable, Callable
from .context_tools import WorkbenchContextProvider
from .core import AgentCore
from .execution import OperationFailpoint
from .events import AgentEventStream
from .operations import OperationRecord, OperationRecordStore, OperationRegistry, is_rerun_operation
from .proposals import ProposalStore
from .risk import RiskAuthorizationStore
from .session import EntryRef, JsonlSessionRepository
from .tools import ToolRegistry

from ..services.operation_service import OperationService
from .orchestration_proposals import OrchestrationProposals
from .orchestration_reruns import OrchestrationReruns
from .orchestration_forks import OrchestrationForks
from .orchestration_analysis_loop import OrchestrationAnalysisLoop
from .orchestration_tools import OrchestrationTools
from .orchestration_permissions import OrchestrationPermissions
from .orchestration_commands import OrchestrationCommands
from .orchestration_operation_handler import operation_handler
from .orchestration_command import AgentCommand


class WorkbenchOrchestrator(OperationService, OrchestrationProposals, OrchestrationReruns, OrchestrationForks, OrchestrationAnalysisLoop, OrchestrationTools, OrchestrationPermissions, OrchestrationCommands):
    """Bind Main/Chain roles to AgentCore without leaking Workbench state into it."""

    def __init__(
        self,
        repository: JsonlSessionRepository,
        events: AgentEventStream,
        *,
        main_session_id: str,
        proposal_store: ProposalStore | None = None,
        operation_store: OperationRecordStore | None = None,
        operation_registry: OperationRegistry | None = None,
        context_provider: WorkbenchContextProvider | None = None,
        notebook_service=None,
        failpoint: OperationFailpoint | None = None,
        risk_authorization_store: RiskAuthorizationStore | None = None,
    ) -> None:
        super().__init__(
            repository, events, proposal_store=proposal_store, operation_store=operation_store,
            operation_registry=operation_registry if operation_registry is not None else OperationRegistry(),
            failpoint=failpoint, risk_authorization_store=risk_authorization_store,
            handler_factory=operation_handler, terminal_observer=self._ensure_terminal_analysis_loop_observation,
        )
        self.main_session_id = main_session_id
        self.context_provider = context_provider
        self.notebook_service = notebook_service
        self._chains: dict[str, tuple[str, AgentCore]] = {}
        self._tool_registries: dict[str, ToolRegistry] = {}
        self._commands: dict[str, AgentCommand] = {}
        self._execution_locks: dict[str, asyncio.Lock] = {}
        self._operation_locks: dict[str, asyncio.Lock] = {}
        self.execution_policy = "auto_read_only"
        self.permission_rules = None
        self.read_only_runner: Callable[..., Awaitable[OperationRecord]] | None = None

    @staticmethod
    def _deterministic_effect_ids(
        record: OperationRecord,
        execution_key_value: str,
    ) -> tuple[str, str, str]:
        suffix = execution_key_value.removeprefix("exec_")
        fork_id = str(record.execution.get("fork_id") or f"fork_{suffix}")
        child_chain_id = str(
            record.execution.get("child_chain_id") or f"chain_{suffix}"
        )
        child_session_id = str(
            record.execution.get("child_session_id") or f"session_{child_chain_id}"
        )
        return fork_id, child_chain_id, child_session_id

    def _ensure_child_context(
        self,
        *,
        record: OperationRecord,
        source_session_entry_id: str,
        source_session_id: str,
        source_run_id: str,
        source_node_ref: str,
        run_family_id: str,
        fork_id: str,
        child_chain_id: str,
        child_session_id: str,
        context_fingerprint: str,
        append_fork_context: bool,
    ) -> None:
        bound = record.execution.get("bindings")
        if bound:
            fork = self.fork_store.get(fork_id)
            chain = self.chain_store.get(child_chain_id)
            child = self.repository.get_metadata(child_session_id)
            link = {"fork_id": fork_id, "child_session_id": child_session_id}
            if (any(bound.get(k) != v for k, v in {**link, "child_chain_id": child_chain_id}.items())
                    or any(fork.get(k) != v for k, v in dict(link, source_chain_id=record.chain_id,
                        source_node_ref=source_node_ref, child_chain_id=child_chain_id, source_session_id=source_session_id,
                        source_session_entry_id=source_session_entry_id, inherited_context_fingerprint=context_fingerprint).items())
                    or any(chain.get(k) != v for k, v in dict(link, chain_id=child_chain_id, source_run_id=source_run_id,
                        source_node_ref=source_node_ref, parent_chain_id=record.chain_id, run_family_id=run_family_id).items())
                    or child.get("session_id") != child_session_id or child.get("chain_id") != child_chain_id
                    or child.get("inherited_parent_ref") != EntryRef(source_session_id, source_session_entry_id).to_dict()
                    or append_fork_context and not self._has_fork_context(child_session_id, fork_id)):
                raise ValueError("The recorded fork, child chain and session no longer match this operation.")
            return
        try:
            self.fork_store.get(fork_id)
        except KeyError:
            self.fork_store.create(
                fork_id=fork_id,
                source_chain_id=record.chain_id,
                source_node_ref=source_node_ref,
                source_session_id=source_session_id,
                source_session_entry_id=source_session_entry_id,
                inherited_context_fingerprint=context_fingerprint,
                child_chain_id=child_chain_id,
                child_session_id=child_session_id,
            )
        try:
            self.chain_store.get(child_chain_id)
        except KeyError:
            self.chain_store.create_child(
                child_chain_id=child_chain_id,
                source_chain_id=record.chain_id,
                run_family_id=run_family_id,
                source_run_id=source_run_id,
                source_node_ref=source_node_ref,
                fork_id=fork_id,
                child_session_id=child_session_id,
            )
        try:
            self.repository.get_metadata(child_session_id)
        except KeyError:
            self.repository.create_session(
                child_session_id,
                chain_id=child_chain_id,
                role="chain",
                inherited_parent_ref=EntryRef(
                    source_session_id,
                    source_session_entry_id,
                ),
            )
        if append_fork_context and not self._has_fork_context(child_session_id, fork_id):
            self.repository.append(
                child_session_id,
                "custom_message",
                {
                    "message_type": "fork_context",
                    "audience": "model",
                    "name": "workbench_fork_context",
                    "content": "A graph fork was created from verified Workbench context.",
                    "metadata": {
                        "fork_id": fork_id,
                        "source_run_id": source_run_id,
                        "source_node_ref": source_node_ref,
                        "source_session_id": source_session_id,
                        "source_session_entry_id": source_session_entry_id,
                        "context_fingerprint": context_fingerprint,
                    },
                },
            )

    async def recover_operations(
        self,
        *,
        project_root: Path | str,
    ) -> list[OperationRecord]:
        """Recover interrupted records using the same deterministic lifecycle.

        A child run already present in ``runs/`` is first rebound from its
        immutable ``workbench_context`` witness. Records without a bound
        effect are retried with the same execution key; the domain executor
        must therefore either discover that witness or create the deterministic
        effect once. Recovery never invents a new proposal or execution key.
        """

        from ..analysis_ledger import record_operation
        from .execution import InjectedOperationCrash, OperationClaimConflict
        from .operation_records import ACTIVE

        recovered = []
        for record in self.operation_store.list_records():
            if record.status not in ACTIVE:
                continue
            target = None
            if is_rerun_operation(record.operation_id):
                bindings = record.execution.get("bindings") or {}
                target = bindings.get("child_run_id") or record.outputs.get("target_run_id")
            if isinstance(target, str) and target:
                if record.outputs.get("target_run_id") != target:
                    record = self.operation_store.append_status(record.record_id, record.status,
                        outputs={**record.outputs, "target_run_id": target})
            elif not record.execution.get("execution_key"):
                failed = self._fail_operation(record, error={"type": "ChildRunMissing", "phase": "submit"})
                record_operation(project_root, failed, repository=self.repository)
                recovered.append(failed)
                continue
            try:
                recovered.append(await self.execute_confirmed_operation(
                    record.record_id, project_root=project_root, allow_recovery=True,
                    current_context_fingerprint=record.preconditions.get("context_fingerprint"),
                    current_active_head_run_id=record.preconditions.get("active_head_run_id"),
                ))
            except (InjectedOperationCrash, OperationClaimConflict):
                raise
            except Exception as exc:
                current = self.operation_store.get(record.record_id)
                if current.status not in ACTIVE or current.effect_status == "committed":
                    raise
                failed = self._fail_operation(current, error={"type": type(exc).__name__, "message": str(exc)})
                record_operation(project_root, failed, repository=self.repository)
                recovered.append(failed)
        return recovered

    def register_main(self, session_id: str, agent: AgentCore) -> None:
        metadata = self.repository.get_metadata(session_id)
        if metadata.get("role") != "main" or session_id != self.main_session_id:
            raise ValueError("registered session must be the project Main session")
        self._register_session(str(metadata["chain_id"]), session_id, agent)

    def register_chain(
        self,
        chain_id: str,
        session_id: str,
        agent: AgentCore,
    ) -> None:
        metadata = self.repository.get_metadata(session_id)
        if metadata.get("role") != "chain" or metadata.get("chain_id") != chain_id:
            raise ValueError("registered session must be a matching chain session")
        self._register_session(chain_id, session_id, agent)
        from . import initial_plan_facts
        def initial_facts(question, **selection):
            return initial_plan_facts.prefetch_message(self, chain_id, session_id, question,
                config=getattr(agent.adapter, "config", None), **selection)

        def first_turn_prefetch(question):
            current = getattr(agent, "_probability_prefetch", None)
            if current and current[0] == question:
                return current[1]
            return initial_facts(question)

        agent.probability_prefetch = lambda question: initial_facts(question, declared_labels=True) if self.execution_mode == "ask" else None
        agent.two_period_contract_target = lambda command_id, offered: initial_plan_facts.two_period_contract_target(
            self, chain_id, session_id, command_id, offered, config=getattr(agent.adapter, "config", None))
        agent.refit_probability_prefetch = lambda: initial_plan_facts.admitted_refit_contrast(
            self, chain_id, session_id, config=getattr(agent.adapter, "config", None)
        ) if self.execution_mode == "ask" else None
        agent.first_turn_prefetch = first_turn_prefetch
        agent.confirmed_term_evidence = lambda messages: initial_plan_facts.confirmed_term_evidence(
            self, chain_id, session_id, messages, config=getattr(agent.adapter, "config", None))
        if self.execution_mode == "auto":
            agent.initial_plan_context = lambda question: initial_plan_facts.initial_plan_message(
                self, chain_id, session_id, question, config=getattr(agent.adapter, "config", None))

    def _register_session(self, chain_id: str, session_id: str, agent: AgentCore) -> None:
        from .analysis_history import require_active_session, capture_checkpoint
        require_active_session(self.repository, session_id)
        if chain_id in self._chains:
            raise ValueError(f"chain already registered: {chain_id}")
        if agent.session_id != session_id:
            raise ValueError("chain session and AgentCore session must match")
        self._chains[chain_id] = (session_id, agent)
        try:
            registry = self.tool_registry(chain_id)
            agent.attach_tools(registry.catalog(), registry)
        except Exception:
            self._chains.pop(chain_id, None)
            self._tool_registries.pop(chain_id, None)
            raise
        self._tool_registries[chain_id] = registry
        agent.command_check = lambda: require_active_session(self.repository, session_id)
        agent.input_checkpoint = lambda command: capture_checkpoint(self.repository, session_id, command)
        from .planning.agent_phase import restore_phase
        agent.completion_check = lambda: self._completion_check(session_id)
        agent.completion_reports_enabled = self.repository.get_metadata(session_id).get('role') == 'chain'
        from .extension_runtime import dispatch_hooks
        hook_root = getattr(self.context_provider, "project_root", None)
        if hook_root is not None:
            agent.turn_end_observer = lambda command_id, status: dispatch_hooks(
                hook_root, "turn_end", {"session_id": session_id, "status": status}, key=command_id)
        from .research_review import build_context
        agent.research_review_mode = lambda: self.execution_mode
        agent.research_review_context = lambda candidate: build_context(
            getattr(self.context_provider, "project_root", self.repository.root.parent),
            self._bound_plan(session_id), mode=self.execution_mode, candidate=candidate,
            config=getattr(agent.adapter, "config", None), session_id=session_id)
        def restore_core_phase(checkpoint):
            if checkpoint.get("kind") == "research_review/v1":
                from .research_review import restore_phase as restore_review
                return restore_review(agent, checkpoint)
            return restore_phase(core=agent, orchestrator=self, chain_id=chain_id, checkpoint=checkpoint)
        agent.phase_restorer = restore_core_phase

    def _completion_check(self, session_id, *, suggest=False):
        from .delivery import delivery_check

        project_root = getattr(self.context_provider, "project_root", self.repository.root.parent)
        plan = self._bound_plan(session_id)
        # Before any plan is saved the request still binds its requirements; a full-analysis
        # request answered without a contract resumes rather than waiting for a nudge.
        requirements = self._bind_task_requirements(session_id, None) if plan is None else None
        answer_question = None
        if not suggest and plan and (plan.completion or {}).get("scope") == "question":
            chain = self._chains.get(self.repository.get_metadata(session_id).get("chain_id"))
            if chain and chain[0] == session_id:
                agent = chain[1]
                if agent._active_command_id and "inspect_operation_artifact" in agent.tool_catalog.names:
                    answer_question = getattr(agent, "_user_text", None)
        return delivery_check(project_root, plan, suggest=suggest, session_id=session_id, requirements=requirements,
                              answer_question=answer_question)

    def _bind_task_requirements(self, session_id, plan):
        from .task_requirements import RequirementBinder
        if not hasattr(self, '_task_requirement_binder'):
            self._task_requirement_binder = RequirementBinder(self.repository)
        return self._task_requirement_binder.bind(session_id, plan.task_requirements if plan else None)

    def _bound_plan(self, session_id):
        from dataclasses import replace
        from .task_requirements import signature
        plan = self.plan_store.current(session_id)
        if plan is None:
            return None
        requirements = self._bind_task_requirements(session_id, plan)
        if signature(requirements) != signature(plan.task_requirements):
            def bind(current):
                return replace(current, task_requirements=self._bind_task_requirements(session_id, current))
            return self.plan_store.update(session_id, bind)
        return replace(plan, task_requirements=requirements)

    def _chain(self, chain_id: str) -> tuple[str, AgentCore]:
        try:
            return self._chains[chain_id]
        except KeyError as exc:
            raise KeyError(f"unknown chain: {chain_id}") from exc

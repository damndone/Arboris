"""Dispatch approved Agent operations through Workbench's shared execution service."""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from ..services.data_effects import DATA_EFFECTS, DataOperationHandler
from ..operation_approvals import is_uploaded_fit
from ..services.workflow_operations import ConfirmedOperationHandler, WorkflowOperationHandler
from ..services.operation_requests import export_source
from .export_operations import EXPORT_OPERATIONS, execute_export
from .execution import OperationEffect
from .operations import OperationRecord
from .proposals import ProposalStaleError
from .workflow import execute_workflow


def operation_handler(orchestrator, record, *, notebook_service, **options):
    if record.execution.get("capability_notebook_id"):
        from ..notebook.operations import capability_handler

        return capability_handler(orchestrator, notebook_service=notebook_service, **options)
    if options["executor_key"] in DATA_EFFECTS:
        return DataOperationHandler(orchestrator, **options)
    if options["executor_key"] == "operation.multi_step":
        return WorkflowOperationHandler(orchestrator, executor=execute_workflow, **options)
    return _OrchestratorOperationHandler(orchestrator, **options)


class _OrchestratorOperationHandler(ConfirmedOperationHandler):
    async def validate(self, record: OperationRecord) -> None:
        await super().validate(record)
        if is_uploaded_fit(record):
            from .genesis_upload import binding
            self.upload_fit = binding(self.orchestrator.repository, record.agent_session_id, record)
        if self.executor_key in EXPORT_OPERATIONS:
            head = self.orchestrator.chain_store.resolve_active_head(record.chain_id, requested_active_head_run_id=None)
            if head != record.preconditions["active_head_run_id"]:
                raise ProposalStaleError("The export chain head changed.")
            _, fingerprint = export_source(self.project_root, record.operation_id, record.target["run_id"], record.target["node_ref"])
            if fingerprint != record.preconditions["context_fingerprint"]:
                raise ProposalStaleError("The registered export source changed.")
        if self.executor_key == "graph.fork":
            source_session_entry_id = str(record.target["source_session_entry_id"])
            branch = self.orchestrator.repository.get_branch(record.agent_session_id)
            if source_session_entry_id not in {entry.entry_id for entry in branch}:
                raise ValueError("source session entry is outside the current branch")

    async def prepare(self, record, *, execution_key, failpoint) -> OperationEffect:
        if is_uploaded_fit(record) or self.executor_key in EXPORT_OPERATIONS:
            return OperationEffect(status="submitted")
        if self.executor_key == "model.rerun":
            return await self.orchestrator._prepare_rerun_effect(
                record,
                execution_key=execution_key,
                executor=None,
            )
        return OperationEffect(status="submitted")

    async def execute(self, record, *, execution_key, failpoint) -> OperationEffect:
        if is_uploaded_fit(record):
            from .genesis_upload import execute_fit
            return await asyncio.to_thread(execute_fit, Path(self.project_root), record, self.upload_fit, execution_key)
        if self.executor_key in EXPORT_OPERATIONS:
            if record.execution.get("export_result"):
                return self._export_receipt(record)
            if record.execution.get("export_started"):
                raise ValueError("Export outcome unknown after an interruption. Inspect the registered downloads before requesting a new export.")
            self.orchestrator.operation_store.append_status(record.record_id, record.status,
                execution={**record.execution, "export_started": True})
            return await asyncio.to_thread(execute_export, self.project_root, record)
        if self.executor_key == "model.rerun":
            self.validate_confirmation(record)
            executor = self.rerun_executor or self.orchestrator.model_rerun_executor(
                self.project_root
            )
            return await self.orchestrator._prepare_rerun_effect(
                record,
                execution_key=execution_key,
                executor=executor,
            )
        elif self.executor_key == "graph.fork":
            return await self.orchestrator._prepare_fork_effect(
                record,
                execution_key=execution_key,
            )
        raise ValueError(f"no executor registered for {self.executor_key}")

    @staticmethod
    def _export_receipt(record):
        result = record.execution["export_result"]
        return OperationEffect(outputs=result, bindings={"artifact_id": result["artifact_id"]}, verification={"passed": True})

    async def reconcile(self, record, *, execution_key, failpoint) -> OperationEffect:
        if is_uploaded_fit(record):
            from .genesis_upload import fit_receipt

            return fit_receipt(Path(self.project_root), record, self.upload_fit, execution_key,
                               record.execution["bindings"]["run_id"])
        if self.executor_key in EXPORT_OPERATIONS:
            return self._export_receipt(record)
        if self.executor_key == "model.rerun":
            self.validate_confirmation(record)
            return await self.orchestrator._reconcile_rerun_effect(
                record,
                project_root=self.project_root,
            )
        elif self.executor_key == "graph.fork":
            return await self.orchestrator._prepare_fork_effect(record, execution_key=execution_key)
        raise ValueError(f"no reconciler registered for {self.executor_key}")

    def observe_terminal(self, record: OperationRecord) -> dict[str, Any] | None:
        """Build optional deterministic analysis packets after terminalization."""

        if record.status not in {"completed", "failed"}:
            return None
        return self.orchestrator.observe_analysis_loop_terminal(
            record,
            project_root=self.project_root,
        )

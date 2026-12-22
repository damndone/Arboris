from __future__ import annotations

from tests.operation_request_fixtures import admit_proposal, node_conditions

import asyncio

from workbench.agent.core import AgentCore
from workbench.agent.events import AgentEventStream
from workbench.agent.orchestrator import WorkbenchOrchestrator
from workbench.agent.orchestration_audit import _workflow_failure_message
from workbench.agent.workflow_contracts import workflow_authorization
from workbench.agent.operations import OperationRecordStore
from workbench.agent.proposals import ProposalConfirmation
from workbench.agent.session import JsonlSessionRepository
from tests.workflow_fixtures import composed_plan, fixture_frame
from workbench.agent.workflow import WorkflowExecutionState, WorkflowStepState


def test_failed_workflow_error_preserves_step_diagnostics() -> None:
    """A failed workflow must tell the Agent which step and guard fired."""

    state = WorkflowExecutionState(
        workflow_id="wf-failed",
        plan_fingerprint="sha256:plan",
        status="failed",
        steps={
            "vif": WorkflowStepState(
                step_id="vif",
                fingerprint="sha256:step",
                status="failed",
                error=(
                    "P7 pack diagnostics.vif failed closed: "
                    "DIAGNOSTICS_INVALID_INPUT: missing model_metadata"
                ),
            )
        },
    )

    assert _workflow_failure_message(state) == (
        "workflow did not complete; failed steps: vif: "
        "P7 pack diagnostics.vif failed closed: "
        "DIAGNOSTICS_INVALID_INPUT: missing model_metadata"
    )


def test_workflow_authorization_is_explicit_and_auditable() -> None:
    binding = workflow_authorization(
        workflow_id="wf-1",
        confirmation_id="confirmation-1",
        step_id="step-8",
        plan_fingerprint="sha256:plan-1",
    )

    assert binding == {
        "workflow_id": "wf-1",
        "workflow_confirmation_id": "confirmation-1",
        "workflow_step_id": "step-8",
        "workflow_plan_fingerprint": "sha256:plan-1",
        "confirmation_mode": "single_workflow_confirmation",
    }


def test_child_operation_record_persists_workflow_authorization(tmp_path) -> None:
    authorization = workflow_authorization(
        workflow_id="wf-1",
        confirmation_id="confirmation-1",
        step_id="step-8",
        plan_fingerprint="sha256:plan-1",
    )
    confirmation = ProposalConfirmation(
        proposal_id="proposal-1",
        operation_id="statistical.explore",
        operation_version="v1",
        revision=1,
        fingerprint="sha256:proposal-1",
        session_id="session-1",
        chain_id="chain-1",
        command_id=None,
        target={"run_id": "run-1", "node_ref": "stage:raw", "artifact_id": "raw-1"},
        preconditions={"active_head_run_id": "run-1"},
        actor_type="workflow",
        confirmed_at="2026-07-25T00:00:00+00:00",
        status="confirmed",
    )

    record = OperationRecordStore(tmp_path).create_pending(
        confirmation,
        workflow_authorization=authorization,
    )

    assert record.workflow_id == "wf-1"
    assert record.workflow_confirmation_id == "confirmation-1"
    assert record.workflow_step_id == "step-8"
    assert record.workflow_plan_fingerprint == "sha256:plan-1"
    assert record.confirmation_mode == "single_workflow_confirmation"
    assert OperationRecordStore(tmp_path).get(record.record_id) == record


def test_completed_workflow_persists_authorized_child_records(tmp_path) -> None:
    from tests.test_workflow_runtime import _uploaded_source

    import pandas as pd

    frame = fixture_frame()
    project, run_id, artifact_id, _ = _uploaded_source(tmp_path, pd.concat(
        [frame, frame.assign(unit_id=frame.unit_id + len(frame), outcome=frame.outcome + 1)], ignore_index=True))
    repository = JsonlSessionRepository(project / "workbench")
    events = AgentEventStream(repository.root)
    repository.create_session("main", chain_id="project", role="main")
    repository.create_session("chain-session", chain_id="chain-1", role="chain")
    agent = AgentCore(repository, events, object(), session_id="chain-session")
    orchestrator = WorkbenchOrchestrator(repository, events, main_session_id="main")
    orchestrator.register_chain("chain-1", "chain-session", agent)
    steps = composed_plan()
    orchestrator.chain_store.create_root(chain_id="chain-1", run_family_id="family-source",
        active_head_run_id=run_id, agent_session_id="chain-session")
    proposal = admit_proposal(orchestrator,
        chain_id="chain-1",
        operation_id="operation.multi_step",
        target={"run_id": run_id, "node_ref": "stage:source", "artifact_id": artifact_id},
        preconditions=node_conditions("node-operation-context/v1", "ctx-1", run_id, "single_candidate"),
        changes={"steps": steps},
        evidence_refs=[f"schema:{artifact_id}"],
        expected_effect=[f"{len(steps)} workflow steps"],
        risks=["creates model runs and report artifacts"],
    )
    record = orchestrator.confirm_proposal(
        proposal.proposal_id,
        revision=proposal.revision,
        fingerprint=proposal.fingerprint,
        actor_type="user",
        current_context_fingerprint="ctx-1",
        current_active_head_run_id=run_id,
    )

    completed = asyncio.run(
        orchestrator.execute_confirmed_operation(
            record.record_id,
            project_root=project,
            current_context_fingerprint="ctx-1",
            current_active_head_run_id=run_id,
        )
    )

    assert completed.status == "completed", completed.error
    draft = orchestrator._compile_workflow_record(completed, project_root=project)
    assert draft.workflow_id == f"workflow_{record.record_id}"
    children = [item for item in orchestrator.operation_store.list_records() if item.record_id != record.record_id]
    assert len(children) == len(steps)
    assert all(item.workflow_id == draft.workflow_id for item in children)
    assert all(item.workflow_confirmation_id == f"confirmation_{record.record_id}" for item in children)
    assert all(item.workflow_plan_fingerprint == draft.plan_fingerprint for item in children)
    assert all(item.execution["workflow_step_status"] == "completed" for item in children)

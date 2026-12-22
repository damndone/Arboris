from __future__ import annotations

from tests.workflow_fixtures import dependent_step, workflow_step
from tests.operation_request_fixtures import admit_proposal, tool_event, node_target, node_conditions

import asyncio
import json
from pathlib import Path

import pandas as pd
import pytest

from workbench.agent.chains import RerunExecutionResult
from workbench.agent.chains import ChainStore
from workbench.agent.context_tools import NodeOperationContextProvider
from workbench.agent.core import AgentCore
from workbench.agent.events import AgentEventStream
from workbench.agent.model import ModelRequest, ModelStreamEvent
from workbench.agent.orchestrator import WorkbenchOrchestrator
from workbench.agent.session import JsonlSessionRepository
from tests.operation_request_fixtures import write_project_run
from workbench.lineage.run_inputs import write_run_inputs
from workbench.lineage.upload_store import store_upload_bytes
from tests.test_data_column_cast import _source_project


class IdleAdapter:
    async def stream(self, request):
        if False:
            yield request


class MultiToolWorkflowAdapter:
    """Drive the first workflow through normalized tool calls deterministically."""

    _inspection_tools = (
        "inspect_node_context",
        "inspect_operation_contract",
        "inspect_diagnostics",
        "inspect_result_summary",
        "inspect_artifact_preview",
    )

    def __init__(self, covariance) -> None:
        self.covariance = covariance
        self.requests: list[ModelRequest] = []
        self.context_fingerprint: str | None = None

    async def stream(self, request: ModelRequest):
        self.requests.append(request)
        request_number = len(self.requests)
        if request_number <= len(self._inspection_tools):
            tool_id = self._inspection_tools[request_number - 1]
            arguments = {
                "request_id": f"inspect-{request_number}",
                "owner_run_id": "run-a",
                "op_node_id": "model:ols_1",
                "active_head_run_id": "run-a",
            }
            if tool_id == "inspect_operation_contract":
                arguments.update({"operation_id": "model.rerun", "operation_version": "v1"})
            yield tool_event(request.request_id, f"call-{request_number}", tool_id, arguments)
            yield ModelStreamEvent.done(request.request_id, finish_reason="tool_calls")
            return

        if request_number == len(self._inspection_tools) + 1:
            tool_messages = [
                message for message in request.messages if message.get("role") == "tool"
            ]
            assert [message.get("name") for message in tool_messages] == list(
                self._inspection_tools
            )
            node_context_payload = json.loads(tool_messages[0]["content"])
            self.context_fingerprint = node_context_payload["output"]["context_fingerprint"]
            yield tool_event(
                request.request_id, "call-proposal", "run_operation",
                {
                    "operation_id": "model.rerun",
                    "operation_version": "v1",
                    "target": node_target("run-a", "model:ols_1", "hash-a", "hash-a"),
                    "preconditions": node_conditions(
                        'node-operation-context/v1', self.context_fingerprint, 'run-a',
                        'active_head_contains_node',
                    ),
                    "changes": {"covariance": {"old": "nonrobust", "new": self.covariance}},
                    "evidence_refs": ["diagnostic:MODEL_DIAGNOSTIC_WARNING"],
                    "expected_effect": ["standard errors may change"],
                    "risks": ["small samples may overinflate standard errors"],
                },
            )
            yield ModelStreamEvent.done(request.request_id, finish_reason="tool_calls")
            return

        yield ModelStreamEvent.text_delta(request.request_id, "proposal prepared")
        yield ModelStreamEvent.done(request.request_id)


def _project_files(project_root: Path) -> dict[Path, bytes]:
    return {
        path.relative_to(project_root): path.read_bytes()
        for path in project_root.rglob("*")
        if path.is_file()
    }


@pytest.mark.parametrize("covariance", ["robust", "HC1"])
def test_main_to_chain_multi_tool_workflow_stops_at_confirmation_then_completes(
    tmp_path: Path, covariance,
) -> None:
    async def scenario() -> None:
        project_root = tmp_path / "project"
        write_project_run(project_root, with_upload=True, report_available=False)
        before_confirmation = _project_files(project_root)

        workbench_root = tmp_path / "workbench"
        repository = JsonlSessionRepository(workbench_root)
        repository.create_session("main-session", chain_id="project", role="main")
        repository.create_session("chain-session", chain_id="chain-a", role="chain")
        events = AgentEventStream(workbench_root)
        adapter = MultiToolWorkflowAdapter(covariance)
        chain_agent = AgentCore(
            repository,
            events,
            adapter,
            session_id="chain-session",
        )
        orchestrator = WorkbenchOrchestrator(
            repository,
            events,
            main_session_id="main-session",
            context_provider=NodeOperationContextProvider(project_root),
        )
        orchestrator.register_chain("chain-a", "chain-session", chain_agent)

        command = orchestrator.dispatch_to_chain(
            "chain-a",
            objective="检查当前模型，如果有问题提出修改",
            allowed_operations=["inspect", "propose", "model.rerun"],
            budget={"max_steps": 8, "timeout_s": 30},
            command_id="command-workflow-1",
        )
        # The reply is written from the persisted proposal, in the question's language.
        reply = await orchestrator.execute(command.command_id)
        if covariance == "HC1":
            errors = [m["content"] for m in adapter.requests[-1].messages if m.get("name") == "run_operation"]
            assert len(errors) == 1 and "invalid_overrides" in errors[0] and "covariance" in errors[0]
            assert _project_files(project_root) == before_confirmation
            assert not orchestrator.proposal_store.latest_revisions_for_session("chain-session")
            assert orchestrator.operation_store.list_records() == []
            return
        assert reply.startswith("已生成待确认的提案（model.rerun）")
        # The persisted proposal is already reviewable and confirmation-gated;
        # no extra provider turn is needed merely to restate that boundary.
        assert len(adapter.requests) == 6
        assert adapter.context_fingerprint is not None
        assert _project_files(project_root) == before_confirmation

        ready_events = [
            event for event in events.replay("chain-session") if event.event_type == "proposal_ready"
        ]
        assert len(ready_events) == 1
        proposal = orchestrator.proposal_store.latest_revision(
            ready_events[0].payload["proposal_id"]
        )
        assert proposal.operation_id == "model.rerun"
        assert orchestrator.proposal_store.latest_status(proposal.proposal_id) == "pending"

        record = orchestrator.confirm_proposal(
            proposal.proposal_id,
            revision=proposal.revision,
            fingerprint=proposal.fingerprint,
            actor_type="user",
            current_context_fingerprint=adapter.context_fingerprint,
            current_active_head_run_id="run-a",
        )

        executed_requests = []

        async def executor(request):
            executed_requests.append(request)
            return RerunExecutionResult(
                target_run_id="run-b",
                outputs={"status": "completed"},
                diff_ref={"kind": "canonical", "changed": ["covariance"]},
                verification={"passed": True, "status": "completed"},
            )

        completed = await orchestrator.execute_confirmed_operation(
            record.record_id,
            project_root=orchestrator.repository.root.parent,
            allow_recovery=True,
            current_context_fingerprint=adapter.context_fingerprint,
            current_active_head_run_id="run-a",
            rerun_executor=executor,
        )

        assert completed.status == "completed"
        assert len(executed_requests) == 1
        assert executed_requests[0].source_node_ref == "model:ols_1"
        assert executed_requests[0].changes["covariance"]["new"] == covariance
        assert completed.diff_ref == {"kind": "canonical", "changed": ["covariance"]}
        assert completed.verification["passed"] is True
        child_chain = orchestrator.chain_store.get(completed.execution["child_chain_id"])
        assert child_chain["status"] == "active"
        assert child_chain["active_head_run_id"] == "run-b"
        fork = orchestrator.fork_store.get(completed.execution["fork_id"])
        assert fork["status"] == "active"
        assert fork["graph_fork_node_id"] == f"fork:{completed.execution['fork_id']}"
        assert any(
            entry.payload.get("message_type") == "operation_result"
            for entry in repository.get_branch(completed.execution["child_session_id"])
        )
        event_types = [event.event_type for event in events.replay("chain-session")]
        assert event_types.index("proposal_ready") < event_types.index("proposal_confirmed")
        assert "operation_completed" in event_types

    asyncio.run(scenario())


@pytest.mark.parametrize("drift", [False, True, "reconcile", "lost_checkpoint"])
def test_confirmed_workflow_runs_declared_model_terms_and_post_estimation(
    tmp_path: Path, monkeypatch, drift,
) -> None:
    """The normal Agent confirmation path, not a test-only executor, owns the run."""

    async def scenario() -> None:
        rows = 44
        exposure = [float(index - 22) for index in range(rows)]
        frame = pd.DataFrame(
            {
                "response": [
                    15.0
                    + 1.4 * value
                    - 0.1 * value**2
                    + (1.0 if index % 2 else -1.0)
                    # v1.8.10: without this the regressors reproduce the
                    # outcome exactly, and a perfect fit has no inference.
                    + 0.25 * ((index * 7) % 5 - 2)
                    for index, value in enumerate(exposure)
                ],
                "exposure": exposure,
                "segment": ["lower" if index % 2 else "upper" for index in range(rows)],
            }
        )
        project_root, run_id, artifact_id = _source_project(tmp_path, frame)
        upload_sha = store_upload_bytes(
            project_root,
            frame.to_csv(index=False).encode("utf-8"),
            filename="fixture.csv",
        )
        write_run_inputs(
            project_root / "runs" / run_id,
            form={"model_type": "auto", "y": "", "x": ""},
            upload={"sha256": upload_sha, "filename": "fixture.csv"},
            rerun_of=None,
            from_node=None,
            rerun_reason="initial",
            override_hash=None,
            dag_hash="fixture-dag",
        )
        workbench_root = tmp_path / "workbench"
        repository = JsonlSessionRepository(workbench_root)
        repository.create_session("main-session", chain_id="project", role="main")
        repository.create_session("chain-session", chain_id="chain-a", role="chain")
        events = AgentEventStream(workbench_root)
        agent = AgentCore(repository, events, IdleAdapter(), session_id="chain-session")
        orchestrator = WorkbenchOrchestrator(
            repository,
            events,
            main_session_id="main-session",
            context_provider=NodeOperationContextProvider(project_root),
        )
        orchestrator.register_chain("chain-a", "chain-session", agent)
        ChainStore(workbench_root).create_root(
            chain_id="chain-a",
            run_family_id="family-source",
            active_head_run_id=run_id,
            agent_session_id="chain-session",
        )
        context_fingerprint = "nocv1:declared-model-terms"
        proposal = admit_proposal(orchestrator,
            chain_id="chain-a",
            operation_id="operation.multi_step",
            target={
                "run_id": run_id,
                "node_ref": "stage:source",
                "artifact_id": artifact_id,
            },
            preconditions=node_conditions(
                "node-operation-context/v1", context_fingerprint, run_id, "single_candidate",
            ),
            changes={
                "steps": [
                    workflow_step("estimate", "model.genesis", {
                        "model_family": "ols",
                        "covariance": "unadjusted",
                        "branches": [
                            {
                                "branch_id": "curved",
                                "outcome": "response",
                                "predictors": ["exposure"],
                                "categorical": ["segment"],
                                "polynomials": [
                                    {"column": "exposure", "degree": 2}
                                ],
                            }
                        ],
                    }),
                    dependent_step("test_terms", "model.joint_f_test", ["estimate"], {
                        "branch_id": "curved",
                        "term_selectors": [
                            {"kind": "polynomial", "column": "exposure"},
                            {"kind": "categorical", "column": "segment"},
                        ],
                    }),
                    dependent_step(
                        "stationary_point", "model.quadratic_stationary_point", ["estimate"], {"branch_id": "curved", "column": "exposure"}),
                ]
            },
            evidence_refs=["profile:fixture"],
            expected_effect=["estimate declared OLS branch and post-estimation evidence"],
            risks=["model semantics require user confirmation"],
        )
        before_confirmation = list(orchestrator.operation_store.list_records())
        assert before_confirmation == []

        record = orchestrator.confirm_proposal(
            proposal.proposal_id,
            revision=proposal.revision,
            fingerprint=proposal.fingerprint,
            actor_type="user",
            current_context_fingerprint=context_fingerprint,
            current_active_head_run_id=run_id,
        )
        from workbench.agent import workflow
        from workbench.agent.proposals import ProposalStaleError

        built = []
        make = workflow._make_step

        def tracked(**kw):
            built.append(kw["step_id"])
            return make(**kw)

        async def recover():
            return await orchestrator.execute_confirmed_operation(
                record.record_id, project_root=project_root, current_context_fingerprint=context_fingerprint,
                current_active_head_run_id=run_id, allow_recovery=True)

        monkeypatch.setattr(workflow, "_make_step", tracked)
        if drift is True:
            original = {**record.execution, "workflow_plan_fingerprint": "sha256:" + "b" * 64}
            orchestrator.operation_store.append_status(record.record_id, record.status, execution=original)
            with pytest.raises(ProposalStaleError, match="workflow plan"):
                await recover()
            assert orchestrator.operation_store.get(record.record_id).execution == original
            assert not (project_root / "workbench" / "workflows").exists()
            return
        unrelated = project_root / "runs" / "other"
        unrelated.mkdir()
        (unrelated / "artifacts_index.json").write_text(json.dumps({"schema_version": 1, "artifacts": [{
            "artifact_type": "post_estimation", "artifact_id": "unrelated", "path": "missing.json", "sha256": "a"*64}]}))
        if drift:
            from workbench.agent import orchestration_operation_handler as handler
            from workbench.agent.execution import InjectedOperationCrash, NoopFailpoint
            from workbench.agent.workflow import WorkflowStateStore
            from workbench.operation_approvals import OperationApprovalStore

            class CrashAtBinding:
                def hit(self, point, current):
                    if point == "after_effect_binding":
                        raise InjectedOperationCrash(point)

            orchestrator.failpoint = CrashAtBinding()
            with pytest.raises(InjectedOperationCrash):
                await recover()
            orchestrator.failpoint = NoopFailpoint()
            bound = orchestrator.operation_store.get(record.record_id)
            store = WorkflowStateStore(project_root, bound.execution["bindings"]["workflow_id"])
            OperationApprovalStore(orchestrator.operation_store.root).revoke(bound.execution["approval_id"], actor_type="user")
            if drift == "lost_checkpoint":
                store.path.rename(store.path.with_suffix(".interrupted"))
            dispatched = []
            monkeypatch.setattr(handler, "execute_workflow", lambda *args: dispatched.append(True))
            resumed = await recover()
            assert not dispatched, "Reconcile only the already bound effect after approval revocation"
            assert resumed.status == ("completed" if drift == "reconcile" else "failed"), resumed.error
            assert resumed.execution["bindings"] == bound.execution["bindings"]
            if drift == "reconcile":
                assert len(resumed.outputs["post_estimation_results"]) == 2
            return
        completed = await recover()
        assert completed.status == "completed", completed.error
        assert len(built) == len(set(built)) == len(record.changes["steps"]), "Reuse one verified workflow draft"
        state = completed.outputs["workflow_state"]
        assert state["status"] == "completed"
        assert state["steps"]["test_terms"]["artifact_ids"]
        assert state["steps"]["stationary_point"]["artifact_ids"]

        # The operation record is what the Agent transcript renders. Without
        # the results here a confirmed workflow reports only that it finished,
        # and the question that prompted it stays unanswered on screen.
        results = completed.outputs["post_estimation_results"]
        assert {entry["operation_id"] for entry in results} == {
            "model.joint_f_test",
            "model.quadratic_stationary_point",
        }
        assert {entry["workflow_id"] for entry in results} == {
            completed.outputs["workflow_id"]
        }
        stationary = next(
            entry
            for entry in results
            if entry["operation_id"] == "model.quadratic_stationary_point"
        )
        assert stationary["workflow_step_id"] == "stationary_point"
        assert stationary["result"]["column"] == "exposure"
        assert isinstance(stationary["result"]["stationary_point"], float)
        child_operations = [
            item
            for item in orchestrator.operation_store.list_records()
            if item.record_id != record.record_id
        ]
        assert {item.operation_id for item in child_operations} == {
            "model.genesis",
            "model.joint_f_test",
            "model.quadratic_stationary_point",
        }
        assert {item.status for item in child_operations} == {"completed"}
        from workbench.contracts.common.errors import WorkflowExecutionError
        from workbench.agent.workflow import WorkflowStateStore

        draft = orchestrator._compile_workflow_record(completed, project_root=project_root)
        saved = WorkflowStateStore(project_root, draft.workflow_id).current()
        from workbench.services.research_history import completed_products as collect
        from workbench.artifacts import sha256_file
        from dataclasses import replace
        assert collect(project_root, draft, saved) == results
        folder = project_root / "runs" / run_id
        index = folder / "artifacts_index.json"
        metadata = json.loads(index.read_text())
        item = next(i for i in metadata["artifacts"] if i["artifact_id"] == stationary["artifact_id"])
        index.write_text(json.dumps({**metadata, "artifacts": [*metadata["artifacts"], item]}))
        with pytest.raises(WorkflowExecutionError):
            collect(project_root, draft, saved)
        index.write_text(json.dumps(metadata))
        proof = saved.steps["stationary_point"]
        assert proof.product_sha256 == item["sha256"], "Bind every result to the bytes published before recovery"
        for ids in ((), ("wrong",), (item["artifact_id"], item["artifact_id"])):
            bad = replace(saved, steps={**saved.steps, proof.step_id: replace(proof, artifact_ids=ids)})
            with pytest.raises(WorkflowExecutionError):
                collect(project_root, draft, bad)
        legacy = replace(saved, steps={key: replace(step, product_sha256=None) for key, step in saved.steps.items()})
        assert collect(project_root, draft, legacy) == results
        path = folder / item["path"]
        replacement = json.loads(path.read_text())
        replacement["result"]["stationary_point"] = 12345.0
        path.write_text(json.dumps(replacement))
        original = index.read_bytes()
        item["sha256"] = sha256_file(path)
        index.write_text(json.dumps(metadata))
        with pytest.raises(WorkflowExecutionError):
            collect(project_root, draft, saved)
        index.write_bytes(original)
        path.write_text("{}")
        with pytest.raises(WorkflowExecutionError):
            collect(project_root, draft, saved)

    asyncio.run(scenario())

"""Failure containment and resume for a compiled workflow plan.

Previously exercised through a server-side preset; the invariants belong to the
executor, not to any assignment, so they now run on a composed plan.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from tests.workflow_fixtures import compile_fixture_workflow
from workbench.agent.workflow import (
    WorkflowExecutionError,
    WorkflowExecutor,
    WorkflowStepResult,
    WorkflowStateStore,
)


def _ok(step_id: str) -> WorkflowStepResult:
    return WorkflowStepResult(
        artifact_ids=[f"artifact-{step_id}"],
        row_counts={"source": 24},
        payload={"result": "bounded"},
    )


def test_failed_step_blocks_dependents_and_preserves_completed_steps(tmp_path) -> None:
    """A dependent of a failed step is blocked, never quietly skipped."""
    draft = compile_fixture_workflow(workflow_id="wf-resume-a")
    calls: list[str] = []

    def execute(step, _results):
        calls.append(step.step_id)
        if step.step_id == "split":
            return WorkflowStepResult(
                artifact_ids=[], row_counts={}, empty_group_values=[99], payload={}
            )
        return _ok(step.step_id)

    state = WorkflowExecutor(tmp_path).execute(draft, execute)

    assert state.status == "failed"
    assert state.steps["detail"].status == "completed"
    assert state.steps["split"].status == "failed"
    # `compare` depends on the failure; `report` depends on `compare`.
    assert state.steps["compare"].status == "blocked"
    assert state.steps["report"].status == "blocked"
    # Independent steps that had already run keep their results.
    assert state.steps["grouped"].status == "completed"
    assert "compare" not in calls


@pytest.mark.parametrize("mutation", ["workflow", "step_id", "step_fingerprint", "missing", "status", "unfinished_parent"])
def test_resume_rejects_foreign_or_inconsistent_checkpoints_before_any_dispatch(tmp_path, mutation):
    import json

    draft = compile_fixture_workflow(workflow_id="wf-owned")
    executor = WorkflowExecutor(tmp_path)
    completed = executor.execute(draft, lambda step, _: _ok(step.step_id))
    state = completed.to_dict()
    path = WorkflowStateStore(tmp_path, draft.workflow_id).path
    if mutation == "workflow":
        state["workflow_id"] = "wf-another"
    elif mutation == "unfinished_parent":
        state["status"] = "failed"
        state["steps"]["split"]["status"] = "pending"
    elif mutation == "missing":
        state["steps"].pop("detail")
    else:
        field = "fingerprint" if mutation == "step_fingerprint" else mutation
        state["steps"]["detail"][field] = "pending" if field == "status" else "other"
    path.write_text(json.dumps(state) + "\n")
    before = path.read_bytes()
    with pytest.raises(WorkflowExecutionError):
        executor.execute(draft, lambda *_: pytest.fail("Never dispatch against an unverified checkpoint"))
    assert path.read_bytes() == before, "Verify the complete workflow and step identity before resumption"


def _registered_workflow(tmp_path, workflow_id):
    from tests.test_workflow_runtime import _compile, _frame, _uploaded_source
    from workbench.services.workflow_runtime import build_workflow_step_executor

    frame = _frame(60)
    project, run, table, _ = _uploaded_source(tmp_path, frame)
    draft = _compile((run, table), frame, workflow_id=workflow_id)
    return WorkflowExecutor(project), draft, build_workflow_step_executor(project, draft)


def test_verified_terminal_resume_neither_rewrites_nor_exposes_past_snapshots(tmp_path, monkeypatch):
    from workbench import native_research_runtime as runtime

    executor, draft, execute = _registered_workflow(tmp_path, "wf-complete")
    saved = executor.execute(draft, execute)
    assert saved.status == "completed"
    store = WorkflowStateStore(executor.project_root, draft.workflow_id)
    before = store.path.read_bytes()
    decode = runtime.load_request_json
    returned = []

    def observe(row):
        returned.append(len(row))
        return decode(row)

    monkeypatch.setattr(runtime, "load_request_json", observe)
    after = executor.execute(draft, lambda *_: pytest.fail("Do not repeat a completed step"))
    assert after == saved
    assert store.path.read_bytes() == before, "Never reopen a verified terminal workflow"
    assert returned == [len(before.rstrip(b"\n").rsplit(b"\n", 1)[-1]) + 1], "Only the final checkpoint may cross the bridge"


def test_two_workers_resuming_one_workflow_do_not_run_the_same_step(tmp_path):
    executor, draft, real = _registered_workflow(tmp_path, "wf-concurrent")
    entered, overlap, release = Event(), Event(), Event()
    calls = []

    def execute_step(step, done):
        calls.append(step.step_id)
        if len(calls) == 1:
            entered.set()
            assert release.wait(8)
        elif not release.is_set():
            overlap.set()
        return real(step, done)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(executor.execute, draft, execute_step)
        assert entered.wait(8)
        second = pool.submit(WorkflowExecutor(executor.project_root).execute, draft, execute_step)
        try:
            assert not overlap.wait(0.25), "Serialize the read/dispatch/publication cycle for a workflow"
        finally:
            release.set()
        assert first.result() == second.result()
        assert first.result().status == "completed"
    assert calls == [step.step_id for step in draft.steps]


@pytest.mark.parametrize("after_write", [True, False])
def test_an_interrupted_audit_does_not_turn_published_success_into_a_retry(tmp_path, monkeypatch, after_write):
    from workbench.exploration_log import ExplorationLog

    draft = compile_fixture_workflow(workflow_id="wf-audit")
    log = ExplorationLog(tmp_path, workflow_id=draft.workflow_id)
    publish = ExplorationLog.append_event
    calls = []

    def execute_step(step, done):
        calls.append(step.step_id)
        return _ok(step.step_id)

    def interrupt(self, event):
        if event["status"] != "completed":
            return publish(self, event)
        if after_write:
            publish(self, event)
        raise OSError("interrupted audit")

    with monkeypatch.context() as patch:
        patch.setattr(ExplorationLog, "append_event", interrupt)
        with pytest.raises(OSError, match="interrupted audit"):
            WorkflowExecutor(tmp_path).execute(draft, execute_step)
    saved = WorkflowStateStore(tmp_path, draft.workflow_id).current(draft)
    assert saved.steps[calls[0]].status == "completed"
    assert WorkflowExecutor(tmp_path).execute(draft, execute_step).status == "completed"
    assert calls == [step.step_id for step in draft.steps]
    assert [row["workflow_step_id"] for row in log.read_events() if row["status"] == "completed"] == calls


def test_resume_reuses_completed_steps_and_rejects_a_changed_source(tmp_path) -> None:
    draft = compile_fixture_workflow(workflow_id="wf-resume-b")

    def failing(step, _results):
        if step.step_id == "detail":
            raise WorkflowExecutionError("simulated step failure")
        return _ok(step.step_id)

    first = WorkflowExecutor(tmp_path).execute(draft, failing)
    assert first.status == "failed"

    second_calls: list[str] = []

    def succeeding(step, _results):
        second_calls.append(step.step_id)
        return _ok(step.step_id)

    second = WorkflowExecutor(tmp_path).execute(draft, succeeding)

    assert second.status == "completed"
    assert "detail" in second_calls
    # Steps that completed in the first pass are not re-executed.
    assert "grouped" not in second_calls
    assert "missing" not in second_calls

    with pytest.raises(WorkflowExecutionError, match="source fingerprint changed"):
        WorkflowExecutor(tmp_path).execute(
            compile_fixture_workflow(
                workflow_id="wf-resume-b", source_fingerprint="sha256:source-2"
            ),
            succeeding,
        )

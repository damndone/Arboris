"""An operation whose result is a new run points every read at that run instead of artifact ids."""
import pytest

from tests.test_agent_context_tools import _write_completed_workflow_result, _write_project_run
from tests.test_agent_operation_artifact_bindings import _inspect, _request
from workbench.agent.context_tools_support.summaries_operations import _bounded_completed_operation
from workbench.agent.operations import OperationRecordStore
from workbench.agent.proposals import ProposalConfirmation
from workbench.agent.tools import ToolVisibleError


def rerun_without_artifacts(tmp_path):
    root = tmp_path / "project"
    _write_project_run(root)
    _write_project_run(root, run_id="run-refit")
    record_id, _ = _write_completed_workflow_result(root)
    store = OperationRecordStore(root / "workbench")
    outputs = store.get(record_id).outputs
    for step in outputs["workflow_state"]["steps"].values():
        step["artifact_ids"] = []
    outputs["child_run_id"] = "run-refit"
    return root, store.append_status(record_id, "completed", outputs=outputs)


def test_completed_operation_names_the_exact_read_of_its_produced_run(tmp_path):
    _, record = rerun_without_artifacts(tmp_path)
    summary = _bounded_completed_operation(record)
    assert summary["artifact_ids"] == []
    assert summary["produced_run_id"] == "run-refit"
    assert summary["read_result_with"] == {"tool_id": "read_reports", "arguments": {"run_id": "run-refit"}}


@pytest.mark.parametrize("guess", ["model", "coefficients", "html"])
def test_a_guessed_artifact_is_redirected_to_the_produced_run(tmp_path, guess):
    root, record = rerun_without_artifacts(tmp_path)
    with pytest.raises(ToolVisibleError, match="OPERATION_ARTIFACT_NOT_DECLARED") as error:
        _inspect(root, _request(record, guess))
    message = str(error.value)
    assert "declares no artifacts" in message and 'read_reports(run_id="run-refit")' in message


def test_an_operation_without_a_produced_run_keeps_the_declared_list(tmp_path):
    root, record = rerun_without_artifacts(tmp_path)
    outputs = dict(record.outputs)
    outputs.pop("child_run_id")
    record = OperationRecordStore(root / "workbench").append_status(record.record_id, "completed", outputs=outputs)
    assert "read_result_with" not in _bounded_completed_operation(record)
    with pytest.raises(ToolVisibleError, match=r"Declared ids \(bounded\): \[\]"):
        _inspect(root, _request(record, "model"))


def test_reading_a_failed_operation_names_its_status_and_cause(tmp_path):
    root = tmp_path / "project"
    _write_project_run(root)
    store = OperationRecordStore(root / "workbench")
    pending = store.create_pending(ProposalConfirmation(
        proposal_id="proposal-failed", operation_id="operation.multi_step", operation_version="v1", revision=1,
        fingerprint="sha256:proposal-failed", session_id="chain-session", chain_id="chain-a", command_id="command-failed",
        target={"run_id": "run-a", "node_ref": "model:ols_1"}, preconditions={"active_head_run_id": "run-a"},
        actor_type="user", confirmed_at="2026-12-04T00:00:00+00:00", status="confirmed", changes={"steps": []}))
    cause = "rmst_compare: SURVIVAL_TAU_REQUIRED: tau must be explicitly declared"
    record = store.append_status(pending.record_id, "failed", error={"message": cause})
    artifact_id = "km_curves"
    with pytest.raises(ToolVisibleError, match="OPERATION_RESULT_NOT_COMPLETED") as error:
        _inspect(root, _request(record, artifact_id))
    message = str(error.value)
    assert f"ended failed: {cause}" in message and "produced no artifacts" in message

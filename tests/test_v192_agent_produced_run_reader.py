"""An operation whose result is a new run points every read at that run instead of artifact ids."""
import hashlib
import json
from dataclasses import replace

import pytest

from tests.test_agent_context_tools import _write_completed_workflow_result, _write_project_run
from tests.test_agent_operation_artifact_bindings import _inspect, _request
from workbench.agent.context_tools_support.summaries_operations import _bounded_completed_operation
from workbench.agent.operations import OperationRecordStore
from workbench.agent.proposals import ProposalConfirmation
from workbench.agent.tools import ToolVisibleError
from workbench.refusals import refusal_fix


@pytest.mark.parametrize("change", ["bytes", "missing_digest", "duplicate_id", "duplicate_key", "symlink", "index_link"])
def test_local_operation_reads_require_one_registered_unchanged_file(tmp_path, change):
    root = tmp_path / "project"
    _write_project_run(root)
    record_id, artifact_id = _write_completed_workflow_result(root)
    record = OperationRecordStore(root / "workbench").get(record_id)
    request = _request(record, artifact_id)
    assert _inspect(root, request)["artifact_evidence"]["result"]["variables"]["outcome"]["mean"] == 2.5
    registry = root / "runs/run-a/artifacts_index.json"
    index = json.loads(registry.read_bytes())
    [slot] = index["artifacts"]
    path = registry.parent / slot["path"]
    if change == "bytes":
        path.write_bytes(path.read_bytes().replace(b"2.5", b"933.5"))
    elif change == "missing_digest":
        del slot["sha256"]
    elif change == "duplicate_id":
        index["artifacts"].append(dict(slot))
    elif change == "duplicate_key":
        path.write_bytes(b'{"result":{},' + path.read_bytes()[1:])
        slot["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    elif change == "symlink":
        original = path.rename(path.with_suffix(".backup"))
        path.symlink_to(original)
    elif change == "index_link":
        original = registry.rename(registry.with_suffix(".backup"))
        registry.symlink_to(original)
    registry.write_text(json.dumps(index))
    with pytest.raises(ToolVisibleError, match="OPERATION_ARTIFACT_UNAVAILABLE"):
        _inspect(root, request)


def test_completion_discovery_reuses_one_index_per_run_and_refreshes_on_next_read(tmp_path, monkeypatch):
    from workbench.agent.context_tools import NodeOperationContextProvider
    from workbench.services.pinned_run_directory import PinnedRunDirectory

    root = tmp_path / "project"
    _write_project_run(root)
    ids = [f"item{i}" for i in range(12)]
    record_id, _ = _write_completed_workflow_result(root, declared=ids)
    record = OperationRecordStore(root / "workbench").get(record_id)
    index = root / "runs/run-a/artifacts_index.json"
    slots = [dict(artifact_id=key, path=key + ".json") for key in ids]
    index.write_text(json.dumps({"artifacts": slots}))
    reads = []
    read = PinnedRunDirectory._read_regular_snapshot

    def observed(pinned, parts, limit):
        reads.append((pinned.run_id, parts))
        return read(pinned, parts, limit)

    monkeypatch.setattr(PinnedRunDirectory, "_read_regular_snapshot", observed)
    provider = NodeOperationContextProvider(root)
    assert [ref["artifact_id"] for ref in provider._completion_refs(record)] == ids
    index.write_text(json.dumps({"artifacts": slots + [slots[0]]}))
    assert [ref["artifact_id"] for ref in provider._completion_refs(record)] == ids[1:]
    assert reads == [("run-a", ("artifacts_index.json",))] * 2


def test_workflow_alias_must_not_choose_one_of_two_producers(tmp_path):
    root = tmp_path / "project"
    _write_project_run(root)
    store = OperationRecordStore(root / "workbench")
    for proposal in ("first", "second"):
        record_id, artifact_id = _write_completed_workflow_result(root, proposal_id=proposal)
        record = store.append_status(record_id, "completed", execution={"workflow_id": "alias"})
    with pytest.raises(ToolVisibleError, match="AMBIGUOUS"):
        _inspect(root, replace(_request(record, artifact_id), operation_record_id="alias"))
    assert _inspect(root, _request(record, artifact_id))["artifact_evidence"]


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
    assert "declares no artifacts" in str(error.value)
    assert refusal_fix(error.value) == {"next_call": {"tool_id": "read_reports", "arguments": {"run_id": "run-refit"}}}


def test_an_operation_without_a_produced_run_keeps_the_declared_list(tmp_path):
    root, record = rerun_without_artifacts(tmp_path)
    outputs = dict(record.outputs)
    outputs.pop("child_run_id")
    record = OperationRecordStore(root / "workbench").append_status(record.record_id, "completed", outputs=outputs)
    assert "read_result_with" not in _bounded_completed_operation(record)
    with pytest.raises(ToolVisibleError, match="declares no artifacts and produced no run") as error:
        _inspect(root, _request(record, "model"))
    assert refusal_fix(error.value)["next_call"] == {"tool_id": "inspect_completed_operations", "arguments": {
        "run_id": record.target["run_id"], "node_id": record.target["node_ref"]}}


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

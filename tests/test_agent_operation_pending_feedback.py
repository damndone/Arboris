"""Recorded rerun reads stay closed while their parent receipt is nonterminal."""
from __future__ import annotations

from dataclasses import replace
import json

import pytest

from tests.operation_request_fixtures import write_project_run as _write_project_run
from workbench.agent.context_tools import NodeOperationContextProvider
from workbench.agent.context_tools_support.requests import InspectOperationArtifactRequest
from workbench.agent import operation_records
from workbench.agent.tools import ToolVisibleError


# Public request/record metadata from the two v6-r30 leverage Auto refusals;
# no task text, observation data, model answers or scoring material is used.
RUN = "20261029_210515_767950_7a54c524"
SESSION = "agent_chain_9a9b324c5fcb4cc38cf857c9d442178a"
CHAIN = "run:" + RUN
RECORDED = [
    ("oprec_d0673fbca42463ad046a0d42", "20261029_210823_279799_fee47759"),
    ("oprec_e2ac94c4fe8255a87f0ce25f", "20261029_211034_240688_8996d47e"),
]
GENERIC = ("OPERATION_RESULT_NOT_IN_SCOPE: the completed operation is not "
           "available in this Chain and node scope.")


def _recorded_read(tmp_path, recorded, *, change=None):
    root = tmp_path / "project"
    record_id, child_run = recorded
    _write_project_run(root, run_id=RUN)
    _write_project_run(root, run_id=child_run)
    record = operation_records.OperationRecord(
        record_id=record_id, operation_id="model.rerun", operation_version="v1",
        proposal_id="recorded-proposal", proposal_revision=1, proposal_fingerprint="recorded-fingerprint",
        agent_session_id=SESSION, chain_id=CHAIN, command_id="recorded-command",
        target={"run_id": RUN, "node_ref": "model:ols_1"}, preconditions={},
        actor_type="agent", status="running", confirmation={},
        execution={"bindings": {"child_run_id": child_run}},
        outputs={"status": "running", "target_run_id": child_run},
        created_at="2026-10-29T21:08:23+00:00", updated_at="2026-10-29T21:08:24+00:00",
    )
    if change:
        record = replace(record, **change)
    store = operation_records.OperationRecordStore(root / "workbench")
    path = store.records_dir / (record_id + ".jsonl")
    path.write_text(json.dumps(record.to_dict()) + "\n")
    request = InspectOperationArtifactRequest(
        request_id="recorded-read", owner_run_id=RUN, op_node_id="model:ols_1",
        active_head_run_id=RUN, operation_record_id=record_id, artifact_id="ols_1",
    )
    return root, path, request


@pytest.mark.parametrize("recorded", RECORDED, ids=[row[0] for row in RECORDED])
def test_recorded_running_parent_reports_persisted_state_without_reading_artifact(tmp_path, monkeypatch, recorded):
    root, path, request = _recorded_read(tmp_path, recorded)
    before = path.read_bytes()
    from workbench.agent.context_tools_support import workflow_results
    def forbidden(*args):
        pytest.fail("an unfinished parent receipt cannot authorize artifact reading")
    monkeypatch.setattr(workflow_results, "_resolve_operation_artifact", forbidden)
    with pytest.raises(ToolVisibleError, match="OPERATION_RESULT_NOT_COMPLETED") as caught:
        NodeOperationContextProvider(root).inspect_operation_artifact(request, chain_id=CHAIN, session_id=SESSION)
    message = str(caught.value)
    assert "last persisted status: running" in message
    assert "no completed operation receipt" in message
    assert "does not prove a process is running" in message
    assert "Do not automatically rerun" in message
    assert "reconcile" in message and "human" in message
    assert path.read_bytes() == before


@pytest.mark.parametrize("change", [
    {"agent_session_id": "private-session"},
    {"chain_id": "private-chain"},
    {"target": {"run_id": "private-run", "node_ref": "model:ols_1"}},
    {"target": {"run_id": RUN, "node_ref": "model:private"}},
    {"workflow_step_id": "private-child-step"},
])
def test_nonterminal_status_is_not_disclosed_outside_existing_record_scope(tmp_path, change):
    root, path, request = _recorded_read(tmp_path, RECORDED[0], change=change)
    before = path.read_bytes()
    provider = NodeOperationContextProvider(root)
    with pytest.raises(ToolVisibleError) as caught:
        provider.inspect_operation_artifact(request, chain_id=CHAIN, session_id=SESSION)
    unknown = replace(request, operation_record_id="oprec_" + "0" * 24)
    with pytest.raises(ToolVisibleError) as absent:
        provider.inspect_operation_artifact(unknown, chain_id=CHAIN, session_id=SESSION)
    assert str(caught.value).startswith(GENERIC)
    assert str(caught.value) == str(absent.value)
    assert path.read_bytes() == before


@pytest.mark.parametrize(("requested", "reader"), [
    ("20261204_213230_055442_f5932e78", 'read_reports(run_id="20261204_213230_055442_f5932e78")'),
    ("model:ols_1", 'op_node_id="model:ols_1"'),
    ("6812a77b82004b9e9498702ea7aa3b24", "inspect_completed_operations lists"),
])
def test_an_id_that_names_no_operation_is_pointed_at_the_read_its_shape_names(tmp_path, requested, reader):
    root, _, request = _recorded_read(tmp_path, RECORDED[0])
    with pytest.raises(ToolVisibleError) as caught:
        NodeOperationContextProvider(root).inspect_operation_artifact(
            replace(request, operation_record_id=requested), chain_id=CHAIN, session_id=SESSION)
    assert str(caught.value).startswith(GENERIC) and reader in str(caught.value)


def test_failed_parent_stays_closed_and_names_its_status(tmp_path):
    root, path, request = _recorded_read(tmp_path, RECORDED[0], change={"status": "failed"})
    before = path.read_bytes()
    with pytest.raises(ToolVisibleError) as caught:
        NodeOperationContextProvider(root).inspect_operation_artifact(request, chain_id=CHAIN, session_id=SESSION)
    message = str(caught.value)
    assert message.startswith("OPERATION_RESULT_NOT_COMPLETED: operation ")
    assert "ended failed" in message and "produced no artifacts" in message
    assert path.read_bytes() == before


@pytest.mark.parametrize("target", [
    {"run_id": RECORDED[0][1], "node_ref": "model:ols_1"},
])
def test_a_completed_owned_parent_is_read_where_it_ran_whatever_coordinates_the_call_gives(tmp_path, target):
    """The record says where it ran; the Agent no longer copies coordinates back (2,119 live runs: about 250
    OPERATION_RESULT_NOT_IN_SCOPE refusals were reads of this conversation's own completed operations)."""
    root, path, request = _recorded_read(tmp_path, RECORDED[0], change={
        "status": "completed", "target": target,
        "outputs": {"status": "completed", "target_run_id": RECORDED[0][1]},
    })
    before = path.read_bytes()
    with pytest.raises(ToolVisibleError) as caught:
        NodeOperationContextProvider(root).inspect_operation_artifact(request, chain_id=CHAIN, session_id=SESSION)
    message = str(caught.value)
    assert message.startswith("OPERATION_ARTIFACT_NOT_DECLARED: this operation declares no artifacts")
    assert "NOT_IN_SCOPE" not in message and "call again" not in message
    assert path.read_bytes() == before

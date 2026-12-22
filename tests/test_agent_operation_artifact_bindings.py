"""Completed workflow references must round-trip without guessing artifact ids."""

from __future__ import annotations

import hashlib
import json
import uuid
from types import SimpleNamespace

import pytest

from workbench.agent.delegation import _evidence
from workbench.agent.model_ref_binding import earlier_model_branches
from workbench.agent.orchestration_proposals import OrchestrationProposals
from workbench.repository.plans import PlanError, PlanStore
from workbench.agent.context_tools import NodeOperationContextProvider
from tests.test_agent_context_tools import (
    _write_completed_workflow_result,
    _write_project_run,
)
from workbench.agent.context_tools_support.requests import InspectOperationArtifactRequest
from workbench.agent.operations import OperationRecordStore
from workbench.agent.operation_outcome import outcome, outcome_extras, outcome_text
from workbench.agent.tools import ToolVisibleError
from workbench.agent.context_tools_support.workflow_results import reader_for_requested_id
from workbench.agent.request_details import result_reference
from workbench.refusals import refusal_fix


def _completed_branch(tmp_path, *, with_inputs=False):
    root = tmp_path / "project"
    _write_project_run(root)
    record_id, artifact_id = _write_completed_workflow_result(root)
    child = root / "runs" / "run-child"
    child.mkdir()
    payload = {"result": {"statistic": 3.25, "raw_rows": [{"private": 9}]}}
    content = json.dumps(payload)
    (child / "test.json").write_text(content)
    (child / "artifacts_index.json").write_text(json.dumps({"artifacts": [{
        "artifact_id": artifact_id, "artifact_type": "statistical_test", "path": "test.json",
        **({"inputs": []} if with_inputs else {}),
        "sha256": hashlib.sha256(content.encode()).hexdigest(),
    }]}))
    store = OperationRecordStore(root / "workbench")
    original = store.get(record_id)
    outputs = original.outputs
    step = outputs["workflow_state"]["steps"]["summary"]
    step["artifact_ids"] = [f"run-child:{artifact_id}"]
    step["model_branches"] = [{"branch_id": "main", "run_id": "run-child",
                              "model_id": "ols_1", "artifact_ids": [artifact_id]}]
    record = store.append_status(record_id, "completed", outputs=outputs)
    return root, record, artifact_id


def _request(record, artifact_id):
    return InspectOperationArtifactRequest(
        request_id="read", owner_run_id="run-a", op_node_id="model:ols_1",
        active_head_run_id="run-a", operation_record_id=record.record_id, artifact_id=artifact_id,
    )


def _inspect(root, request, *, chain_id="chain-a"):
    return NodeOperationContextProvider(root).inspect_operation_artifact(
        request, chain_id=chain_id, session_id="chain-session",
    )


@pytest.mark.parametrize("status", ["failed", "running"])
def test_incomplete_step_has_no_public_result_under_a_completed_parent(tmp_path, status):
    root = tmp_path / "project"
    _write_project_run(root)
    key, item = _write_completed_workflow_result(root)
    store = OperationRecordStore(root / "workbench")
    outputs = store.get(key).outputs
    outputs["workflow_state"]["steps"]["summary"]["status"] = status
    record = store.append_status(key, "completed", outputs=outputs)
    provider = NodeOperationContextProvider(root)
    [entry] = provider.executed_workflow_results(record)
    assert not entry["artifacts"], "publish only artifacts from completed workflow steps"
    assert not provider._completion_refs(record)
    with pytest.raises(ToolVisibleError, match="OPERATION_ARTIFACT_UNAVAILABLE"):
        _inspect(root, _request(record, item))


@pytest.mark.parametrize("conflict", ["workflow", "outputs", "identity", "verification", "error", "step", "duplicate"])
def test_contradictions_do_not_release_workflow_evidence_or_advance_a_plan(tmp_path, conflict):
    root, record, artifact = _completed_branch(tmp_path)
    state = record.outputs["workflow_state"]
    step = state["steps"]["summary"]
    updates = {"outputs": record.outputs}
    if conflict == "workflow":
        state["status"] = "failed"
    elif conflict == "outputs":
        record.outputs["status"] = "running"
    elif conflict == "identity":
        record.outputs["workflow_id"] = "different"
    elif conflict == "verification":
        updates["verification"] = {"passed": False}
    elif conflict == "error":
        updates["error"] = {"message": "failed"}
    elif conflict == "step":
        step["step_id"] = "different"
    else:
        state["steps"] = [dict(step, step_id="summary")] * 2
    record = OperationRecordStore(root / "workbench").append_status(record.record_id, "completed", **updates)
    provider = NodeOperationContextProvider(root)

    assert not earlier_model_branches(root, chain_id=record.chain_id, session_id=record.agent_session_id)
    assert not OrchestrationProposals._fit_result(record)["executed"]
    assert not provider._completion_refs(record), "Resolve the complete record before exposing any reference"
    assert not provider.executed_workflow_results(record)
    with pytest.raises(ToolVisibleError):
        _inspect(root, _request(record, artifact))
    with pytest.raises(PlanError, match="inconsistent"):
        PlanStore(root / "workbench").apply_receipt(record.agent_session_id, record)
    facts = outcome(root, record.to_dict())
    facts.update(outcome_extras(root, record.agent_session_id, record, receipt=facts))
    assert not {"results", "model_nodes", "model_estimates", "plan_steps_marked"}.intersection(facts)
    assert facts["status"] == record.status == "completed"
    assert "unverified" in outcome_text(facts) and "3.25" not in outcome_text(facts)


def test_legacy_step_arrays_resolve_only_a_unique_completed_owner(tmp_path):
    root, record, artifact = _completed_branch(tmp_path)
    state = record.outputs["workflow_state"]
    state["steps"] = [dict(state["steps"]["summary"], step_id="summary")]
    record = OperationRecordStore(root / "workbench").append_status(record.record_id, "completed", outputs=record.outputs)
    steps = earlier_model_branches(root, chain_id=record.chain_id, session_id=record.agent_session_id)
    assert steps["summary"][0]["run_id"] == "run-child"
    assert _inspect(root, _request(record, artifact))["artifact_evidence"]["result"] == {"statistic": 3.25}


def test_delegation_rechecks_the_registered_child_and_not_a_self_reported_path(tmp_path, monkeypatch):
    root, record, artifact = _completed_branch(tmp_path, with_inputs=True)
    provider = NodeOperationContextProvider(root)
    caller = SimpleNamespace(context_provider=provider, data_operation_project_root=root)
    rows, [ref] = _evidence(caller, record)
    assert ref["source_run_id"] == "run-child" and ref["registered_artifact_id"] == artifact
    monkeypatch.setattr(provider, "executed_workflow_results", lambda record: rows)
    item = rows[0]["artifacts"][0]
    for field in ("source_run_id", "registered_artifact_id", "operation_record_id", "artifact_id", "sha256", "artifact_type"):
        with monkeypatch.context() as changed, pytest.raises(ToolVisibleError):
            changed.setitem(ref, field, "wrong")
            _evidence(caller, record)
    with monkeypatch.context() as changed, pytest.raises(ToolVisibleError) as denied:
        changed.setitem(item["result"], "statistic", 93.25)
        _evidence(caller, record)
    action = refusal_fix(denied.value)["next_call"]
    assert action == {"tool_id": "inspect_operation_artifact",
                      "arguments": {"operation_record_id": record.record_id, "artifact_id": item["artifact_id"]}}
    assert _inspect(root, _request(record, action["arguments"]["artifact_id"]))["artifact_evidence"]["result"]["statistic"] == 3.25
    (root / "runs/run-child/test.json").write_text("{}")
    with pytest.raises(ToolVisibleError):
        _evidence(caller, record)


def test_delegation_requires_input_registration_even_for_a_readable_result(tmp_path):
    root, record, _ = _completed_branch(tmp_path)
    provider = NodeOperationContextProvider(root)
    assert provider.executed_workflow_results(record)[0]["artifacts"][0]["result"]
    with pytest.raises(ToolVisibleError):
        _evidence(SimpleNamespace(context_provider=provider, data_operation_project_root=root), record)


def test_exact_emitted_child_artifact_round_trips_through_parent_scope(tmp_path):
    root, record, artifact_id = _completed_branch(tmp_path)
    qualified = f"run-child:{artifact_id}"
    evidence = _inspect(root, _request(record, qualified))["artifact_evidence"]
    assert evidence["available"] is True
    assert evidence["result"] == {"statistic": 3.25}
    assert evidence["evidence_ref"]["artifact_id"] == qualified
    assert evidence["evidence_ref"]["source_run_id"] == "run-child"
    assert evidence["evidence_ref"]["registered_artifact_id"] == artifact_id


def test_execution_receipt_supplies_exact_read_arguments_and_model_run(tmp_path):
    root, record, artifact_id = _completed_branch(tmp_path)
    provider = NodeOperationContextProvider(root)
    entry = provider.executed_workflow_results(record)[0]
    item = entry["artifacts"][0]
    assert item["result"] == {"statistic": 3.25}
    assert entry["model_branches"] == [{"branch_id": "main", "run_id": "run-child", "model_id": "ols_1"}]
    assert entry["read_with"] == {
        "owner_run_id": "run-a", "op_node_id": "model:ols_1", "active_head_run_id": "run-a",
        "operation_record_id": record.record_id,
    }
    # A reader can use the receipt verbatim, including the run-qualified id.
    request = InspectOperationArtifactRequest(request_id="read", **entry["read_with"], artifact_id=item["artifact_id"])
    assert _inspect(root, request)["artifact_evidence"]["result"] == item["result"]


def test_a_bare_id_naming_one_declaration_reads_it_and_any_other_is_refused_with_declarations(tmp_path):
    root, record, artifact_id = _completed_branch(tmp_path)
    evidence = _inspect(root, _request(record, artifact_id))["artifact_evidence"]
    assert evidence["evidence_ref"]["artifact_id"] == f"run-child:{artifact_id}"
    with pytest.raises(ToolVisibleError, match="OPERATION_ARTIFACT_NOT_DECLARED") as error:
        _inspect(root, _request(record, "no_such_artifact"))
    message = str(error.value)
    assert refusal_fix(error.value) == {"field": "artifact_id", "choices": [f"run-child:{artifact_id}"]}
    assert "Do not remove" in message
    assert len(message) < 4000


@pytest.mark.parametrize("change", ["branch_run", "branch_artifact", "step_status", "digest"])
def test_qualified_reference_requires_completed_branch_binding_and_registered_digest(tmp_path, change):
    root, record, artifact_id = _completed_branch(tmp_path)
    step = record.outputs["workflow_state"]["steps"]["summary"]
    if change == "branch_run":
        step["model_branches"][0]["run_id"] = "other-run"
    elif change == "branch_artifact":
        step["model_branches"][0]["artifact_ids"] = []
    elif change == "step_status":
        step["status"] = "failed"
    else:
        (root / "runs" / "run-child" / "test.json").write_text('{"result":{"statistic":99}}')
    OperationRecordStore(root / "workbench").append_status(record.record_id, "completed", outputs=record.outputs)
    with pytest.raises(ToolVisibleError, match="OPERATION_ARTIFACT_UNAVAILABLE"):
        _inspect(root, _request(record, f"run-child:{artifact_id}"))


def test_qualified_reference_does_not_disclose_foreign_chain_declarations(tmp_path):
    root, record, artifact_id = _completed_branch(tmp_path)
    with pytest.raises(ToolVisibleError, match="OPERATION_RESULT_NOT_IN_SCOPE") as error:
        _inspect(root, _request(record, artifact_id), chain_id="foreign-chain")
    assert "run-child" not in str(error.value)


def test_receipt_does_not_offer_an_unbound_child_as_available(tmp_path):
    root, record, artifact_id = _completed_branch(tmp_path)
    record.outputs["workflow_state"]["steps"]["summary"]["model_branches"] = []
    entry = NodeOperationContextProvider(root).executed_workflow_results(record)[0]
    assert entry["artifacts"] == []
    assert entry["artifacts_without_result_view"] == [f"run-child:{artifact_id}"]


def test_outcome_names_model_reader_and_reads_artifacts_by_id(tmp_path):
    root, record, _artifact_id = _completed_branch(tmp_path)
    results = NodeOperationContextProvider(root).executed_workflow_results(record)
    text = outcome_text({"operation_id": record.operation_id, "status": "completed", "results": results})
    assert 'model branches ["run-child"]' in text
    assert "call it only for runs_not_shown or terms_not_shown" in text
    assert '"runs_not_shown": ["run-child"]' in text
    assert "call inspect_operation_artifact with its artifact_id alone" in text
    assert "unavailable artifacts are not numerical evidence" in text
    assert '"owner_run_id"' not in text


def test_model_artifact_keeps_public_projection_closed_and_names_existing_reader(tmp_path):
    root, record, artifact_id = _completed_branch(tmp_path)
    index = root / "runs" / "run-child" / "artifacts_index.json"
    registry = json.loads(index.read_text())
    registry["artifacts"][0]["artifact_type"] = "model_result"
    index.write_text(json.dumps(registry))
    evidence = _inspect(root, _request(record, f"run-child:{artifact_id}"))["artifact_evidence"]
    assert evidence["available"] is False
    assert evidence["result"] is None
    assert 'inspect_project_model_coefficients using run_ids ["run-child"]' in evidence["reason"]


def test_child_non_json_artifacts_are_not_parsed_as_public_results(tmp_path):
    root, record, artifact_id = _completed_branch(tmp_path)
    child = root / "runs" / "run-child"
    # Even parseable content does not authorize reading a dataset/media file.
    (child / "test.json").rename(child / "source.parquet")
    index = child / "artifacts_index.json"
    registry = json.loads(index.read_text())
    registry["artifacts"][0]["path"] = "source.parquet"
    index.write_text(json.dumps(registry))
    entry = NodeOperationContextProvider(root).executed_workflow_results(record)[0]
    assert entry["artifacts"] == [] and entry["artifacts_without_result_view"] == [f"run-child:{artifact_id}"]
    with pytest.raises(ToolVisibleError, match="a .parquet file"):
        _inspect(root, _request(record, f"run-child:{artifact_id}"))


def _fitted_branch(tmp_path, coefficients):
    root, record, artifact_id = _completed_branch(tmp_path)
    results = root / "runs" / "run-child" / "model_results"
    results.mkdir()
    results.joinpath("ols_1.json").write_text(json.dumps({
        "model_id": "ols_1", "model_type": "ols", "nobs": 100, "y_column": "y", "x_columns": list(coefficients),
        "coefficients": {term: {"estimate": value, "std_error": 0.5, "p_value": 0.01} for term, value in coefficients.items()},
    }))
    return root, record


def test_executed_fit_carries_the_coefficient_view_so_no_separate_read_is_needed(tmp_path):
    root, record = _fitted_branch(tmp_path, {"Intercept": 0.25, "x1": 1.2})
    provider = NodeOperationContextProvider(root)
    [entry] = provider.executed_workflow_results(record)
    estimates = entry["model_estimates"]
    from workbench.agent.context_tools_support.requests import InspectProjectModelCoefficientsRequest
    direct = provider.inspect_project_model_coefficients(
        InspectProjectModelCoefficientsRequest(run_ids=("run-child",), terms=("Intercept", "x1")))
    assert estimates["models"] == direct["models"]
    assert estimates["runs_not_shown"] == []
    text = outcome_text({"operation_id": record.operation_id, "status": "completed", "results": [entry]})
    assert '"estimate": 1.2' in text and '"term": "x1"' in text


def test_estimates_name_the_terms_they_leave_out(tmp_path):
    from workbench.agent.context_tools_support.workflow_results import ESTIMATED_TERMS
    terms = {f"x{index}": float(index) for index in range(ESTIMATED_TERMS + 3)}
    root, record = _fitted_branch(tmp_path, terms)
    [model] = NodeOperationContextProvider(root).executed_workflow_results(record)[0]["model_estimates"]["models"]
    assert len(model["coefficients"]) == ESTIMATED_TERMS
    assert model["terms_not_shown"] == list(terms)[ESTIMATED_TERMS:]


def _refused_report(tmp_path, renderings):
    root, record, artifact_id = _completed_branch(tmp_path)
    child = root / "runs" / "run-child"
    index = json.loads((child / "artifacts_index.json").read_text())
    store = OperationRecordStore(root / "workbench")
    outputs = store.get(record.record_id).outputs
    step = outputs["workflow_state"]["steps"]["summary"]
    for name, suffix, content in renderings:
        filename = f"{name}.{suffix}"
        (child / filename).write_text(content)
        index["artifacts"].append({"artifact_id": name, "artifact_type": "report", "path": filename,
                                   "sha256": hashlib.sha256(content.encode()).hexdigest()})
        step["artifact_ids"].append(f"run-child:{name}")
        step["model_branches"][0]["artifact_ids"].append(name)
    (child / "artifacts_index.json").write_text(json.dumps(index))
    record = store.append_status(record.record_id, "completed", outputs=outputs)
    with pytest.raises(ToolVisibleError, match="OPERATION_ARTIFACT_UNAVAILABLE") as error:
        _inspect(root, _request(record, "run-child:report"))
    assert f"run-child:{artifact_id}" in str(error.value)
    return str(error.value)


def test_a_report_file_refusal_names_the_declared_json_artifacts(tmp_path):
    message = _refused_report(tmp_path, [("report", "txt", "Price and demand\n\ncoefficient -3.71")])
    assert "not a JSON result" in message


def test_a_report_file_refusal_names_only_the_alternatives_a_read_can_open(tmp_path):
    formats = [("report", "txt"), ("report_pdf", "pdf"), ("report_xlsx", "xlsx")]
    message = _refused_report(tmp_path, [(name, suffix, f"{name} rendered") for name, suffix in formats])
    assert "report_pdf" not in message and "report_xlsx" not in message


def _split(reference):
    entry_id, _, digest = reference.partition(".")
    return entry_id, digest


def _read(record_id, artifact_id):
    return InspectOperationArtifactRequest(
        request_id="read", owner_run_id="run-a", op_node_id="model:ols_1",
        active_head_run_id="run-a", operation_record_id=record_id, artifact_id=artifact_id,
    )


def test_the_refusal_names_the_whole_reference_the_halves_came_from(tmp_path):
    root, _, _ = _completed_branch(tmp_path)
    reference = result_reference(str(root), "chain-session", uuid.uuid4().hex, "inspect_data_schema", "{}")
    with pytest.raises(ToolVisibleError, match="OPERATION_RESULT_NOT_IN_SCOPE") as error:
        _inspect(root, _read(*_split(reference)))
    assert f"inspect_request_details(references=[{json.dumps(reference)}])" in str(error.value)
    assert "inspect_completed_operations" not in str(error.value)


def test_an_entry_shaped_id_without_a_digest_keeps_the_record_reader():
    """Only both halves together name one reference; half of one could be any other id."""
    hint = reader_for_requested_id(uuid.uuid4().hex, "run-child:artifact")
    assert "inspect_completed_operations" in hint and "inspect_request_details" not in hint


@pytest.mark.parametrize("requested,reader", [
    ("oprec_" + "a" * 24, "inspect_completed_operations"),
    ("20261209_062116_315737_7953abda", "read_reports"),
    ("stage:cleaned", "inspect_result_summary"),
    ("A" * 32, "inspect_completed_operations"),
])
def test_other_id_shapes_keep_their_reader(requested, reader):
    hint = reader_for_requested_id(requested, "f" * 64)
    assert reader in hint and "inspect_request_details" not in hint


def test_a_real_record_is_still_read(tmp_path):
    root, record, artifact_id = _completed_branch(tmp_path)
    assert _inspect(root, _read(record.record_id, f"run-child:{artifact_id}"))

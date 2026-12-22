"""A run with only imported data records a metadata edit from its data, through one path for the GUI and the Agent.

QRData 008/009 (panel qr55-ask-4684a355): asked whether a column is categorical, the Agent tried to record its
measurement level on an import-only run and was refused; the Variable view refused it too.
"""
from __future__ import annotations

import hashlib
import io
import json
from tests.operation_request_fixtures import RunRequests
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from tests.operation_request_fixtures import project_request
from workbench.agent.operations import OperationRegistry
from workbench.agent.orchestration_tools import OrchestrationTools
from workbench.agent.tools import _TOOL_NOTES, ToolVisibleError
from workbench.api import app
from workbench.projects import create_project
from workbench.services import rerun_service
from workbench.services.rerun_service import (
    RerunService,
    RerunServiceError,
    RerunSubmissionRequest,
    data_record_node,
    metadata_record_nodes,
    run_record_node,
)

client = TestClient(app)


def _frame() -> pd.DataFrame:
    rng = np.random.default_rng(8)
    n = 60
    return pd.DataFrame({
        "income": rng.normal(50, 9, n).round(3),
        "region": rng.integers(1, 4, n).astype(float),
        "hours": rng.normal(38, 4, n).round(1),
    }).assign(hours=lambda frame: frame["hours"].where(frame.index % 9 != 0, -99.0))


_wait = RunRequests(client, 400).wait


def _post_run(root: Path, data: dict[str, str]) -> str:
    buffer = io.BytesIO(_frame().to_csv(index=False).encode())
    created = client.post("/runs", data={"project_root": str(root), **data},
                          files={"file": ("survey.csv", buffer, "text/csv")})
    assert created.status_code == 200, created.text
    run_id = created.json()["run_id"]
    assert _wait(root, run_id) == "completed"
    return run_id


def _import(root: Path) -> str:
    """The import an evaluation seeds (agent_eval_run._seed): the run has data and no model."""
    from workbench.events import get_event_manager
    from workbench.services.run_service import _submit_run

    assert get_event_manager().try_acquire_slot()
    run_id = _submit_run(root, form={"mode": "import", "model_type": "auto", "y": "", "x": ""},
                         upload_bytes=_frame().to_csv(index=False).encode(), upload_filename="survey.csv",
                         started_at="test-seed")["run_id"]
    assert _wait(root, run_id) == "completed"
    return run_id


@pytest.fixture(scope="module")
def runs(tmp_path_factory):
    root = create_project(tmp_path_factory.mktemp("data-only-metadata"), "p").root
    imported = _import(root)
    fitted = _post_run(root, {"mode": "auto", "model_type": "ols", "y": "income", "x": "hours"})
    return root, imported, fitted


def _tree_digest(run_root: Path) -> dict[str, str]:
    return {str(path.relative_to(run_root)): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(run_root.rglob("*")) if path.is_file()}


def _inputs(root: Path, run_id: str) -> dict:
    return json.loads((root / "runs" / run_id / "run_inputs.json").read_text())


def _cleaned(root: Path, run_id: str) -> pd.DataFrame:
    return pd.read_parquet(root / "runs" / run_id / "processed" / "cleaned_dataset.parquet")


def test_an_import_only_run_is_recorded_from_its_cleaned_data_and_a_model_run_from_its_model(runs):
    root, imported, fitted = runs
    assert metadata_record_nodes(root, imported) == ["stage:cleaned"]
    assert run_record_node(root, imported) == "stage:cleaned"
    assert run_record_node(root, fitted).startswith("model:")
    assert metadata_record_nodes(root, fitted) == rerun_service.editable_rerun_nodes(root, fitted)


def test_the_variable_view_records_a_level_on_an_import_only_run_without_changing_its_data(runs):
    root, imported, _fitted = runs
    before = _tree_digest(root / "runs" / imported)
    response = project_request(
        client.post, f"/runs/{imported}/metadata", root, {"labels": {"measurement_level": {"region": "nominal"},
        "variable_labels": {"income": "Monthly income"}}},
    )
    assert response.status_code == 200, response.text
    child = response.json()["run_id"]
    assert child != imported and _wait(root, child) == "completed"
    assert _tree_digest(root / "runs" / imported) == before
    inputs = _inputs(root, child)
    assert inputs["rerun_of"] == imported and inputs["from_node"] == "stage:cleaned"
    assert inputs["rerun_reason"] == "metadata_edit" and inputs["form"]["mode"] == "import"
    assert inputs["form"]["labels"]["measurement_level"] == {"region": "nominal"}
    assert inputs["form"]["labels"]["variable_labels"] == {"income": "Monthly income"}
    parent, edited = _cleaned(root, imported), _cleaned(root, child)
    pd.testing.assert_frame_equal(parent, edited, check_exact=True)
    assert parent.to_numpy().tobytes() == edited.to_numpy().tobytes()
    nodes = client.get(f"/runs/{child}/datasets", params={"project_root": str(root)}).json()["datasets"]
    assert [node["node_id"] for node in nodes][:2] == ["stage:raw", "stage:cleaned"]
    assert not any(node["stage"] == "model" for node in nodes)
    variables = client.get(f"/runs/{child}/datasets/variables",
                           params={"project_root": str(root), "node_id": "stage:cleaned"}).json()["variables"]
    region = next(variable for variable in variables if variable["name"] == "region")
    assert region["measurement_level"] == "nominal"


@pytest.mark.parametrize("incremental_cache", ["0", "1"])
def test_a_missing_code_on_an_import_only_run_applies_as_on_a_model_run(runs, monkeypatch, incremental_cache):
    monkeypatch.setenv("WORKBENCH_INCREMENTAL_CACHE", incremental_cache)
    root, imported, _fitted = runs
    response = project_request(
        client.post, f"/runs/{imported}/metadata", root, {"labels": {"user_missing_values": {"hours": [-99]}}})
    assert response.status_code == 200, response.text
    child = response.json()["run_id"]
    assert _wait(root, child) == "completed"
    parent, edited = _cleaned(root, imported), _cleaned(root, child)
    coded = parent["hours"] == -99.0
    assert coded.any() and edited.loc[coded, "hours"].isna().all()
    pd.testing.assert_frame_equal(parent.loc[~coded], edited.loc[~coded], check_exact=True)
    pd.testing.assert_frame_equal(parent.drop(columns="hours"), edited.drop(columns="hours"), check_exact=True)


def test_a_model_run_is_still_re_estimated_from_its_model_node(runs):
    root, _imported, fitted = runs
    response = project_request(
        client.post, f"/runs/{fitted}/metadata", root, {"labels": {"variable_labels": {"hours": "Weekly hours"}}})
    assert response.status_code == 200, response.text
    child = response.json()["run_id"]
    assert _wait(root, child) == "completed"
    assert _inputs(root, child)["from_node"] == run_record_node(root, fitted)
    assert _inputs(root, child)["from_node"].startswith("model:")
    model_files = sorted(path.name for path in (root / "runs" / fitted / "model_results").glob("*.json"))
    assert any("coefficients" in json.loads((root / "runs" / fitted / "model_results" / name).read_text())
               for name in model_files)
    for name in model_files:
        parent = json.loads((root / "runs" / fitted / "model_results" / name).read_text())
        edited = json.loads((root / "runs" / child / "model_results" / name).read_text())
        for key in ("coefficients", "nobs", "r_squared", "llf", "point_estimation_fingerprint"):
            assert parent.get(key) == edited.get(key)


@pytest.mark.parametrize("request_kwargs,code", [
    ({"from_node": "stage:raw", "metadata_edit": True}, "node_not_editable"),
    ({"from_node": "stage:cleaned", "metadata_edit": False}, "node_not_editable"),
    ({"from_node": "stage:cleaned", "metadata_edit": True, "op_overrides": {"labels": {}, "y": "income"}},
     "invalid_overrides"),
])
def test_the_service_admits_a_data_node_only_as_a_labels_edit_from_the_record_node(runs, request_kwargs, code):
    root, imported, _fitted = runs
    request = RerunSubmissionRequest(source_run_id=imported, rerun_reason="metadata_edit",
                                     **{"op_overrides": {"labels": {"variable_labels": {"income": "x"}}},
                                        **request_kwargs})
    with pytest.raises(RerunServiceError) as refused:
        RerunService(root).submit(request)
    assert refused.value.code == code


def test_a_model_run_never_records_from_its_data_node(runs):
    root, _imported, fitted = runs
    with pytest.raises(RerunServiceError) as refused:
        RerunService(root).submit(RerunSubmissionRequest(
            source_run_id=fitted, from_node="stage:cleaned", metadata_edit=True,
            op_overrides={"labels": {"variable_labels": {"income": "x"}}}, rerun_reason="metadata_edit"))
    assert refused.value.code == "node_not_editable"


def test_a_run_whose_saved_request_names_another_mode_has_no_data_record_node(tmp_path):
    root = create_project(tmp_path, "other-mode").root
    run_id = _import(root)
    inputs_path = root / "runs" / run_id / "run_inputs.json"
    inputs = json.loads(inputs_path.read_text())
    inputs["form"].pop("mode")
    inputs_path.write_text(json.dumps(inputs))
    assert data_record_node(root, run_id) is None and run_record_node(root, run_id) is None
    refused = project_request(
        client.post, f"/runs/{run_id}/metadata", root, {"labels": {"measurement_level": {"region": "nominal"}}})
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "METADATA_EDIT_NO_EDITABLE_NODE"


def _resolved(root, arguments):
    notes: list[str] = []
    token = _TOOL_NOTES.set(notes)
    try:
        tools = SimpleNamespace(operation_registry=OperationRegistry(), data_operation_project_root=root)
        return OrchestrationTools._run_target_recorded(tools, arguments), notes
    finally:
        _TOOL_NOTES.reset(token)


def _edit(run_id, node_ref, operation_id="metadata.edit"):
    return {"operation_id": operation_id, "operation_version": "v1", "target": {"run_id": run_id, "node_ref": node_ref},
            "changes": {"labels": {"measurement_level": {"region": "nominal"}}}}


def test_the_agent_records_from_the_node_the_variable_view_uses(runs):
    root, imported, _fitted = runs
    assert _resolved(root, _edit(imported, "stage:cleaned")) == (_edit(imported, "stage:cleaned"), [])
    resolved, notes = _resolved(root, _edit(imported, "stage:raw"))
    assert resolved["target"]["node_ref"] == "stage:cleaned" and "whole run" in notes[0]


def test_the_agent_preflight_accepts_the_data_record_node_and_names_it_otherwise(runs):
    from workbench.agent.operation_handlers.proposal_arguments import _require_editable_rerun_target

    root, imported, _fitted = runs
    run_root = root / "runs" / imported
    _require_editable_rerun_target(run_root, imported, _edit(imported, "stage:cleaned"))
    with pytest.raises(ToolVisibleError, match="RUN_EDIT_TARGET_NOT_RECORDABLE.*stage:cleaned"):
        _require_editable_rerun_target(run_root, imported, _edit(imported, "stage:raw"))
    with pytest.raises(ToolVisibleError, match="MODEL_RERUN_TARGET_NOT_EDITABLE"):
        _require_editable_rerun_target(run_root, imported, _edit(imported, "stage:cleaned", "model.rerun"))


def test_the_agent_reads_the_contract_on_an_import_only_run_with_node_tools_unchanged(runs):
    from workbench.agent.context_tools import NodeOperationContextProvider
    from workbench.agent.context_tools_support.requests import InspectOperationContractRequest

    root, imported, _fitted = runs
    request = InspectOperationContractRequest(request_id="r", owner_run_id=imported, op_node_id="stage:cleaned",
                                              active_head_run_id=imported, operation_id="metadata.edit")
    contract = NodeOperationContextProvider(root).inspect_operation_contract(
        request, operation_registry=OperationRegistry())["contract"]
    assert contract["recorded_from"] == "stage:cleaned" and contract["applies_to"] == "the whole run"


def test_the_agent_preflight_passes_an_import_only_metadata_edit_to_the_shared_declaration_check(runs, monkeypatch):
    from workbench.agent.context_tools import NodeOperationContextProvider
    from workbench.agent.orchestrator import WorkbenchOrchestrator

    root, imported, _fitted = runs
    host = SimpleNamespace(context_provider=NodeOperationContextProvider(root))
    from workbench.services import rerun_service as service
    from workbench.graph_store import GraphStore
    from unittest.mock import Mock
    graph = GraphStore.read
    count = Mock(side_effect=graph)
    monkeypatch.setattr(GraphStore, "read", lambda *a, **k: count(*a, **k))
    forms = Mock(wraps=service.read_run_inputs)
    monkeypatch.setattr(service, "read_run_inputs", forms)
    fingerprint = WorkbenchOrchestrator._preflight_model_rerun_declarations(
        host, _edit(imported, "stage:cleaned"), metadata_edit=True)
    assert isinstance(fingerprint, str) and len(fingerprint) == 64
    assert (count.call_count, forms.call_count) == (1, 1), "Read the same graph and form for target checks and proposal evidence"
    with pytest.raises(ToolVisibleError, match="MEASUREMENT_LEVEL_UNKNOWN_COLUMN"):
        WorkbenchOrchestrator._preflight_model_rerun_declarations(
            host, {**_edit(imported, "stage:cleaned"),
                   "changes": {"labels": {"measurement_level": {"not_a_column": "nominal"}}}}, metadata_edit=True)


def test_a_confirmed_agent_edit_on_an_import_only_run_executes_and_reconciles_like_a_model_rerun(runs):
    from tests.test_rerun_service import _workbench_context
    from workbench.services.rerun_service import RerunReconciliationRequest, saved_rerun_input_fingerprint

    root, imported, _fitted = runs
    context = {**_workbench_context(root, imported, "stage:cleaned"), "operation_id": "metadata.edit"}
    overrides = {"labels": {"measurement_level": {"region": "ordinal"}}}
    submitted = RerunService(root).submit(RerunSubmissionRequest(
        source_run_id=imported, from_node="stage:cleaned", op_overrides=overrides, rerun_reason="agent_confirmed",
        rerun_from={"owner_run_id": imported, "op_node_id": "stage:cleaned"}, workbench_context=context,
        metadata_edit=True, rerun_input_fingerprint=saved_rerun_input_fingerprint(root, imported)))
    assert _wait(root, submitted.run_id) == "completed"
    reconciled = RerunService(root).reconcile_submission(RerunReconciliationRequest(
        source_run_id=imported, target_run_id=submitted.run_id, from_node="stage:cleaned",
        op_overrides=overrides, workbench_context=context))
    assert reconciled.status == "completed" and reconciled.verification["passed"]
    assert reconciled.verification["changed_fields"] == ["labels"]
    pd.testing.assert_frame_equal(_cleaned(root, imported), _cleaned(root, submitted.run_id), check_exact=True)

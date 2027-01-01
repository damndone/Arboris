"""The manual API executes declared workflows through the shared lifecycle."""

import json

import pandas as pd
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.operation_request_fixtures import assert_status, project_get
from tests.workflow_fixtures import dependent_step, workflow_step
from tests.test_data_column_cast import _source_project
from workbench.api_errors import register_error_handlers


@pytest.fixture
def client():
    from workbench.http.operation_routes import router

    app = FastAPI()
    register_error_handlers(app)
    app.include_router(router)
    return TestClient(app)


@pytest.fixture
def source(tmp_path):
    root, run_id, artifact_id = _source_project(tmp_path, pd.DataFrame({"x": [1, 2, 3, 4], "g": [0, 0, 1, 1]}))
    return root, {"kind": "dataset_node", "run_id": run_id, "node_id": "stage:source", "artifact_id": artifact_id}


def _explore():
    return workflow_step("summary", "statistical.explore", {"operation": "summarize", "selected_columns": ["x"]})


def _post(client, root, body):
    return client.post("/operations/run", params={"project_root": str(root)}, json=body)


def _confirm(client, root, preview):
    return _post(client, root, {"mode": "confirm", "request_id": preview["request_id"],
                               "preview_id": preview["preview_id"], "fingerprint": preview["fingerprint"]})


def test_readonly_execute_replays_one_persisted_ui_operation(client, source, monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError("manual operations must not construct a model provider")

    monkeypatch.setattr("workbench.agent.model.OpenAICompatibleModelAdapter.__init__", forbidden)
    monkeypatch.setattr("workbench.llm.config.load_llm_config", forbidden)
    root, target = source
    body = {"mode": "execute", "request_id": "summary-1", "target": target, "steps": [_explore()]}
    response = _post(client, root, body)
    assert_status(response, 200)
    first = response.json()
    assert first["status"] == "completed", first
    assert first["steps"][0]["artifact_refs"]
    assert _post(client, root, body).json() == first
    records = [json.loads(line) for line in (root / "workbench" / "analysis_ledger.jsonl").read_text().splitlines()]
    assert len(records) == 1
    assert records[0]["actor"] == "user"
    assert records[0]["source"] == "POST /operations/run"
    conflict = _post(client, root, {**body, "steps": [{**_explore(), "spec": {"operation": "misstable"}}]})
    assert conflict.status_code == 409
    path = root / "workbench" / "workflows" / f"{first['workflow_id']}.jsonl"
    state = json.loads(path.read_text().splitlines()[-1])
    for key in ("workflow_id", "plan_fingerprint"):
        path.write_text(json.dumps({**state, key: "other"}) + "\n")
        wrong = _post(client, root, body)
        assert wrong.status_code == 409 and "WORKFLOW_RECEIPT_INVALID" in wrong.text, "Reject a mismatched receipt"


@pytest.mark.parametrize("field", ["changes", "actor_type", "confirmation", "command_id", "identity",
                                   "verification", "child", "effect", "approval", "projection"])
def test_replay_requires_the_original_approved_request(client, source, field):
    root, target = source
    body = {"mode": "execute", "request_id": "audit", "target": target, "steps": [_explore()]}
    result = _post(client, root, body).json()
    assert result["status"] == "completed"
    path = root / "workbench" / "operation-records" / (result["operation_record_id"] + ".jsonl")
    last = json.loads(path.read_text().splitlines()[-1])
    if field == "child":
        [child] = [item for item in path.parent.glob("*.jsonl") if item != path]
        child.rename(child.with_suffix(".absent"))
    elif field == "verification":
        last[field]["passed"] = False
    elif field == "effect":
        last["effect_status"] = "unbound"
    elif field == "projection":
        last["projection_status"] = "pending"
    elif field == "approval":
        last["execution"]["approval_id"] = "other"
    elif field == "changes":
        last[field]["steps"][0]["spec"]["selected_columns"] = ["g"]
    elif field == "confirmation":
        last[field]["actor_type"] = "human_cli"
    elif field == "identity":
        last["record_id"] = "other"
    else:
        last[field] = "human_cli"
    with path.open("a") as stream:
        stream.write(json.dumps(last) + "\n")
    ledger = root / "workbench" / "analysis_ledger.jsonl"
    before = ledger.read_bytes()
    receipt = _post(client, root, body)
    assert receipt.status_code == 409, "Refuse journal drift before replaying an operation or crediting the ledger"
    assert ledger.read_bytes() == before


@pytest.mark.parametrize("change", ["types_before", "types_after", "file", "registered", "unchanged", "preexisting"])
def test_exploration_confirmation_rechecks_source_and_output(client, source, change):
    root, target = source
    run = root / "runs" / target["run_id"]
    sidecar = run / "data.schema.json"
    if change in {"unchanged", "preexisting"}:
        sidecar.write_text('{"dtypes":{"g":"bool"}}')
    body = {"mode": "preview", "request_id": "read", "target": target, "steps": [_explore()]}
    preview = _post(client, root, body).json()
    if change != "types_before":
        completed = _confirm(client, root, preview)
        assert completed.json()["status"] == "completed"
        assert _confirm(client, root, preview).json() == completed.json()
    if change == "unchanged":
        return
    if change.startswith("types") or change == "preexisting":
        sidecar.write_text('{"dtypes":{"x":"bool"}}')
    else:
        from workbench.artifacts import artifact_index_transaction, sha256_file, write_json

        with artifact_index_transaction(run) as index:
            row, = (r for r in index["artifacts"] if r["artifact_type"] == "statistical_exploration")
            path = run / row["path"]
            write_json(path, {**json.loads(path.read_text()), "result": {"n": 99}})
            if change == "registered":
                row["sha256"] = sha256_file(path)
    assert _confirm(client, root, preview).status_code == 409, "Recheck the reviewed schema and published exploration"


@pytest.mark.parametrize("copy_preview", [False, True])
def test_confirmation_only_applies_to_the_project_that_was_reviewed(client, source, tmp_path, copy_preview):
    import shutil

    root, target = source
    copy = tmp_path / "other"
    body = {"mode": "preview", "request_id": "same", "target": target, "steps": [_explore()]}
    if not copy_preview:
        shutil.copytree(root, copy)
    reviewed = _post(client, root, body).json()
    if copy_preview:
        shutil.copytree(root, copy)
    other = _post(client, copy, body).json()
    assert other["preview_id"] == reviewed["preview_id"]
    wrong = _confirm(client, copy, reviewed)
    assert wrong.status_code == 409 and "CONFIRMATION_CONFLICT" in wrong.text, "Bind review to the project directory"
    assert not (copy / "workbench" / "analysis_ledger.jsonl").exists()
    assert _confirm(client, copy, other).json()["status"] == "completed"
    renamed = root.rename(tmp_path / "renamed")
    assert _confirm(client, renamed, reviewed).json()["status"] == "completed"


@pytest.mark.parametrize("mode", ["confirm", "execute"])
@pytest.mark.parametrize("boundary", ["compile", "confirm"])
def test_manual_effect_stays_in_the_reviewed_directory(source, tmp_path, monkeypatch, mode, boundary):
    import shutil
    from workbench.api_errors import WorkbenchAPIError
    from workbench.services import manual_operations as manual
    from workbench.services.operation_service import OperationService

    root, target = source
    body = {"request_id": "moved", "mode": mode, "target": target, "steps": [_explore()]}
    if mode == "confirm":
        preview = manual.run_manual_operation(root, {**body, "mode": "preview"})
        body = {"mode": mode, **{key: preview[key] for key in ("request_id", "preview_id", "fingerprint")}}
    host, name = (manual, "_compile") if boundary == "compile" else (OperationService, "confirm_proposal")
    original = getattr(host, name)

    def relocate(*args, **kwargs):
        result = original(*args, **kwargs)
        shutil.copytree(root.rename(tmp_path / "reviewed"), root)
        return result

    monkeypatch.setattr(host, name, relocate)
    with pytest.raises(WorkbenchAPIError) as exc:
        manual.run_manual_operation(root, body)
    assert exc.value.code == "OPERATION_STALE"
    assert not (root / "workbench" / "analysis_ledger.jsonl").exists()


@pytest.mark.parametrize("interruption, expected", [("record", "confirmed"), ("execute", "pending")])
def test_reopen_confirmed_manual_request_preserves_progress(source, monkeypatch, interruption, expected):
    from workbench.repository.operation_records import OperationRecordStore
    from workbench.services.manual_operations import run_manual_operation
    from workbench.services.operation_service import OperationService

    root, target = source
    body = {"request_id": "retry", "target": target, "steps": [_explore()], "mode": "preview"}
    preview = run_manual_operation(root, body)
    request = {"mode": "confirm", **{k: preview[k] for k in ("request_id", "preview_id", "fingerprint")}}

    def stop(*args, **kwargs):
        raise InterruptedError("stopped")

    with monkeypatch.context() as patch:
        if interruption == "record":
            patch.setattr(OperationRecordStore, "create_pending", stop)
        else:
            patch.setattr(OperationService, "execute_confirmed_operation", stop)
        with pytest.raises(InterruptedError):
            run_manual_operation(root, request)
    opened = run_manual_operation(root, body)
    assert opened["status"] == expected, "Show the existing confirmation or operation on reopen"
    assert opened["next_actions"] == ["resume_in_workbench"]
    result = run_manual_operation(root, request)
    assert result["status"] == "completed" and run_manual_operation(root, body) == result
    if interruption == "execute":
        assert opened["operation_record_id"] == result["operation_record_id"]


def test_declined_manual_request_never_returns_an_approvable_preview(client, source):
    from workbench.repository.proposals import ProposalStore

    root, target = source
    body = {"mode": "preview", "request_id": "closed", "target": target, "steps": [_explore()]}
    preview = _post(client, root, body).json()
    ProposalStore(root / "workbench").decline(preview["preview_id"], actor_type="human_ui")
    for result in (_post(client, root, body), _confirm(client, root, preview)):
        assert result.status_code == 409 and "declined" in result.text
    assert not (root / "workbench" / "analysis_ledger.jsonl").exists()


@pytest.mark.parametrize("field", ["session_id", "chain_id", "command_id", "race"])
def test_manual_confirmation_requires_the_prepared_identity(client, source, monkeypatch, field):
    from workbench.repository.proposals import ProposalStore

    root, target = source
    directory = root / "workbench"
    body = {"mode": "preview", "target": target, "steps": [_explore()]}
    _source_project(root.parent, pd.DataFrame({"x": [5, 6, 7]}), run_id="second")
    first = _post(client, root, {**body, "request_id": "first"}).json()
    other = _post(client, root, {**body, "request_id": "other", "target": {**target, "run_id": "second"}}).json()

    def journal(entry):
        return directory / "proposals" / (entry["preview_id"] + ".jsonl")

    path = journal(first)
    row, alternate = (json.loads(journal(item).read_text()) for item in (first, other))
    key = "session_id" if field == "race" else field
    assert row[key] != alternate[key]
    row[key] = alternate[key]

    def replace():
        path.write_text(json.dumps(row) + "\n")

    if field == "race":
        confirm = ProposalStore.confirm

        def swap(store, *args, **kwargs):
            replace()
            return confirm(store, *args, **kwargs)

        monkeypatch.setattr(ProposalStore, "confirm", swap)
    else:
        replace()
    result = _confirm(client, root, first)
    assert result.status_code == 409, "Match request, chain and session under the proposal lock before recording approval"
    assert len(path.read_text().splitlines()) == 1
    assert not (directory / "analysis_ledger.jsonl").exists()


@pytest.mark.parametrize("origin", ["ui", "cli"])
@pytest.mark.parametrize("operation", ["statistical.explore", "operation.multi_step"])
def test_project_ask_requires_review_before_a_manual_read(source, origin, operation):
    from workbench.operation_approvals import MISSING_PERMISSIONS_REVISION, save_project_permission_settings
    from workbench.services.manual_operations import run_manual_operation

    root, target = source
    rule = {"class": "analyze", "operation_id": operation}
    save_project_permission_settings(root, expected_revision=MISSING_PERMISSIONS_REVISION,
                                     payload={"ask": [rule], "allow": [{"class": "analyze"}]})
    request = {"mode": "execute", "request_id": "explicit", "target": target, "steps": [_explore()]}
    preview = run_manual_operation(root, request, origin=origin)
    assert preview["status"] == "awaiting_confirmation", "Respect explicit project ask on both the parent and each step"
    assert preview["confirmation_required"]
    assert not (root / "workbench" / "analysis_ledger.jsonl").exists()
    approval = {key: preview[key] for key in ("request_id", "preview_id", "fingerprint")}
    result = run_manual_operation(root, dict(mode="confirm", **approval), origin=origin)
    assert result["status"] == "completed"


def test_project_review_changed_after_preview_is_checked_again_before_approval(client, source, monkeypatch):
    from workbench.operation_approvals import MISSING_PERMISSIONS_REVISION, save_project_permission_settings
    from workbench.services.operation_service import OperationService

    root, target = source
    request = {"mode": "execute", "target": target, "request_id": "late-review", "steps": [_explore()]}
    preview = _post(client, root, {**request, "mode": "preview"}).json()
    rule = {"class": "analyze", "operation_id": "statistical.explore"}
    confirm = OperationService.confirm_proposal

    def change(service, *args, **kwargs):
        save_project_permission_settings(root, expected_revision=MISSING_PERMISSIONS_REVISION, payload={"ask": [rule]})
        return confirm(service, *args, **kwargs)

    with monkeypatch.context() as m:
        m.setattr(OperationService, "confirm_proposal", change)
        assert _post(client, root, request).status_code == 403, "Check the policy again before implicit confirmation"
    pending = _post(client, root, request).json()
    assert pending["confirmation_required"] and pending["status"] == "awaiting_confirmation"
    assert pending["fingerprint"] == preview["fingerprint"]
    assert not (root / "workbench" / "analysis_ledger.jsonl").exists()
    assert _confirm(client, root, pending).json()["status"] == "completed"


def test_execution_rechecks_column_types_after_compilation(source):
    from workbench.services.manual_operations import _compile
    from workbench.services.workflow import WorkflowExecutionError, execute_workflow

    root, target = source
    run = root / "runs" / target["run_id"]
    draft, *_ = _compile(root, {"target": target, "steps": [_explore()]}, "review")
    (run / "data.schema.json").write_text('{"dtypes":{"g":"bool"}}')
    with pytest.raises(WorkflowExecutionError, match="types changed"):
        execute_workflow(root, draft)
    assert not (run / "artifacts/statistical_exploration").exists()


def test_replay_compares_the_compiled_step_including_all_typed_fields(client, source):
    from dataclasses import replace
    from workbench.repository.operation_records import OperationRecordStore
    from workbench.services.workflow_operations import missing_workflow_step

    root, target = source
    result = _post(client, root, {"mode": "execute", "request_id": "audit", "target": target, "steps": [_explore()]}).json()
    parent = OperationRecordStore(root / "workbench").get(result["operation_record_id"])
    workflow = parent.outputs["workflow_state"]
    old = replace(parent, changes={"steps": [workflow_step("summary", "statistical.explore",
                                                        {"operation": "summarize", "columns": ["x"]})]})
    assert missing_workflow_step(root, old, workflow) is None, "Match earlier column names to the exact compiled spec"
    old.changes["steps"][0]["spec"]["columns"] = ["g"]
    assert missing_workflow_step(root, old, workflow)


def test_manual_retry_keeps_declared_parameter_types(client, source):
    root, target = source

    def submit(value):
        step = workflow_step("keep", "data.subset", {"row_indices": [value]})
        return _post(client, root, {"mode": "preview", "request_id": "typed", "target": target, "steps": [step]})

    preview = submit(1)
    assert_status(preview, 200)
    assert submit(1).json() == preview.json()
    for value in (1.0, True, "1"):
        conflict = submit(value)
        assert conflict.status_code == 409, "A different argument type cannot inherit an existing preview"
        assert conflict.json()["error"]["code"] == "REQUEST_ID_CONFLICT"
    assert submit(1).json() == preview.json()


@pytest.mark.parametrize("absent", [("agent",), ("llm",), ("agent", "llm"), ()], ids=["absent-agent", "absent-llm", "neither", "disabled"])
def test_standalone_application_requires_neither_agent_nor_network(source, absent):
    import os
    import subprocess
    import sys

    root, target = source
    env = {key: value for key, value in os.environ.items() if not key.startswith(("WORKBENCH_LLM_", "WORKBENCH_AGENT_"))}
    if not absent:
        env["WORKBENCH_AGENT_ENABLED"] = "0"
    subprocess.run([sys.executable, "-B", "-c", """
import json, os, sys
from pathlib import Path

attempts = []
def offline(name, args):
    if name in {"socket.connect", "socket.getaddrinfo"}:
        attempts.append(name)
        raise AssertionError("Manual operation attempted a network connection")
sys.addaudithook(offline)
root, body, absent = json.load(sys.stdin)
for package in absent:
    sys.modules["workbench." + package] = None

from fastapi.testclient import TestClient
from typer.testing import CliRunner
from workbench.api import app
from workbench.cli import app as cli
from workbench.services.operation_catalog import operation_guide
from workbench.services.operation_registry import OperationRegistry

params = {"project_root": root}
with TestClient(app, base_url="http://127.0.0.1") as http:
    health = http.get("/health")
    assert health.status_code == 200 and health.headers["X-Workbench-Agent"] == "disabled"
    assert http.get("/agent/capabilities", params=params).status_code == 404
    assert http.get("/projects/agent-permissions", params=params).status_code == 200
    policy = http.get("/projects/egress", params=params)
    assert policy.status_code == 200 and policy.json()["active_provider"] is None
    assert http.get("/projects/egress/audit", params=params).status_code == 200
    assert http.post("/operations/run", params=params, json=body,
                     headers={"Origin": "https://example.invalid"}).status_code == 403
    catalog = http.get("/operations")
    assert catalog.status_code == 200, catalog.text[:250]
    operations = {row["id"]: row["execution"] for row in catalog.json()["operations"]}
    assert operations.keys() >= {key for key, *_ in OperationRegistry().catalog_entries()}
    assert operations.keys() == {item["id"] for item in operation_guide()}
    assert operations["graph.fork"]["kind"] == "unavailable"
    assert operations["model.custom"]["surface"] == "notebook"
    paths = app.openapi()["paths"]
    assert not any(path.startswith(("/agent/", "/llm/")) for path in paths)
    for execution in operations.values():
        if execution["kind"] != "unavailable":
            assert execution["method"].lower() in paths[execution["path"]]
    preview = http.post("/operations/run", params=params, json=body)
    assert preview.status_code == 200 and preview.json()["status"] == "awaiting_confirmation", preview.text
    confirm = {"mode": "confirm", **{k: preview.json()[k] for k in ("preview_id", "request_id", "fingerprint")}}
    result = http.post("/operations/run", params=params, json=confirm)
    assert result.status_code == 200 and result.json()["status"] == "completed", result.text
    assert http.post("/operations/run", params=params, json=confirm).json() == result.json()
    assert len((Path(root) / "workbench/analysis_ledger.jsonl").read_text().splitlines()) == 1
    response = http.post("/notebooks", params=params, json={"created_by":"ui","title":"Study"})
    assert response.status_code == 201, response.text[:200]
    notebook = response.json()["notebook_id"]
    path = "/notebooks/" + notebook
    note = {"text": "Inspect the sample", "source_ref": f"narrative:{notebook}:title", "source_label": "Study"}
    saved = http.post(path + "/notes", params=params, json=note)
    assert saved.status_code == 200 and http.get(path + "/notes", params=params).json() == [saved.json()]
    assert http.post(path + "/options", params=params).status_code == 200
    planning = http.post(path + "/options/propose", params=params, json={})
    assert planning.status_code == 409 and planning.json()["error"]["code"] == "NOTEBOOK_PLANNING_UNAVAILABLE"
    assert http.post(path + "/options", params=params).json()["options"] == []
help_result = CliRunner().invoke(cli, ["--help"])
assert help_result.exit_code == 0, help_result.output
assert CliRunner().invoke(cli, ["agent", "--help"]).exit_code != 0
assert not [k for k, obj in sys.modules.items() if obj and k.split(".")[:2] in (["workbench", "agent"], ["workbench", "llm"])]
assert not attempts
"""], input=json.dumps([str(root), _subset_then_explore(target), absent]), text=True, env=env, check=True)


def _subset_then_explore(target):
    steps = [
        workflow_step("keep", "data.subset",
            {"columns": ["x", "g"], "filters": [{"column": "x", "op": "gt", "value": 2}]}),
        {**_explore(), "spec": {**_explore()["spec"], "source": {"from_step": "keep", "output": "produced_dataset"}}},
    ]
    return {"mode": "execute", "request_id": "subset-1", "target": target, "steps": steps}


@pytest.mark.parametrize("scenario", ["saved", "upload", "report"])
@pytest.mark.parametrize("origin", ["ui", "cli"])
def test_manual_confirmation_without_agent(source, scenario, origin):
    import subprocess
    import sys

    from workbench.lineage.upload_store import store_upload_bytes

    root, target = source
    if scenario == "report":
        request = _model_request(root)
        request["steps"].append(dependent_step("publish", "report.compose", ["fit"],
            {"required_steps": ["fit"], "formats": ["html", "xlsx"]}))
    else:
        if scenario == "upload":
            sha = store_upload_bytes(root, b"x,g\n1,0\n2,0\n3,1\n4,1\n", filename="table.csv")
            target = {"kind": "upload", "upload_sha256": sha, "filename": "table.csv"}
        request = _subset_then_explore(target)
    subprocess.run([sys.executable, "-B", "-c", """
import json, sys
sys.modules["workbench.agent"] = None
from workbench.services.manual_operations import run_manual_operation

from pathlib import Path
from workbench.services.operation_catalog import operation_catalog

root, request, origin = json.load(sys.stdin)
assert operation_catalog()["total"]
preview = run_manual_operation(root, request, origin=origin)
assert preview["status"] == "awaiting_confirmation"
assert not (Path(root) / "workbench" / "workflows").exists()
confirm = {"mode": "confirm", **{key: preview[key] for key in ("preview_id", "request_id", "fingerprint")}}
result = run_manual_operation(root, confirm, origin=origin)
assert result["status"] == "completed", result
if request["request_id"] == "genesis":
    refs = result["steps"][-1]["artifact_refs"]
    assert {item.get("report_format") for item in refs} >= {"html", "pdf", "xlsx"}
    for item in refs:
        if fmt := item.get("report_format"):
            from workbench.artifacts import sha256_file
            run = Path(root) / "runs" / item["run_id"]
            index = json.loads((run / "artifacts_index.json").read_text())
            entry, = [a for a in index["artifacts"] if a["artifact_id"] == item["artifact_id"]]
            path = run / entry["path"]
            assert path.suffix == "." + fmt and path.stat().st_size and sha256_file(path) == entry["sha256"]
else:
    assert result["steps"][-1]["row_counts"]["source"] == 2
assert run_manual_operation(root, confirm, origin=origin) == result
assert len((Path(root) / "workbench" / "analysis_ledger.jsonl").read_text().splitlines()) == 1
assert not any(k.startswith("workbench.agent.") for k in sys.modules)
"""], text=True, input=json.dumps([str(root), request, origin]), check=True)


@pytest.mark.parametrize("source_mode", ["explicit", "inferred"])
def test_mutation_preview_confirm_and_dependency_use_child_dataset(client, source, source_mode):
    root, target = source
    body = _subset_then_explore(target)
    consumer = body["steps"][1]
    expected = consumer["spec"]["source"]
    if source_mode == "inferred":
        consumer["spec"].pop("source")
        consumer["depends_on"] = ["keep"]
    response = _post(client, root, body)
    assert_status(response, 200)
    preview = response.json()
    assert preview["status"] == "awaiting_confirmation"
    assert preview["steps"][1]["spec"].get("source") == expected, "Review the input that the compiled step actually consumes"
    assert _post(client, root, body).json() == preview
    assert not (root / "workbench" / "workflows").exists()
    response = _confirm(client, root, preview)
    assert_status(response, 200)
    completed = response.json()
    assert completed["status"] == "completed", completed
    assert [step["status"] for step in completed["steps"]] == ["completed", "completed"]
    assert completed["steps"][0]["node_refs"]
    assert completed["steps"][0]["row_counts"]["output"] == 2
    assert _confirm(client, root, preview).json() == completed
    owner = root / "runs" / target["run_id"]
    rows = json.loads((owner / "artifacts_index.json").read_text())["artifacts"]
    table, = [owner / row["path"] for row in rows if row["artifact_type"] == "derived_data"]
    if source_mode == "inferred":
        table = table.with_suffix(".schema.json")
    table.write_bytes(table.read_bytes() + b" ")
    assert _confirm(client, root, preview).status_code == 409, "Verify every persisted input consumed by a resumed step"


def _append_input(tmp_path):
    _, run_id, artifact = _source_project(tmp_path, pd.DataFrame({"x": [5, 6], "g": [1, 1]}), run_id="run_second")
    return workflow_step("append", "data.append", {
        "secondary_run_id": run_id, "secondary_node_id": "stage:source", "secondary_artifact_id": artifact,
        "schema_policy": "union",
    })


def _replace_registered_input(run):
    from hashlib import sha256

    data = run / "data.csv"
    data.write_text("x,g\n51,1\n61,1\n")
    index = run / "artifacts_index.json"
    manifest = json.loads(index.read_text())
    manifest["artifacts"][0]["sha256"] = sha256(data.read_bytes()).hexdigest()
    index.write_text(json.dumps(manifest))


@pytest.mark.parametrize("change", ["registered_data", "types", "primary_types", "unchanged"])
def test_confirmation_binds_each_dataset_and_its_types(client, source, tmp_path, change):
    root, target = source
    step = _append_input(tmp_path)
    response = _post(client, root, {"mode": "preview", "request_id": "join", "target": target, "steps": [step]})
    assert_status(response, 200)
    run = root / "runs" / step["spec"]["secondary_run_id"]
    if change == "registered_data":
        _replace_registered_input(run)
    elif change == "types":
        (run / "data.schema.json").write_text('{"dtypes": {"g": "float64"}}')
    elif change == "primary_types":
        (root / "runs" / target["run_id"] / "data.schema.json").write_text('{"dtypes": {"g": "float64"}}')
    result = _confirm(client, root, response.json())
    if change == "unchanged":
        assert result.json()["status"] == "completed", result.text
        assert result.json()["steps"][0]["row_counts"]["output"] == 6
    else:
        assert result.status_code == 409, "Recheck the approved secondary source before recording confirmation."
        assert not (root / "workbench" / "workflows").exists()


@pytest.mark.parametrize("owner", ["primary", "secondary"])
@pytest.mark.parametrize("change", ["new_digest", "bytes", "types"])
def test_completed_append_rechecks_its_inputs_without_reexecution(client, source, tmp_path, owner, change):
    root, target = source
    step = _append_input(tmp_path)
    preview = _post(client, root, {"mode": "preview", "request_id": "join", "target": target, "steps": [step]}).json()
    completed = _confirm(client, root, preview)
    assert completed.status_code == 200 and completed.json()["status"] == "completed", completed.text
    assert _confirm(client, root, preview).json() == completed.json()
    run = root / "runs" / (target["run_id"] if owner == "primary" else step["spec"]["secondary_run_id"])
    if change == "new_digest":
        _replace_registered_input(run)
    elif change == "bytes":
        (run / "data.csv").write_text("x,g\n8,0\n")
    else:
        (run / "data.schema.json").write_text('{"dtypes": {"g": "float64"}}')
    def outputs():
        return {p: (p.stat().st_size, p.stat().st_mtime_ns) for p in root.rglob("*")
                if p.is_file() and ("derived" in p.parts or p.suffix == ".jsonl")}
    before = outputs()
    result = _confirm(client, root, preview)
    assert result.status_code == 409 and result.json()["error"]["code"] == "WORKFLOW_RECEIPT_INVALID", result.text
    assert before == outputs(), "Keep the original operation and its output when either approved input changes"


def test_replacement_after_compile_cannot_publish_a_different_dataset(source, tmp_path):
    from workbench.agent.workflow import execute_workflow
    from workbench.services.manual_operations import _compile

    root, target = source
    step = _append_input(tmp_path)
    semantic = {"target": target, "steps": [step]}
    draft, *_ = _compile(root, semantic, "before")
    _replace_registered_input(root / "runs" / step["spec"]["secondary_run_id"])
    updated, *_ = _compile(root, semantic, "after")
    assert draft.steps[0].fingerprint != updated.steps[0].fingerprint
    state = execute_workflow(root, draft)
    assert state.steps["append"].status == "failed"
    assert not (root / "runs" / target["run_id"] / "derived").exists()


def test_manual_preview_lists_key_collisions_without_writing_a_child(client, source):
    root, target = source
    step = workflow_step("keys", "data.dedupe", {"columns": ["g"], "keep": "last"})
    response = _post(client, root, {"mode": "preview", "request_id": "keys", "target": target, "steps": [step]})
    assert_status(response, 200)
    lines = " ".join(response.json()["expected_effect"])
    assert "2 duplicate keys" in lines and "4 rows" in lines and "2 rows removed" in lines
    assert not (root / "runs" / target["run_id"] / "derived").exists()
    result = _confirm(client, root, response.json())
    assert result.json()["steps"][0]["row_counts"]["output"] == 2


def test_confirm_rejects_stale_source_and_changed_confirmation(client, source):
    root, target = source
    preview = _post(client, root, {"mode": "preview", "request_id": "stale", "target": target, "steps": [_explore()]}).json()
    wrong = _confirm(client, root, {**preview, "fingerprint": "incorrect"})
    assert wrong.status_code == 409
    (root / "runs" / target["run_id"] / "data.csv").write_text("x,g\n99,0\n")
    response = _confirm(client, root, preview)
    assert_status(response, 409)
    assert not (root / "workbench" / "workflows").exists()


@pytest.mark.parametrize("steps", [
    [workflow_step("bad", "not.registered", {})],
    [{**_explore(), "spec": {"operation": "summarize_detail", "selected_columns": ["x"], "options": {"quantile_method": "invalid"}}}],
    [{**_explore(), "spec": {"operation": "derive_boolean", "selected_columns": ["x"],
      "options": {"source_column": "x", "comparison": "lte", "percentile": 50, "output_name": "flag"}}}],
    [{**_explore(), "spec": {"operation": "scatter", "selected_columns": ["x"],
      "options": {"x_column": "x", "y_column": "g"}}}],
    [{**_explore(), "spec": {"operation": "summarize", "selected_columns": ["absent"]}}],
    [{"step_id": "a", "operation_id": "statistical.explore", "spec": {"operation": "summarize"}, "depends_on": ["a"]}],
])
def test_invalid_plan_is_rejected_before_business_records(client, source, steps):
    root, target = source
    response = _post(client, root, {"mode": "execute", "request_id": "invalid", "target": target, "steps": steps})
    assert_status(response, 422)
    assert not (root / "workbench" / "proposals").exists()


@pytest.mark.parametrize("steps, expected", [
    ([("fit", "logit", "y")], "Logit: requires a binary 0/1 outcome before execution"),
    ([("first", "ols", "y"), ("second", "poisson", "neg")],
     "Step 2 · Poisson: requires a non-negative integer count outcome before execution"),
    ([("fit", "ols", "absent")], "Estimate models: references missing column(s): absent. Columns it can read: neg, x, y."),
])
def test_refused_preview_names_the_step_as_the_form_does(client, tmp_path, steps, expected):
    root, run_id, artifact_id = _source_project(tmp_path, pd.DataFrame({
        "x": [1.0, 2.0, 4.0, 3.0, 6.0, 5.0], "y": [1.5, 2.5, 3.0, 4.5, 5.0, 6.5], "neg": [-1, 2, 3, 4, 5, 6]}))
    target = {"kind": "dataset_node", "run_id": run_id, "node_id": "stage:source", "artifact_id": artifact_id}
    body = {"mode": "preview", "request_id": "refused", "target": target, "steps": [
        workflow_step(step, "model.genesis", {"model_family": family, "branches": [
            {"branch_id": "fit", "outcome": outcome, "predictors": ["x"]}]}) for step, family, outcome in steps]}
    response = _post(client, root, body)
    assert_status(response, 422)
    error = response.json()["error"]
    assert error["details"]["reader_message"] == expected
    assert f"workflow step {steps[-1][0]} " in error["message"], "Callers still get the step they sent"
    assert not (root / "workbench" / "proposals").exists()


def test_partial_failure_reports_completed_artifacts_and_blocked_dependencies(client, source):
    root, target = source
    steps = [_explore(), workflow_step("bad", "statistical.explore", {
        "operation": "tabulate", "selected_columns": ["x"], "options": {"frequency_weight": "x"},
        "filters": [{"column": "x", "operator": "gt", "value": 100}]}),
        {**_explore(), "step_id": "blocked", "depends_on": ["bad"]}]
    result = _post(client, root, {"mode": "execute", "request_id": "partial", "target": target, "steps": steps})
    assert_status(result, 200)
    payload = result.json()
    assert payload["steps"][0]["status"] == "completed"
    assert payload["steps"][0]["artifact_refs"]
    assert payload["status"] == "failed"
    assert [step["status"] for step in payload["steps"]] == ["completed", "failed", "blocked"]
    assert "frequency" in payload["steps"][1]["error"]


def test_concurrent_same_request_has_one_effect_and_ledger_entry(client, source, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from workbench.services import manual_operations

    contenders = Barrier(2, timeout=10)
    acquire = manual_operations._request_lock

    def enter(root, token):
        contenders.wait()
        return acquire(root, token)

    monkeypatch.setattr(manual_operations, "_request_lock", enter)

    root, target = source
    body = {"mode": "execute", "request_id": "concurrent", "target": target, "steps": [_explore()]}
    with client, ThreadPoolExecutor(max_workers=2) as pool:
        first, second = list(pool.map(lambda _: _post(client, root, body), range(2)))
    assert first.status_code == second.status_code == 200, (first.text, second.text)
    assert first.json() == second.json()
    assert first.json()["status"] == "completed"
    assert len((root / "workbench" / "analysis_ledger.jsonl").read_text().splitlines()) == 1


def test_an_approval_that_expires_before_the_run_says_so_and_runs_nothing(client, source, monkeypatch):
    from datetime import datetime, timedelta, timezone
    from workbench.operation_approvals import OperationApprovalStore

    root, target = source
    preview = _post(client, root, {"mode": "preview", "request_id": "slow", "target": target, "steps": [_explore()]})
    assert_status(preview, 200)
    before = sorted(path.name for path in (root / "runs").iterdir())
    create = OperationApprovalStore.__init__

    def later(self, path, *, clock=None):
        create(self, path, clock=lambda: datetime.now(timezone.utc) + timedelta(minutes=10))

    monkeypatch.setattr(OperationApprovalStore, "__init__", later)
    refused = _confirm(client, root, preview.json())
    assert refused.status_code == 403 and refused.json()["error"]["code"] == "OPERATION_DENIED"
    message = refused.json()["error"]["message"]
    assert "expired" in message and "Preview the analysis again" in message, "Name the cause and the way forward"
    assert "permission" not in message.lower()
    assert sorted(path.name for path in (root / "runs").iterdir()) == before
    assert not (root / "workbench" / "analysis_ledger.jsonl").exists()


@pytest.mark.parametrize("revoked", [False, True])
def test_upload_is_verified_then_materialized_only_after_confirmation(client, tmp_path, monkeypatch, revoked):
    from workbench.projects import create_project
    from workbench.lineage.upload_store import store_upload_bytes

    root = create_project(tmp_path, "upload").root
    sha = store_upload_bytes(root, b"x,g\n1,0\n2,1\n3,1\n", filename="data.csv")
    body = {"mode": "preview", "request_id": "upload", "target": {
        "kind": "upload", "upload_sha256": sha, "filename": "data.csv"}, "steps": [_explore()]}
    response = _post(client, root, body)
    assert_status(response, 200)
    assert not list((root / "runs").iterdir())
    if revoked:
        from workbench.operation_approvals import OperationApprovalStore
        from workbench.services.operation_service import OperationService
        confirm = OperationService.confirm_proposal

        def revoke(self, *args, **kwargs):
            record = confirm(self, *args, **kwargs)
            OperationApprovalStore(self.repository.root).revoke(record.execution["approval_id"], actor_type="user")
            return record

        monkeypatch.setattr(OperationService, "confirm_proposal", revoke)
        denied = _confirm(client, root, response.json())
        assert not list((root / "runs").iterdir()), "Claim approval under the lease before publishing an upload"
        assert not list((root / "workbench" / "notebooks").glob("**/*.json*"))
        assert denied.status_code == 403 and "OPERATION_DENIED" in denied.text
        return
    response = _confirm(client, root, response.json())
    assert_status(response, 200)
    assert response.json()["status"] == "completed", response.json()
    assert response.json()["target"]["node_ref"] == "stage:raw"
    from workbench.lineage.project_forest import build_project_forest
    forest = build_project_forest(root / "runs")
    assert [head["run_id"] for head in forest["heads"]] == [response.json()["target"]["run_id"]]
    assert any(n["id"] == "stage:raw" and n["node_hash"] == sha for n in forest["nodes"].values())


def test_runtime_rechecks_the_registered_input_frozen_at_compilation(source):
    from workbench.agent.workflow import compile_workflow, execute_workflow, WorkflowExecutionError

    root, target = source
    draft = compile_workflow(workflow_id="owned-input",
        target={"run_id": target["run_id"], "node_ref": target["node_id"], "artifact_id": target["artifact_id"]},
        preconditions={"context_fingerprint": "review", "source_artifact_fingerprint": "sha256:" + "0" * 64},
        steps=[_explore()])
    with pytest.raises(WorkflowExecutionError, match="dataset changed"):
        execute_workflow(root, draft)
    assert not (root / "workbench" / "workflows" / "owned-input.jsonl").exists()


@pytest.mark.parametrize("state", ["present", "absent", "damaged", "completion", "mismatch", "covariance"])
def test_model_target_binds_a_declared_saved_consumer_without_overwriting_a_reference(client, tmp_path, state):
    from tests.test_agent_completion_iv import build_products

    root, contract, _ = build_products(tmp_path)
    target = {"kind": "model_node", "run_id": contract["source"]["run_id"], "node_id": "model:iv_2sls_1"}
    from workbench.contracts.model.inference_kernel import kernel_relative_path

    owner = root / "runs" / target["run_id"]
    kernel = owner / kernel_relative_path("iv_2sls_1")
    path = owner / "artifacts_index.json"
    if state == "absent":
        index = json.loads(path.read_bytes())
        index["artifacts"] = [r for r in index["artifacts"] if r["path"] != str(kernel.relative_to(owner))]
        path.write_text(json.dumps(index))
        kernel.rename(tmp_path / kernel.name)
    elif state == "damaged":
        kernel.write_bytes(kernel.read_bytes() + b" ")
    no_completion = state in ("completion", "mismatch", "covariance")
    if no_completion:
        import hashlib

        artifact = owner / "model_results/iv_2sls_1.completion.json"
        record = json.loads(artifact.read_bytes())
        if state == "covariance":
            record["diagnostics"]["iv"]["weak_instruments"]["covariance"] = "unsupported"
        else:
            record["model_payload_sha256"] = "0" * 64
        artifact.write_text(json.dumps(record))
        if state != "completion":
            index = json.loads(path.read_bytes())
            saved = next(r for r in index["artifacts"] if r["path"] == str(artifact.relative_to(owner)))
            saved["sha256"] = hashlib.sha256(artifact.read_bytes()).hexdigest()
            path.write_text(json.dumps(index))
    catalog = project_get(client, "/operations", root, target=json.dumps(target))
    available = {entry["id"]: entry["availability"]["status"] for entry in catalog.json()["operations"]}
    assert available["statistical.explore"] == "needs_parameters"
    blocked, ready = "unavailable", "needs_parameters"
    bad_kernel = state in ("absent", "damaged")
    assert available["iv.first_stage"] == (blocked if no_completion else ready)
    assert available["postestimation.wald"] == (blocked if bad_kernel else ready)
    assert available["iv.ar_confidence"] == (blocked if bad_kernel or no_completion else ready)
    step = workflow_step("stage", "iv.first_stage", {})
    body = {"mode": "preview", "request_id": "bound", "target": target, "steps": [step]}
    result = _post(client, root, body)
    if no_completion:
        assert result.status_code == 422, "Reject missing, rewritten or incompatible evidence before review"
        return
    assert_status(result, 200)
    binding = result.json()["steps"][0]["spec"]
    assert binding["model_ref"] == target["node_id"] and binding["model_run_id"] == target["run_id"]
    step["spec"]["model_ref"] = "model:missing"
    assert _post(client, root, {**body, "request_id": "explicit"}).status_code >= 400, "Preserve explicit ownership"
    receipt = _confirm(client, root, result.json())
    assert receipt.status_code == 200 and receipt.json()["status"] == "completed", receipt.text


@pytest.mark.parametrize("change", ["fit", "restricted", "retry"])
def test_manual_confirmation_pins_each_selected_model(client, tmp_path, change):
    from tests.test_postestimation_workflow_steps import DATA, JOINT, _run, replace_registered_kernel, run_workflow

    root, run_id = _run(tmp_path, "bound", model_type="logit", y="yb", x=["x1", "x2", "x3"])
    run = root / "runs" / run_id
    alternate = run_workflow(root, [DATA], mode="auto", model_type="logit", y="yb", x=["x1", "x2"])
    reference = {"kind": "model_node", "run_id": run_id, "node_id": "model:logit_1"}
    step = workflow_step("joint", "postestimation.wald", {"constraints": JOINT})
    changed = run
    if change == "restricted":
        reduced = run_workflow(root, [DATA], mode="auto", model_type="logit", y="yb", x=["x1"])
        changed = root / "runs" / reduced["run_id"]
        step = workflow_step("nested", "postestimation.lr",
            {"restricted_model_ref": "model:logit_1", "restricted_model_run_id": reduced["run_id"]})
    preview = _post(client, root, {"mode": "preview", "request_id": "owner", "target": reference, "steps": [step]})
    assert_status(preview, 200)
    if change == "retry":
        assert _confirm(client, root, preview.json()).json()["status"] == "completed"
    replace_registered_kernel(changed, root / "runs" / alternate["run_id"])
    index = run / "artifacts_index.json"
    before = index.read_bytes()
    stale = _confirm(client, root, preview.json())
    assert stale.status_code == 409, "Do not reuse approval after the saved model or its comparison is replaced"
    assert index.read_bytes() == before


def test_model_target_uses_the_completed_kernel_and_owned_dataset(client, tmp_path, monkeypatch):
    from tests.test_postestimation_workflow_steps import _run

    root, run_id = _run(tmp_path, "model", model_type="logit", y="yb", x=["x1", "x2", "x3"])
    target = {"kind": "model_node", "run_id": run_id, "node_id": "model:logit_1"}
    from workbench.data_operations import casts
    from workbench.services.manual_operations import _resolve_target

    reads = []
    original = casts.read_verified_table

    def read(path, *args, **kwargs):
        reads.append(path)
        return original(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(casts, "read_verified_table", read)
        resolved, frame, digest, _ = _resolve_target(root, target)
        assert resolved["run_id"] == run_id and len(frame) and len(digest) == 64
        assert len(reads) == 1, "Resolve the owned model input once without a CLI round trip"
        catalog = project_get(client, "/operations", root, target=json.dumps(target))
        assert len(reads) == 1, "Verify registered model data without decoding rows to display capabilities"
    assert_status(catalog, 200)
    assert catalog.json()["model_columns"] == list(frame.columns), "Name the columns of the table the model was estimated on"
    entries = {item["id"]: item for item in catalog.json()["operations"]}
    assert entries["postestimation.wald"]["availability"]["status"] == "needs_parameters"
    for operation in ("iv.ar_confidence", "iv.first_stage"):
        assert entries[operation]["availability"]["status"] == "unavailable", "Apply declared model families in the catalog"
    incompatible = _post(client, root, {"mode": "preview", "request_id": "incompatible", "target": target,
        "steps": [workflow_step("stage", "iv.first_stage", {})]})
    assert incompatible.status_code == 422 and "incompatible" in incompatible.text, incompatible.text
    invalid = project_get(client, "/operations", root, target=json.dumps({**target, "node_id": "model:logit_9"}))
    assert "model_columns" not in invalid.json()
    entries = {item["id"]: item for item in invalid.json()["operations"]}
    assert entries["postestimation.wald"]["availability"]["status"] == "unavailable"
    composed = _post(client, root, {"mode": "preview", "request_id": "model-target-composed", "target": target,
        "steps": [workflow_step("new", "model.genesis", {
            "model_family": "ols", "branches": [{"branch_id": "base", "outcome": "y", "predictors": ["x1"]}]}),
            workflow_step("test", "postestimation.lincom", {
                "model_ref": "step:new:base", "terms": {"x1": 1}})]})
    assert_status(composed, 200)
    assert "model_run_id" not in composed.json()["steps"][1]["spec"]

    from workbench.data_operations import source_cache

    import os
    from workbench.services.research_history import registered_model_source

    path = registered_model_source(root, run_id, target["node_id"]).path
    reads.clear()
    digests = []
    file_digest = source_cache.hashlib.file_digest

    def digest_file(stream, *args, **kwargs):
        if os.path.samestat(path.stat(), os.fstat(stream.fileno())):
            digests.append(stream.name)
        return file_digest(stream, *args, **kwargs)

    decode = casts._read_frame

    def observe(path, **kwargs):
        reads.append(path)
        return decode(path, **kwargs)

    monkeypatch.setattr(casts, "_read_frame", observe)
    monkeypatch.setattr(source_cache.hashlib, "file_digest", digest_file)
    response = _post(client, root, {"mode": "execute", "request_id": "wald", "target": {
        "kind": "model_node", "run_id": run_id, "node_id": "model:logit_1"}, "steps": [{
            "step_id": "wald", "operation_id": "postestimation.wald", "spec": {
                "constraints": [{"terms": {"x1": 1}, "value": 0}]}}]})
    assert_status(response, 200)
    assert response.json()["status"] == "completed", response.json()
    assert response.json()["steps"][0]["artifact_refs"]
    assert (len(reads), len(digests)) == (0, 1), "Verify the owned file once without decoding rows for a kernel test"
    with path.open("ab") as stream:
        end = stream.tell()
        stream.write(b"changed")
        stream.flush()
        invalid = project_get(client, "/operations", root, target=json.dumps(target))
        stream.truncate(end)
    state = next(item["availability"] for item in invalid.json()["operations"] if item["id"] == "postestimation.wald")
    assert state["status"] == "unavailable" and "fingerprint" in state["message"], state
    index = root / "runs" / run_id / "artifacts_index.json"
    saved = json.loads(index.read_bytes())
    for key in ("inference_kernel_logit_1", resolved["artifact_id"]):
        original_record = next(row for row in saved["artifacts"] if row["artifact_id"] == key)
        duplicate = {**original_record, "path": "other.json"}
        index.write_text(json.dumps({**saved, "artifacts": [*saved["artifacts"], duplicate]}))
        response = project_get(client, "/operations", root, target=json.dumps(target))
        assert response.status_code == 200
        wald = next(item for item in response.json()["operations"] if item["id"] == "postestimation.wald")
        assert wald["availability"]["status"] == "unavailable", "Require unique model and input registrations"


def _model_request(root):
    from workbench.lineage.upload_store import store_upload_bytes

    frame = pd.DataFrame({"x": list(range(40)), "y": [2 * i + i % 3 for i in range(40)]})
    sha = store_upload_bytes(root, frame.to_csv(index=False).encode(), filename="models.csv")
    return {"mode": "execute", "request_id": "genesis", "target": {
        "kind": "upload", "upload_sha256": sha, "filename": "models.csv"},
        "steps": [workflow_step("fit", "model.genesis", {
            "model_family": "ols", "branches": [{"branch_id": "base", "outcome": "y", "predictors": ["x"]}]})]}


def test_declared_genesis_authorization_uses_real_confirmation_and_model_runtime(client, tmp_path):
    from workbench.projects import create_project
    from workbench.agent.workflow_contracts import WORKFLOW_STEP_SPEC_CONTRACTS

    root = create_project(tmp_path, "project").root
    contract = WORKFLOW_STEP_SPEC_CONTRACTS["model.genesis"]
    assert contract.risk_level == "high"
    assert contract.confirmation_policy == "proposal_authorization"
    response = _post(client, root, _model_request(root))
    assert_status(response, 200)
    assert response.json()["status"] == "awaiting_confirmation"
    result = _confirm(client, root, response.json())
    assert_status(result, 200)
    assert result.json()["status"] == "completed", result.json()
    assert result.json()["steps"][0]["artifact_refs"]


def test_generated_dispatcher_obeys_declared_high_risk_confirmation_without_id_allowlist(client, tmp_path, monkeypatch):
    from dataclasses import replace
    from workbench.agent.workflow_contracts import WORKFLOW_STEP_SPEC_CONTRACTS

    # The current generated selector is low risk. Raising its declared risk
    # verifies extension behavior without inventing a shipped high-risk recipe.
    declaration = WORKFLOW_STEP_SPEC_CONTRACTS["model.auto"]
    monkeypatch.setitem(WORKFLOW_STEP_SPEC_CONTRACTS, "model.auto", replace(
        declaration, risk_level="high", confirmation_policy="proposal_authorization"))
    root, run_id, artifact_id = _source_project(tmp_path, pd.DataFrame({
        "x": list(range(40)), "y": [2 * i + (i % 3) * 0.125 + 0.17 for i in range(40)]}))
    target = {"kind": "dataset_node", "run_id": run_id, "node_id": "stage:source", "artifact_id": artifact_id}
    response = _post(client, root, {"mode": "execute", "request_id": "selector", "target": target, "steps": [{
        "step_id": "select", "operation_id": "model.auto", "spec": {
            "input_mode": "frame", "column_bindings": {"outcome": "y", "features": ["x"]}, "options": {}}}]})
    assert_status(response, 200)
    assert response.json()["status"] == "awaiting_confirmation"
    result = _confirm(client, root, response.json())
    assert_status(result, 200)
    assert result.json()["status"] == "completed", result.json()


def test_custom_dispatcher_still_requires_server_bound_gateway(client, source):
    root, target = source
    response = _post(client, root, {"mode": "preview", "request_id": "custom", "target": target, "steps": [{
        "step_id": "custom", "operation_id": "model.custom", "spec": {
            "capability_ref": "client-claim", "binding_ref": "client-claim", "operation": "fit"}}]})
    assert_status(response, 422)
    assert response.json()["error"]["code"] == "AUTHORIZED_GATEWAY_REQUIRED"
    assert not (root / "workbench" / "operation-records").exists()


def test_manual_binding_uses_the_registered_panel_before_review_without_a_model(tmp_path, client, monkeypatch):
    from tests.test_research_synthetic_assignment import panel, _role_step

    def no_model(*args, **kwargs):
        raise AssertionError("Manual binding must not need provider credentials")

    monkeypatch.setattr("workbench.llm.config.load_llm_config", no_model)
    root, run_id, artifact_id = _source_project(tmp_path, panel())
    target = {"kind": "dataset_node", "run_id": run_id, "node_id": "stage:source", "artifact_id": artifact_id}
    request = {"mode": "preview", "request_id": "panel-review", "target": target, "steps": [_role_step()]}
    response = _post(client, root, request)
    assert_status(response, 200)
    preview = response.json()
    assert "21" in response.text and "pre_periods" in response.text
    assert preview["confirmation_required"] and preview["status"] == "awaiting_confirmation"
    execution = _confirm(client, root, preview)
    assert_status(execution, 200)
    assert execution.json()["status"] == "completed"


def test_native_model_choices_survive_preview_draft_confirmation_and_replay(client, tmp_path):
    from workbench.projects import create_project
    from workbench.services.results_service import read_model_results

    root = create_project(tmp_path, "native").root
    body = _model_request(root)
    body["steps"][0]["spec"].update(covariance="robust", estimation_engine="v2")
    preview = _post(client, root, body).json()
    assert preview["status"] == "awaiting_confirmation" and not list((root / "runs").iterdir())
    result = _confirm(client, root, preview).json()
    assert result["status"] == "completed", result.get("error")
    assert _confirm(client, root, preview).json() == result
    ref, = [node for node in result["steps"][0]["node_refs"] if node.get("model")]
    model, = read_model_results(root / "runs" / ref["run_id"])
    assert (model["numerical_engine_version"], model["covariance_estimator"]) == ("v2", "HC1")

"""The public Auto plan and a later export card have separate authority."""
import asyncio

import pytest
from fastapi.testclient import TestClient

from tests.operation_request_fixtures import assert_status
from tests.test_agent_plan_preflight import PLAN, SESSION, _arguments, _exploration_step, fixture
from tests.test_agent_routes import _config
from tests.test_script_export_lineage_builder import data_path, model_path, wald_path
from workbench.agent.model import ModelStreamEvent
from workbench.agent.runtime_adapter import headless_runtime_scope
from workbench.cli_agent import run_headless, continue_headless
from workbench.app import app


def _runtime(calls):
    calls = iter(calls)
    class Adapter:
        async def stream(self, request):
            call = next(calls, None)
            if call is None:
                yield ModelStreamEvent.text_delta(request.request_id, "Finished.")
                yield ModelStreamEvent.done(request.request_id)
                return
            tool, args = call
            yield ModelStreamEvent.tool_call_delta(request.request_id, {
                "tool_call_id": tool, "tool_id": tool, "arguments": args})
            yield ModelStreamEvent.done(request.request_id, "tool_calls")

    return headless_runtime_scope(adapter_factory=lambda config: Adapter(), config=_config())


@pytest.mark.parametrize("disabled", ["export.dataset", "export.analysis_script"])
def test_disabled_export_stays_out_of_tool_publication(fixture, disabled):
    from dataclasses import replace

    from workbench.agent.export_operations import EXPORT_TOOLS

    orch = fixture.orchestrator
    registry = orch.operation_registry
    definition = registry.require(disabled)
    registry._definitions[disabled, definition.operation_version] = replace(definition, natural_language_enabled=False)
    tools = orch.context_provider.tool_definitions(
        chain_id=fixture.repository.get_metadata(SESSION)["chain_id"], session_id=SESSION, operation_registry=registry,
    )
    visible = {tool.tool_id for tool in tools}
    assert visible.intersection(EXPORT_TOOLS) == {name for name, op in EXPORT_TOOLS.items() if op != disabled}
    contract = next(tool for tool in tools if tool.tool_id == "inspect_operation_contract")
    assert disabled not in str(contract.input_schema)


def test_export_tool_waits_for_exact_confirmation(fixture):
    orchestrator = fixture.orchestrator
    params = {"project_root": str(fixture.project_root)}
    run = fixture.run_id
    (fixture.project_root / "runs" / run / "run_inputs.json").write_text('{"form": {}}')
    export_dir = fixture.project_root / "runs" / run / "exports" / "data"
    export = {"run_id": run, "node_id": "stage:source", "format": "csv", "columns": ["wage"]}
    steps = [{"step_id": "summary", "title": "Summarize wages", "operation_ids": ["statistical.explore"]},
             {"step_id": "export", "title": "Export wages", "operation_ids": ["export.dataset"], "depends_on": ["summary"]}]
    calls = iter([("update_plan", {"question": "Summarize wages and export them.",
                  "criteria": ["Describe wages."], "steps": steps}),
                  ("run_operation", _arguments(fixture, [_exploration_step("summary")])),
                  ("export_dataset", export)])

    opts = {"mode": "auto", "execution_policy": "auto_read_only", "on_event": lambda _: None}
    root = fixture.project_root
    with _runtime(calls), TestClient(app) as client:
        turn = asyncio.run(run_headless(root, "Summarize wages and export them.", session_id=SESSION, **opts))
        plan = turn["plan"]
        response = client.post(PLAN + "/approve", params=params, json={"version": plan["version"]})
        assert_status(response, 200)
        turn = asyncio.run(continue_headless(root, SESSION, **opts))
        assert any(r.operation_id == "statistical.explore" and r.status == "completed"
                   for r in orchestrator.operation_store.list_records())
        assert not export_dir.exists()
        [proposal] = turn["pending_proposals"]
        path = f"/agent/sessions/{SESSION}/proposals/{proposal['proposal_id']}/confirm"
        body = {"revision": proposal["revision"], "fingerprint": proposal["fingerprint"], "active_head_run_id": run}
        assert client.post(path, params=params, json={**body, "fingerprint": "0" * 64}).status_code == 409
        assert client.post(path, params=params, json={**body, "grant_session": True}).status_code == 409
        assert not export_dir.exists()
        response = client.post(path, params=params, json=body)
        assert_status(response, 200)
        operation = response.json()["operation"]
        assert operation["status"] == "completed", operation
        [csv] = export_dir.rglob("*.csv")
        assert csv.read_text().splitlines()[0].lstrip("\ufeff") == "wage"
        replay = client.post(path, params=params, json=body)
        assert_status(replay, 200)
        assert replay.json()["operation"]["record_id"] == operation["record_id"]
        assert [r.record_id for r in orchestrator.operation_store.list_records()
                if r.operation_id == "export.dataset"] == [operation["record_id"]]


@pytest.mark.parametrize("kind", ["model", "artifact"])
def test_script_download_requires_separate_approval_for_each_language(wald_path, kind):
    from workbench.agent.chains import ChainStore
    from workbench.agent.session import JsonlSessionRepository

    (root, run, _), wald = wald_path
    target = "model:ols_1" if kind == "model" else f"artifact:{wald}"
    session, chain = f"export-{kind}", f"chain-{kind}"
    repo = JsonlSessionRepository(root / "workbench")
    repo.create_session(session, role="chain", chain_id=chain)
    ChainStore(repo.root).create_root(chain_id=chain, run_family_id="family", active_head_run_id=run,
                                      agent_session_id=session)
    params = {"project_root": str(root)}
    export_dir = root / "runs" / run / "exports" / "scripts"
    before = set(export_dir.rglob("*.zip"))
    args = {"run_id": run, "target": target, "language": "python"}
    with _runtime([("export_analysis_script", args), ("export_analysis_script", {**args, "language": "r"})]), TestClient(app) as client:
        opts = {"mode": "ask", "execution_policy": "auto_read_only", "on_event": lambda _: None}
        first = asyncio.run(run_headless(root, "Export this script.", session_id=session, **opts))
        [one] = first["pending_proposals"]
        assert set(export_dir.rglob("*.zip")) == before
        path = f"/agent/sessions/{session}/proposals/"
        body = {"revision": one["revision"], "fingerprint": one["fingerprint"], "active_head_run_id": run}
        result = client.post(path + one["proposal_id"] + "/confirm", params=params, json=body)
        assert_status(result, 200)
        record = result.json()["operation"]
        assert record["status"] == "completed", record
        assert record["outputs"]["language"] == "python"
        assert len(set(export_dir.rglob("*.zip")) - before) == 1
        after = set(export_dir.rglob("*.zip"))
        second = asyncio.run(continue_headless(root, session, **opts))
        [two] = second["pending_proposals"]
        assert two["changes"]["language"] == "r"
        assert two["fingerprint"] != one["fingerprint"]
        result = client.post(path + two["proposal_id"] + "/confirm", params=params, json=body)
        assert result.status_code == 409
        assert set(export_dir.rglob("*.zip")) == after


@pytest.mark.parametrize("with_receipt", [False, True])
def test_interrupted_dataset_export_never_writes_twice(fixture, monkeypatch, with_receipt):
    from tests.test_agent_plan_preflight import _execute_tool
    from workbench.agent import orchestration_operation_handler as owner
    from workbench.agent.execution import InjectedOperationCrash, NoopFailpoint

    root, run = fixture.project_root, fixture.run_id
    (root / "runs" / run / "run_inputs.json").write_text('{"form": {}}')
    written = []
    export = owner.execute_export

    def interrupted_export(project, record):
        result = export(project, record)
        written.append(result.outputs["artifact_id"])
        if not with_receipt:
            raise InjectedOperationCrash("after export, before recording its receipt")
        return result

    crashes = []

    def interrupt_after_receipt(self, point, record):
        if with_receipt and not crashes and point == "after_child_effect":
            crashes.append(point)
            raise InjectedOperationCrash(point)

    monkeypatch.setattr(owner, "execute_export", interrupted_export)
    monkeypatch.setattr(NoopFailpoint, "hit", interrupt_after_receipt)
    output = _execute_tool(fixture, "export_dataset", {"run_id": run, "node_id": "stage:source", "format": "csv"})
    assert output.ok and output.output["requires_confirmation"]
    proposal = output.output["proposal"]
    params = {"project_root": str(root)}
    api = f"/agent/sessions/{SESSION}"
    with TestClient(app, raise_server_exceptions=False) as client:
        response = client.post(f"{api}/proposals/{proposal['proposal_id']}/confirm", params=params, json={
            "revision": proposal["revision"], "fingerprint": proposal["fingerprint"], "active_head_run_id": run})
        assert response.status_code == 500 and len(written) == 1
        [record] = fixture.orchestrator.operation_store.list_records()
        response = client.post(f"{api}/operations/{record.record_id}/reconcile", params=params)
        assert_status(response, 200)
        recovered = response.json()["operation"]
        if with_receipt:
            assert recovered["status"] == "completed" and recovered["outputs"]["artifact_id"] == written[0]
        else:
            assert recovered["status"] == "failed" and "outcome unknown" in recovered["error"]["message"]
        assert len(written) == 1


def test_pending_export_cannot_follow_changed_variable_labels(fixture):
    from tests.test_agent_plan_preflight import _execute_tool

    root, run = fixture.project_root, fixture.run_id
    inputs = root / "runs" / run / "run_inputs.json"
    inputs.write_text('{"form": {}}')
    result = _execute_tool(fixture, "export_dataset", {"run_id": run, "node_id": "stage:source", "format": "csv"})
    assert result.ok and result.output["requires_confirmation"]
    proposal = result.output["proposal"]
    inputs.write_text('{"form": {"labels": {"variable_labels": {"wage": "revised"}}}}')
    with TestClient(app) as client:
        response = client.post(f"/agent/sessions/{SESSION}/proposals/{proposal['proposal_id']}/confirm",
            params={"project_root": str(root)}, json={"revision": proposal["revision"],
            "fingerprint": proposal["fingerprint"], "active_head_run_id": run})
        assert_status(response, 409)
        assert not (root / "runs" / run / "exports" / "data").exists()


@pytest.mark.parametrize("when", ["approved", "prepared", "staged", "rebound"])
def test_dataset_export_rechecks_the_review_at_the_writer(fixture, monkeypatch, when):
    from workbench.agent.export_operations import write_export
    from workbench.services.operation_requests import export_source
    from workbench.services import data_export

    root, run = fixture.project_root, fixture.run_id
    inputs = root / "runs" / run / "run_inputs.json"
    inputs.write_text('{"form": {}}')
    owner = root, "export.dataset", run, "stage:source"
    _, fingerprint = export_source(*owner)
    boundary = "write_prepared" if when in {"staged", "rebound"} else "_prepare"
    prepare = getattr(data_export, boundary)

    def change():
        if when == "rebound":
            import json

            path = inputs.with_name("artifacts_index.json")
            index = json.loads(path.read_bytes())
            entry = next(row for row in index["artifacts"] if row["artifact_id"] == fixture.artifact_id)
            entry["sha256"] = "a" * 64
            path.write_text(json.dumps(index))
            return
        inputs.write_text('{"form":{"labels":{"variable_labels":{"wage":"changed"}}}}')

    def after(*args, **kwargs):
        result = prepare(*args, **kwargs)
        change()
        return result

    if when == "approved":
        change()
    else:
        monkeypatch.setattr(data_export, boundary, after)
    with pytest.raises(ValueError, match="export source changed"):
        write_export(*owner, {"format":"csv"}, approved_source_fingerprint=fingerprint)
    assert not [path for path in (inputs.parent / "exports").rglob("*") if path.is_file()]
    if when in {"approved", "prepared"}:
        assert not (inputs.parent / "exports").exists()


def test_script_review_uses_the_same_graph_for_target_and_fingerprint(model_path, monkeypatch):
    from pathlib import Path
    from workbench.services.operation_requests import export_source

    root, run, _ = model_path
    graph = root / "runs" / run / "graph.json"
    reads = []
    original = Path.open

    def opened(path, *args, **kwargs):
        if path == graph:
            reads.append(path)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", opened)
    artifact, token = export_source(root, "export.analysis_script", run, "model:ols_1")
    assert artifact and token.startswith("script-export-v2:")
    assert reads == [graph], "Bind the target and approval to the same retained graph bytes"

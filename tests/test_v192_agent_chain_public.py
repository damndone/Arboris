"""Public chain behavior, ownership of effects and approved refit contrasts."""

from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
import asyncio
import hashlib
import json
import zipfile

from fastapi.testclient import TestClient
import pytest

from tests.test_agent_owned_operation_completion import _wait_idle
from tests.test_agent_plan_preflight import SESSION, _arguments, _execute_tool, fixture
from tests.test_agent_routes import _config
from tests.test_agent_workflow_integration import IdleAdapter
from tests.test_script_export_lineage_builder import data_path, model_path, wald_path
from tests.test_v192_agent_chain_exports import _runtime
from workbench import analysis_ledger, config, jsonl_store
from workbench.agent.chains import ChainStore
from workbench.agent.completion import _Products
from workbench.agent.completion_early_dictionary import first_contrast
from workbench.agent.context_tools import InspectNodeContextRequest
from workbench.agent.core import AgentCore
from workbench.agent.model import ModelStreamEvent
from workbench.agent.operation_outcome import produced_run
from workbench.agent.proposal_text import proposal_lines
from workbench.agent.runtime_adapter import headless_runtime_scope
from workbench.agent.session import EntryRef, JsonlSessionRepository
from workbench.agent.turn_messages import proposal_summary
from workbench.agent.workflow_contracts import validate_workflow_steps
from workbench.app import app
from workbench.cli_agent import continue_headless, run_headless
from workbench.events import get_event_manager
from workbench.graph_model import Node, NodeKind
from workbench.graph_store import GraphStore
from workbench.http.agent_operation_routes import _run_read_only_proposal
from workbench.lineage.run_inputs import write_run_inputs
from workbench.lineage.upload_store import store_upload_bytes
from workbench.services import run_service


@pytest.mark.parametrize("mode", ["ask", "auto"])
@pytest.mark.parametrize("question", ["Fit a binary response model and report the marginal effects.",
                                      "请估计二元响应模型并报告边际效应。"])
def test_one_selected_playbook_executes_through_public_confirmation(fixture, mode, question):
    root = fixture.project_root
    run = root / "runs" / fixture.run_id
    sha = store_upload_bytes(root, (run / "data.csv").read_bytes(), filename="survey.csv")
    write_run_inputs(run, form={"model_type": "auto", "y": "", "x": ""},
                     upload={"sha256": sha, "filename": "survey.csv"}, rerun_of=None,
                     from_node=None, rerun_reason="initial", override_hash=None, dag_hash="survey")
    operation = _arguments(fixture, [])
    operation["changes"] = {"playbook": {"id": "binary_response", "outcome": "event", "predictors": ["wage"]}}
    requests = []

    class SelectPlaybook:
        async def stream(self, request):
            requests.append(request)
            if mode == "auto" and len(requests) == 1:
                yield ModelStreamEvent.tool_call_delta(request.request_id, {
                    "tool_call_id": "draft", "tool_id": "update_plan", "arguments": {
                        "question": question, "criteria": ["Estimate both links, marginal effects and a report."],
                        "steps": [{"step_id": "binary", "title": question, "operation_ids": [
                            "model.genesis", "model.genesis", "postestimation.margins", "report.compose"]}]}})
                yield ModelStreamEvent.done(request.request_id, "tool_calls")
            elif len(requests) == 1 or (mode == "auto" and len(requests) == 2):
                yield ModelStreamEvent.tool_call_delta(request.request_id, {
                    "tool_call_id": f"selection-{len(requests)}", "tool_id": "run_operation",
                    "arguments": operation})
                yield ModelStreamEvent.done(request.request_id, "tool_calls")
            else:
                yield ModelStreamEvent.text_delta(request.request_id, "OK")
                yield ModelStreamEvent.done(request.request_id)

    path = "/agent/sessions/chain-session"
    params = {"project_root": str(root)}
    opts = {"mode": mode, "execution_policy": "auto_read_only" if mode == "auto" else "proposal_only"}
    with headless_runtime_scope(adapter_factory=lambda config: SelectPlaybook(), config=_config()), TestClient(app) as client:
        turn = asyncio.run(run_headless(root, question, session_id="chain-session", on_event=lambda _: None, **opts))
        assert fixture.orchestrator.operation_store.list_records() == []
        if mode == "auto":
            plan = turn["plan"]
            assert plan and plan["status"] == "draft"
            approved = client.post(path + "/plan/approve", params=params, json={"version": plan["version"]})
            assert approved.status_code == 200, approved.text
            turn = asyncio.run(continue_headless(root, "chain-session", on_event=lambda _: None, **opts))
            assert fixture.orchestrator.operation_store.list_records() == []
            receipt = next(json.loads(e.payload["content"])["output"]
                           for e in reversed(fixture.repository.get_branch("chain-session"))
                           if e.payload.get("role") == "tool" and e.payload.get("name") == "run_operation")
            assert "high risk" in receipt["confirmation_reason"]
        [proposal] = turn["pending_proposals"]
        assert len(proposal["changes"]["steps"]) == 4
        response = client.post(path + "/proposals/" + proposal["proposal_id"] + "/confirm", params=params, json={
            "revision": proposal["revision"], "fingerprint": proposal["fingerprint"],
            "active_head_run_id": fixture.run_id})
        assert response.status_code == 200, response.text
        records = fixture.orchestrator.operation_store.list_records()
        assert sorted(r.workflow_step_id or "parent" for r in records) == ["margins", "parent", "primary", "report", "sensitivity"]
        assert all(r.status == "completed" for r in records), [(r.operation_id, r.status, r.error) for r in records]
        parent = next(r for r in records if r.workflow_step_id is None)
        children = [r for r in records if r.workflow_step_id is not None]
        assert parent.proposal_id == proposal["proposal_id"] and parent.actor_type == "user"
        assert all(r.outputs["artifact_ids"] for r in children)
        assert len({r.verification["workflow_confirmation"] for r in children}) == 1
        assert len(requests) == (2 if mode == "auto" else 1)


def test_script_proposal_uses_registered_mixed_model_packet(fixture):
    run_id = fixture.run_id
    run = fixture.project_root / "runs" / run_id
    target = "model:linear_mixed_effects_1"
    packet_id = "linear_mixed_effects_1.result"
    packet_path = "model_results/lmm.json"
    packet = run / packet_path
    packet.parent.mkdir(exist_ok=True)
    packet.write_bytes(b"{}")
    graph_store = GraphStore(run.parent)
    graph = graph_store.read(run_id)
    graph.nodes[target] = Node(
        id=target, kind=NodeKind.MODEL, display_label="Mixed model", created_at="2026-11-27T00:00:00Z",
        parent_stage_id=None, branch_id="main", payload_ref=packet_path,
    )
    graph_store.write(graph)
    index_path = run / "artifacts_index.json"
    index = json.loads(index_path.read_text())
    index["artifacts"].append({"artifact_id": packet_id, "artifact_type": "model_result_packet",
                               "path": packet_path, "sha256": hashlib.sha256(packet.read_bytes()).hexdigest()})
    index_path.write_text(json.dumps(index))

    result = _execute_tool(fixture, "export_analysis_script", {"run_id": run_id, "target": target, "language": "r"})
    assert result.ok, result
    assert result.output["requires_confirmation"]
    proposal = result.output["proposal"]
    assert proposal["target"]["artifact_id"] == packet_id
    assert proposal["target"]["node_ref"] == target
    assert not (run / "exports").exists()


def test_script_proposal_refuses_dataset_as_postestimation(fixture):
    result = _execute_tool(fixture, "export_analysis_script", {
        "run_id": fixture.run_id, "target": f"artifact:{fixture.artifact_id}", "language": "r",
    })
    assert not result.ok
    assert "EXPORT_SOURCE_UNAVAILABLE" in str(result.error_details)


def test_selected_chart_changes_only_appearance_and_rejects_reanalysis(tmp_path):
    repo = JsonlSessionRepository(tmp_path / "workbench")
    charts = []
    for session in ("first", "second"):
        repo.create_session(session, role="chain", chain_id=session)
        for title, variable, value in (("Wages", "USD/hour", 32.75), ("Unemployment", "percent", 3.1)):
            chart = {"title": title, "kind": "line", "x_label": "Year", "y_label": variable,
                     "reference": 0, "points": [{"series": "Survey", "x": 2024, "y": value}]}
            entry = repo.append(session, "message", {"role": "tool", "name": "show_chart",
                "tool_call_id": title, "content": json.dumps({"ok": True, "output": {"chart": chart, "shown": True}})})
            charts.append((entry, chart))

    (entry, original), (other, untouched) = charts[:2]
    path = f"/agent/sessions/first/charts/{entry.entry_id}/appearance"
    params = {"project_root": str(tmp_path)}
    client = TestClient(app, base_url="http://127.0.0.1")
    def edit(body, url=path):
        return client.patch(url, params=params, json={"expected_revision": entry.entry_id, **body})

    payload = {"instruction": "使用色盲友好配色"}
    changed = edit(payload)
    assert changed.status_code == 200, changed.text
    revision = changed.json()["chart_revision"]
    assert revision != entry.entry_id and edit(payload).json() == changed.json()
    assert edit({"appearance": {"size": "large"}}).status_code == 409
    assert edit({"appearance": {"points": [], "y_label": "percent"}}).status_code == 422
    assert edit({"instruction": "使用色盲友好配色，并排除低收入样本"}).status_code == 422
    assert edit({"instruction": "调整一下"}).status_code == 422
    assert edit(payload, path.replace("/first/", "/second/")).status_code == 404
    assert edit({"expected_revision": revision, "appearance": {"size": "large"}}).status_code == 200
    messages = client.get("/agent/sessions/first", params=params).json()["messages"]
    shown = {m["entry_id"]: json.loads(m["content"])["output"] for m in messages}
    assert shown[entry.entry_id]["chart"] == {**original, "appearance": {"palette": "colorblind", "size": "large"}}
    assert shown[other.entry_id]["chart"] == untouched
    assert json.loads(repo.get_entry(EntryRef("first", entry.entry_id)).payload["content"])["output"]["chart"] == original
    assert [e.entry_type for e in repo.get_branch("first")] == ["message", "message", "chart_appearance", "chart_appearance"]


@pytest.mark.parametrize(("family", "fields", "predictors", "expected"), [
    ("sa_did", {"entity_col": "state", "time_col": "year", "cohort_col": "first_treated_year"}, [],
     "Estimate sa_did: outcome (entity: state, time: year, cohort: first_treated_year)"),
    ("iv_2sls", {"iv_endog": ["price"], "iv_instruments": ["distance", "tax"]}, ["age"],
     "Estimate iv_2sls: outcome on age (iv endog: price, iv instruments: distance, tax)"),
])
def test_proposal_card_and_reply_name_the_declared_design(family, fields, predictors, expected):
    steps = [{"step_id": "estimate", "operation_id": "model.genesis",
              "spec": {"model_family": family, **fields, "branches": [
                  {"branch_id": "fit", "outcome": "outcome", "predictors": predictors}]}}]
    validate_workflow_steps(steps)
    proposal = {"operation_id": "operation.multi_step", "changes": {"steps": steps}}
    assert proposal_lines(proposal)[0] == expected
    assert proposal_summary(proposal, "en").splitlines()[1] == "1. " + expected


@pytest.mark.parametrize("change", ["model_graph", "ancestor_manifest", "during_preparation", "unrelated_artifact", "unchanged"])
def test_confirmed_script_tracks_model_and_upstream_owner(model_path, change, monkeypatch):
    root, run, (_, upstream, _, _) = model_path
    chain = session = f"script-lineage-{change}"
    repo = JsonlSessionRepository(root / "workbench")
    repo.create_session(session, role="chain", chain_id=chain)
    ChainStore(repo.root).create_root(chain_id=chain, run_family_id="family", active_head_run_id=run,
                                      agent_session_id=session)
    args = {"run_id": run, "target": "model:ols_1", "language": "r"}
    with _runtime([("export_analysis_script", args)]), TestClient(app) as client:
        with monkeypatch.context() as proposal_reads:
            read_bytes = Path.read_bytes

            def metadata_bytes(path):
                assert path.suffix not in {".dta", ".csv", ".parquet"}, "Proposal read observations"
                return read_bytes(path)

            proposal_reads.setattr(Path, "read_bytes", metadata_bytes)
            result = asyncio.run(run_headless(root, "Export this script.", session_id=session, mode="ask",
                                 execution_policy="auto_read_only", on_event=lambda _: None))
        [proposal] = result["pending_proposals"]
        files = root / "runs" / run / "exports" / "scripts"
        before = set(files.glob("**/*.zip"))
        source = root / "runs" / (upstream if change == "ancestor_manifest" else run)
        document = source / ("run_manifest.json" if change == "ancestor_manifest" else "graph.json")
        original = document.read_bytes()
        if change == "unrelated_artifact":
            from workbench.artifacts import register_artifact
            unrelated = source / "unrelated-audit-note.txt"
            unrelated.write_text("Another operation completed")
            register_artifact(source, "unrelated_audit_note", unrelated, "report", "report.audit", inputs=[])

        try:
            if change == "during_preparation":
                from workbench.services import script_export

                prepare = script_export._prepare
                def prepare_then_change(*args, **kwargs):
                    result = prepare(*args, **kwargs)
                    document.write_bytes(original + b"\n")
                    return result
                monkeypatch.setattr(script_export, "_prepare", prepare_then_change)
            elif change not in {"unchanged", "unrelated_artifact"}:
                document.write_bytes(original + b"\n")
            response = client.post(f"/agent/sessions/{session}/proposals/{proposal['proposal_id']}/confirm",
                    params={"project_root": str(root)}, json={"revision": proposal["revision"],
                    "fingerprint": proposal["fingerprint"], "active_head_run_id": run})
            if change not in {"unchanged", "unrelated_artifact"}:
                if change == "during_preparation":
                    assert response.status_code == 200 and response.json()["operation"]["status"] == "failed", response.text
                    assert "approved script export source changed" in response.json()["operation"]["error"]["message"]
                else:
                    assert response.status_code == 409, response.text
                assert set(files.glob("**/*.zip")) == before
            else:
                assert response.status_code == 200 and response.json()["operation"]["status"] == "completed"
                outputs = response.json()["operation"]["outputs"]
                bundle = files / (outputs["artifact_id"] + ".zip")
                assert hashlib.sha256(bundle.read_bytes()).hexdigest() == outputs["sha256"]
                with zipfile.ZipFile(bundle) as archive:
                    manifest = json.loads(archive.read("manifest.json"))
                    plan = json.loads(archive.read("plan.json"))
                    assert manifest["lineage_hash"] == plan["lineage_hash"]
                    assert manifest["target"] == args["target"] and manifest["language"] == args["language"]
                    for name, digest in manifest["files"].items():
                        assert hashlib.sha256(archive.read(name)).hexdigest() == digest
                [entry] = [e for e in analysis_ledger.read(root) if e.get("session_id") == session]
                assert entry["summary"] == "Local r script export"
        finally:
            if change not in {"unchanged", "unrelated_artifact"}:
                document.write_bytes(original)


def test_confirmed_dataset_ledger_records_selected_options(fixture):
    root, run = fixture.project_root, fixture.run_id
    (root / "runs" / run / "run_inputs.json").write_text('{"form": {}}')
    options = {"format": "csv", "columns": ["wage"]}
    result = _execute_tool(fixture, "export_dataset", {"run_id": run, "node_id": "stage:source", **options})
    proposal = result.output["proposal"]
    with TestClient(app) as client:
        response = client.post(f"/agent/sessions/{SESSION}/proposals/{proposal['proposal_id']}/confirm",
                params={"project_root": str(root)}, json={"revision": proposal["revision"],
                "fingerprint": proposal["fingerprint"], "active_head_run_id": run})
    assert response.status_code == 200 and response.json()["operation"]["status"] == "completed"
    [entry] = analysis_ledger.read(root)
    assert json.loads(entry["summary"]) == options


@pytest.mark.parametrize("interrupted_append", [False, True])
def test_script_builder_parses_and_digests_the_same_workflow_and_config(wald_path, monkeypatch, interrupted_append):
    from workbench.script_export.builder import build_script_plan, script_approval_sources

    (root, run, _), wald = wald_path
    target = "artifact:" + wald
    config = root / "config.yml"
    if not config.exists():
        config.write_text("max_rows: 5000000\n")
    approved = script_approval_sources(root, run, target)
    [(key, workflow)] = [k for k in approved.digests if k[0] == "workflow"]
    state = root / "workbench" / "workflows" / (workflow + ".jsonl")
    original_state = state.read_bytes()
    if interrupted_append:
        state.write_bytes(original_state.replace(b"\n", b"\r\n") + b'{"record_type":')
        approved = script_approval_sources(root, run, target)
    calls = []
    original = Path.read_bytes
    def counted_bytes(path):
        if path in {config, state}:
            calls.append(path)
        return original(path)
    original_text = Path.read_text
    def other_text(path, *args, **kwargs):
        assert path not in {config, state}, "Approval requires parsing and hashing the same retained bytes"
        return original_text(path, *args, **kwargs)
    monkeypatch.setattr(Path, "read_bytes", counted_bytes)
    monkeypatch.setattr(Path, "read_text", other_text)
    try:
        built = build_script_plan(root, run, target, approved_sources=approved)
        assert built.plan.steps[-1].kind == "postestimation"
        assert calls.count(config) == calls.count(state) == 1
    finally:
        if interrupted_append:
            state.write_bytes(original_state)


@pytest.mark.parametrize("raw, expected_error", [
    (b'{"event":"ready"}\r\n{"event":', None),
    ('{"value":"A\u2028B"}\r{"event":"next"}\r'.encode(), None),
    (b'{"event":"ready"}\r\n?\r\n', "invalid JSONL record at line 2"),
    (b'{"event":"ready"}\r\n[]\r\n', "JSONL record at line 2 is not an object"),
])
def test_retained_workflow_bytes_preserve_path_reader_outcomes(tmp_path, raw, expected_error):
    path = tmp_path / "workflow.jsonl"
    path.write_bytes(raw)
    if expected_error:
        for read in (lambda: jsonl_store.read_jsonl(path), lambda: jsonl_store.parse_jsonl(raw)):
            with pytest.raises(ValueError, match=expected_error):
                read()
    else:
        assert jsonl_store.parse_jsonl(raw) == jsonl_store.read_jsonl(path)


@pytest.mark.parametrize("raw", [b"", b"max_rows: 23\r\nfuture_option: true\r\n", b"[]\n", b"\xff"])
def test_retained_config_bytes_preserve_path_loader_outcomes(tmp_path, raw):
    path = tmp_path / "config.yml"
    path.write_bytes(raw)
    try:
        expected = config.load_config(path)
    except ValueError as error:
        with pytest.raises(type(error)) as result:
            config.parse_config(raw, path=path)
        assert str(result.value) == str(error)
    else:
        assert config.parse_config(raw, path=path) == expected


@pytest.mark.parametrize("family,historical_owner", [
    ("logit", "20261120_155255_547207_fa70f802"),
    ("probit", "20261120_155512_614178_9939247a"),
])
def test_binary_logit_specific_r1_confirmed_rerun_then_confirmed_margins(fixture, family, historical_owner):
    root = fixture.project_root
    orchestrator = fixture.orchestrator
    assert get_event_manager().try_acquire_slot()
    parent = run_service._submit_run(root, form={"mode": "auto", "model_type": "ols", "y": "event", "x": "wage"},
        upload_bytes=(root / "runs" / fixture.run_id / "data.csv").read_bytes(), upload_filename="binary.csv",
        started_at=datetime.now(timezone.utc).isoformat())["run_id"]
    asyncio.run(_wait_idle(parent))
    assert json.loads((root / "runs" / parent / "run_manifest.json").read_text())["status"] == "completed"
    session, chain = "binary-ask", "binary-chain"
    fixture.repository.create_session(session, chain_id=chain, role="chain")
    orchestrator.register_chain(chain, session, AgentCore(fixture.repository, orchestrator.events,
                                                         IdleAdapter(), session_id=session))
    ChainStore(fixture.repository.root).create_root(chain_id=chain, run_family_id="binary-family",
        active_head_run_id=parent, agent_session_id=session)
    orchestrator.execution_mode = "ask"
    orchestrator.execution_policy = "proposal_only"

    def propose(operation_id, node, changes, call_id):
        snapshot = orchestrator.context_provider.inspect_node_context(InspectNodeContextRequest(
            request_id=call_id, owner_run_id=parent, op_node_id=node, active_head_run_id=parent))
        return asyncio.run(orchestrator.tool_registry(chain).execute({
            "tool_id": "run_operation", "tool_call_id": call_id, "arguments": {
                "operation_id": operation_id, "operation_version": "v1",
                "target": {"run_id": parent, "node_ref": node},
                "preconditions": {key: snapshot[key] for key in (
                    "active_head_run_id", "context_version", "context_fingerprint", "owner_resolution")}, "changes": changes,
                "evidence_refs": [node], "expected_effect": [], "risks": [],
            }}, session_id=session))

    def confirm(operation_id, node, changes, call_id):
        before = orchestrator.operation_store.list_records()
        result = propose(operation_id, node, changes, call_id)
        assert result.ok and result.output["requires_confirmation"], result
        assert orchestrator.operation_store.list_records() == before
        proposal = orchestrator.proposal_store.latest_revision(result.output["proposal"]["proposal_id"])
        receipt = asyncio.run(_run_read_only_proposal(root, orchestrator, proposal, "user"))
        assert receipt.actor_type == "user" and receipt.proposal_id == proposal.proposal_id
        return receipt

    fit = confirm("model.rerun", "model:ols_1", {"model_type": family}, "fit")
    assert fit.status == "completed", fit.error
    fresh = produced_run(fit.to_dict())
    assert fresh and (root / "runs" / fresh / "model_results" / f"{family}_1.json").is_file()

    def margins(owner):
        return "operation.multi_step", "stage:cleaned", {"steps": [{
            "step_id": "postestimation_margins", "operation_id": "postestimation.margins", "depends_on": [],
            "spec": {"model_ref": f"model:{family}_1", "model_run_id": owner, "variables": ["wage"]}}]}

    before = orchestrator.operation_store.list_records()
    refused = propose(*margins(historical_owner), "historical-owner")
    assert not refused.ok and refused.error == "OperationValidationError", refused
    assert f"run {historical_owner} does not exist in this project" in str(refused.error_details)
    assert orchestrator.operation_store.list_records() == before
    valid = confirm(*margins(fresh), "current-owner")
    assert valid.status == "completed", valid.error
    child, = [r for r in orchestrator.operation_store.list_records()
              if r.workflow_step_id and r.status == "completed"]
    assert child.operation_id == "postestimation.margins"
    artifact_id, = child.outputs["artifact_ids"]
    result = _Products(root).load({"run_id": parent, "artifact_id": artifact_id}).payload
    assert result["source"]["model_run_id"] == fresh
    assert result["source"]["model_artifact_id"] == f"{family}_1"
    assert result["result"]["model_run_id"] == fresh


@pytest.mark.parametrize("change", ["same", "different-question", "different-event", "missing-unit", "no-receipt"])
def test_refit_rechecks_the_question_event_and_signed_change(change):
    question = "如果剂量降低 2 毫克，缓解的概率会提高多少？"
    labels = {"dose": {"name": "dose", "variable_label": "剂量（毫克）"},
              "outcome": {"name": "outcome", "value_labels": {"0": "持续", "1": "缓解"}}}
    facts = {"source": {"run_id": "child", "node_ref": "stage:cleaned", "sha256": "a" * 64},
             "dataset": {"columns": [{"name": name} for name in labels], "columns_omitted": 0},
             "declared_labels": labels, "model": {"model_type": "logit", "node_ref": "model:logit_1",
                                                  "outcome": "outcome", "predictors": ["dose"]}}
    if change == "different-event":
        labels["outcome"]["value_labels"] = {"0": "缓解", "1": "持续"}
    if change == "missing-unit":
        labels["dose"]["variable_label"] = "剂量"
    content = json.dumps({"context": {"observations": facts}, "guidance": "Registered refit."})
    receipt = None if change == "no-receipt" else (question, content)
    core = SimpleNamespace(refit_probability_prefetch=lambda: receipt, _core_phase=None, _steps_used=0,
                           tools=[{"tool_id": name} for name in ("inspect_data_schema", "inspect_node_context")])
    current = question.replace("2", "5") if change == "different-question" else question
    result = first_contrast(core, current, after_refit=True)
    if change != "same":
        assert result is None
    else:
        packet = json.loads(result["packet"])
        assert packet["context"]["observations"]["probability_change"] == {"dose": {"outcome": {"delta": "-2"}}}
        assert "postestimation.discrete_change (model_ref, variable, signed delta" in packet["guidance"]


def test_same_ask_confirms_refit_then_composes_its_contrast(tmp_path):
    import asyncio
    from pathlib import Path

    from fastapi.testclient import TestClient
    from scripts.agent_eval.runner import _confirm
    from tests.test_agent_routes import _config
    from workbench.agent.model import ModelStreamEvent, provider_request_parts
    from workbench.agent.operations import OperationRecordStore
    from workbench.agent.runtime_adapter import headless_runtime_scope
    from workbench.app import app
    from workbench.cli_agent import continue_headless, run_headless
    from workbench.orchestrator import run_workflow
    from workbench.projects import create_project

    root = create_project(tmp_path, "cohort").root
    fit = run_workflow(root, [Path(__file__).parent / "fixtures/postestimation/data.csv"], mode="auto",
                       model_type="ols", y="yb", x=["x1", "x2"],
                       labels={"variable_labels": {"x1": "收入（千元）", "yb": "住房"},
                               "value_labels": {"yb": {"0": "无住房", "1": "拥有住房"}}})
    head = fit["run_id"]
    requests = []

    class Select:
        config = _config()

        async def stream(self, request):
            messages, _ = provider_request_parts(request, reasoning_source=None)
            requests.append(messages)
            packet = json.loads(next(m["content"] for m in reversed(messages)
                                     if m.get("name") == "workbench_data_prefetch"))
            facts = packet["context"]["observations"]
            source, model = facts["source"], facts["model"]
            if len(requests) in {1, 3}:
                op = "model.rerun" if len(requests) == 1 else "operation.multi_step"
                node = model["node_ref"] if op == "model.rerun" else source["node_ref"]
                name, args = "inspect_operation_contract", {"operation_id": op, "owner_run_id": source["run_id"],
                                                             "active_head_run_id": head, "op_node_id": node}
            elif len(requests) in {2, 4}:
                result = json.loads(next(m["content"] for m in reversed(messages) if m["role"] == "tool"))["output"]
                pre = {k: result[k] for k in ("active_head_run_id", "owner_resolution", "context_version", "context_fingerprint")}
                if len(requests) == 2:
                    op, changes = "model.rerun", {"model_type": "logit"}
                else:
                    variable, = facts["probability_change"]
                    signed = facts["probability_change"][variable][model["outcome"]]["delta"]
                    op = "operation.multi_step"
                    changes = {"playbook": {"id": "logit_change_report", "variable": variable,
                                            "model_ref": model["node_ref"], "delta": float(signed)}}
                name, args = "run_operation", {"operation_id": op, "changes": changes, "preconditions": pre,
                    "target": {"run_id": result["owner_run_id"], "node_ref": result["op_node_id"]},
                    "evidence_refs": [], "expected_effect": [], "risks": []}
            else:
                yield ModelStreamEvent.text_delta(request.request_id, "Stop.")
                yield ModelStreamEvent.done(request.request_id)
                return
            yield ModelStreamEvent.tool_call_delta(request.request_id, {
                "tool_id": name, "tool_call_id": f"call-{len(requests)}", "arguments": args})
            yield ModelStreamEvent.done(request.request_id, "tool_calls")

    params = {"project_root": str(root)}
    with headless_runtime_scope(adapter_factory=lambda _: Select(), config=_config()), TestClient(app) as client:
        created = client.post("/agent/sessions", params=params, json={"role": "chain", "chain_id": f"run:{head}",
            "run_id": head, "focus": {"kind": "node", "id": "model:ols_1", "run_id": head, "label": "OLS"}})
        session = created.json()["session_id"]
        options = {"mode": "ask", "execution_policy": "proposal_only", "on_event": lambda _: None}
        question = "请说明收入每增加 1 万元，拥有住房的概率变化多少。"
        records = OperationRecordStore(root / "workbench")
        for i, operation in enumerate(("model.rerun", "operation.multi_step")):
            turn = asyncio.run(continue_headless(root, session, **options) if i else
                               run_headless(root, question, session_id=session, **options))
            if i:
                from workbench.agent.operation_outcome import produced_run

                receipt = next(m["content"] for m in reversed(requests[2])
                               if m.get("name") == "workbench_operation_result")
                child = produced_run(record.to_dict())
                assert child and f"It produced run {child}," in receipt
                assert f"head stays run {head}." in receipt
                assert f'model_run_id to "{child}"' in receipt and '"model:logit_1"' in receipt
                assert child != head
                packet = json.loads(next(m["content"] for m in reversed(requests[2])
                                         if m.get("name") == "workbench_data_prefetch"))
                facts = packet["context"]["observations"]
                assert facts["source"]["run_id"] == child
                assert facts["model"]["node_ref"] == "model:logit_1"
                assert facts["probability_change"] == {"x1": {"yb": {"delta": "10"}}}
                assert "postestimation.discrete_change (model_ref, variable, signed delta" in packet["guidance"]
            proposal, = turn["pending_proposals"]
            assert proposal["operation_id"] == operation
            assert not any(r.proposal_id == proposal["proposal_id"] for r in records.list_records())
            confirmed = _confirm(client, root, session, head, proposal)
            assert confirmed["status"] == "completed", confirmed
            record, = [r for r in records.list_records() if r.proposal_id == proposal["proposal_id"]]
            assert record.status == "completed", record.error
    state = record.outputs["workflow_state"]["steps"]
    comparison, = state["comparison"]["artifact_ids"]
    report = next(a for a in state["report"]["artifact_ids"] if a.endswith("_html"))
    child_root = root / "runs" / child
    artifacts = {a["artifact_id"]: child_root / a["path"]
                 for a in json.loads((child_root / "artifacts_index.json").read_bytes())["artifacts"]}
    assert len(requests) == 4
    assert json.loads(artifacts[comparison].read_bytes())["result"]["model_run_id"] == child
    assert comparison in artifacts[report].read_text()

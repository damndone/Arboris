"""Export confirmation validates the owner's full script path and records its options."""
import asyncio
import hashlib
import json
from pathlib import Path
import zipfile

import pytest
from fastapi.testclient import TestClient

from tests.test_agent_plan_preflight import SESSION, _execute_tool, fixture
from tests.test_script_export_lineage_builder import data_path, model_path, wald_path
from tests.test_v192_agent_chain_exports import _runtime
from workbench import analysis_ledger
from workbench.agent.chains import ChainStore
from workbench.agent.session import JsonlSessionRepository
from workbench.app import app
from workbench.cli_agent import run_headless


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

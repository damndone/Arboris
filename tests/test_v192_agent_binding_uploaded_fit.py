import asyncio
import json

from fastapi.testclient import TestClient

from tests.test_agent_routes import _config
from workbench.agent.model import ModelStreamEvent
from workbench.agent.runtime_adapter import headless_runtime_scope
from workbench.app import app
from workbench.cli_agent import run_headless
from workbench.projects import create_project


def test_main_reviews_verified_upload_without_a_placeholder_run(tmp_path):
    root = create_project(tmp_path, "uploads").root
    params = {"project_root": str(root)}
    fit = {"model_type": "ols", "y": "wage", "x": ["school"], "covariance": "robust"}
    calls = [("inspect_uploaded_draft", {}), ("propose_uploaded_fit", {"model_params": {**fit, "y": ["wage"]}}),
                  ("propose_uploaded_fit", {"model_params": fit})]

    class Select:
        config = _config()

        async def stream(self, request):
            selected = calls.pop(0) if calls and request.tools else None
            if selected is None:
                yield ModelStreamEvent.text_delta(request.request_id, "The approved wage model is available.")
                yield ModelStreamEvent.done(request.request_id, "stop")
                return
            tool, args = selected
            yield ModelStreamEvent.tool_call_delta(request.request_id, {"tool_id": tool, "tool_call_id": tool, "arguments": args})
            yield ModelStreamEvent.done(request.request_id, "tool_calls")

    csv = b"wage,school\n" + "".join(f"{i + i % 3},{i}\n" for i in range(40)).encode()
    with headless_runtime_scope(adapter_factory=lambda _: Select(), config=_config()), TestClient(app) as c:
        upload = c.post("/uploads", data=params, files={"file": ("sample.csv", csv, "text/csv")}).json()
        stored = c.post("/pipeline-drafts/genesis", params=params, json={
            "filename": "sample.csv", "upload_sha256": upload["sha256"], "columns": ["client_only"]}).json()
        ref = {"draft_id": stored["draft"]["draft_id"], "draft_hash": stored["draft_hash"]}
        create = {"role": "main", "context_packet": {"scope": "global_project", "genesis_draft": ref, "columns": ["client_only"]}}
        other_root = create_project(tmp_path, "other").root
        assert c.post("/agent/sessions", params={"project_root": str(other_root)}, json=create).status_code == 409
        session = c.post("/agent/sessions", params=params, json=create).json()["session_id"]
        result = asyncio.run(run_headless(root, "Inspect the upload and fit the wage model.", session_id=session,
                                         mode="ask", execution_policy="proposal_only", on_event=lambda _: None))
        proposal, = result["pending_proposals"]
        assert not list((root / "runs").glob("*/run_manifest.json"))
        assert proposal["preconditions"]["genesis_draft"] == ref and "run_id" not in proposal["target"]
        assert list((root / "data/pipeline_drafts").glob("draft_*.json")) == [root / "data/pipeline_drafts" / (ref["draft_id"] + ".json")]
        messages = c.get(f"/agent/sessions/{session}", params=params).json()["messages"]
        header = json.loads(next(m["content"] for m in messages if m["name"] == "inspect_uploaded_draft"))["output"]
        bad_fit = next(m for m in messages if m["name"] == "propose_uploaded_fit" and "model_params.y" in m["content"])
        assert "expected string" in bad_fit["content"]
        assert "model_params" not in header
        assert header["columns"] == ["wage", "school"] and header["upload_sha256"] == upload["sha256"]
        url = f"/agent/sessions/{session}/proposals/{proposal['proposal_id']}/confirm"
        approved = {"revision": proposal["revision"], "fingerprint": proposal["fingerprint"]}
        assert c.post(url, params=params, json={**approved, "active_head_run_id": "draft:" + ref["draft_id"]}).status_code == 409
        # Recover after the reviewed candidate was saved but dispatch did not start.
        from workbench.agent.genesis_upload import candidate
        from workbench.lineage.pipeline_drafts import PipelineDraftStore
        checkpoint, _ = candidate(root, ref, fit)
        PipelineDraftStore(root).create(checkpoint)
        assert not list((root / "runs").glob("*/run_manifest.json"))
        response = c.post(url, params=params, json=approved)
        assert response.status_code == 200, response.text
        record = response.json()["operation"]
        assert record["status"] == "completed", record.get("error")
        projection = c.get(f"/agent/sessions/{session}/operations/{record['record_id']}", params=params)
        assert projection.status_code == 200, projection.text
        run = root / "runs" / record["outputs"]["run_id"]
        assert (run / "model_results/ols_1.json").is_file()
        assert c.post(url, params=params, json=approved).json()["operation"]["record_id"] == record["record_id"]
        calls.append(("propose_uploaded_fit", {"model_params": fit}))
        repeated = asyncio.run(run_headless(root, "Check the identical fit again.", session_id=session, mode="ask",
                                            execution_policy="proposal_only", on_event=lambda _: None))
        assert not repeated["pending_proposals"]
        messages = c.get(f"/agent/sessions/{session}", params=params).json()["messages"]
        receipt = json.loads(next(m["content"] for m in reversed(messages) if m["name"] == "propose_uploaded_fit"))["output"]
        assert receipt["executed"] and receipt["reused"] and receipt["operation"]["record_id"] == record["record_id"]
        assert receipt["operation"]["run_id"] == run.name
        assert len(list((root / "runs").glob("*/run_manifest.json"))) == 1

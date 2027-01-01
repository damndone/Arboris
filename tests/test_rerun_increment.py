"""2B.3 — POST /rerun incremental wiring + from_node replacement semantics.

With WORKBENCH_INCREMENTAL_CACHE on, a rerun flows through the node-level Merkle cache
(orchestrator `run_pipeline_traced`). The `from_node` is the *replaced* op node: the new
model branch reuses the parent's shared upstream stage-output (same node_hash) and the new
model is a SIBLING of the old one off that shared prefix — never chained after it (spec §3.4).
"""
import json
import time
from pathlib import Path

from fastapi.testclient import TestClient

from tests.operation_request_fixtures import RunRequests
from workbench.api import app
from workbench.projects import create_project

client = TestClient(app)
runs = RunRequests(client, tries=120)


def test_rerun_records_from_node_and_reuses_upstream(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("WORKBENCH_INCREMENTAL_CACHE", "1")
    project = create_project(tmp_path, "demo")
    parent = runs.create(project.root)
    parent_model = runs.model_node(project.root, parent)

    resp = client.post(
        f"/runs/{parent}/rerun",
        params={"project_root": str(project.root)},
        json={"from_node": parent_model, "op_overrides": {"covariance": "unadjusted"}},
    )
    assert resp.status_code == 200
    child = resp.json()["run_id"]
    runs.wait(project.root, child)

    # (1) from_node is recorded as the replaced op node.
    inputs = json.loads((project.root / "runs" / child / "run_inputs.json").read_text())
    assert inputs["from_node"] == parent_model
    assert inputs["rerun_of"] == parent

    # (2) Upstream cleaning stage reuses identity: same node_hash as the parent, status
    #     recomputed_same_hash (not a fresh miss_executed); estimation is the new compute.
    def _trace(run_id: str) -> dict[str, dict]:
        """The run reports completed inside its last stage; the trace is written just after that."""
        path = project.root / "runs" / run_id / "incremental_trace.json"
        deadline = time.monotonic() + 10
        while not path.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        tr = json.loads(path.read_text())
        return {t["stage"]: t for t in tr}

    parent_trace, child_trace = _trace(parent), _trace(child)
    assert child_trace["cleaning"]["node_hash"] == parent_trace["cleaning"]["node_hash"]
    assert child_trace["cleaning"]["status"] in {"hit_reused", "recomputed_same_hash"}
    assert child_trace["estimation"]["status"] == "miss_executed"
    assert child_trace["estimation"]["node_hash"] != parent_trace["estimation"]["node_hash"]


def test_rerun_new_model_is_sibling_not_chained(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("WORKBENCH_INCREMENTAL_CACHE", "1")
    project = create_project(tmp_path, "demo")
    parent = runs.create(project.root)
    parent_model = runs.model_node(project.root, parent)
    resp = client.post(
        f"/runs/{parent}/rerun",
        params={"project_root": str(project.root)},
        json={"from_node": parent_model, "op_overrides": {"covariance": "unadjusted"}},
    )
    child = resp.json()["run_id"]
    runs.wait(project.root, child)

    hs = client.get(
        f"/runs/{child}/graph",
        params={"project_root": str(project.root), "view": "headset"},
    ).json()
    stage_of = {key: n.get("producing_stage") for key, n in hs["nodes"].items()}

    # Both estimation (model) nodes hang off the shared cleaning prefix — sibling fork.
    est_keys = {k for k, s in stage_of.items() if s == "estimation"}
    assert len(est_keys) == 2  # M1 and M2
    for key in est_keys:
        parents = [e["source"] for e in hs["edges"] if e["target"] == key]
        assert parents, f"estimation node {key} has no parent edge"
        # Parent of each model is the cleaning output, never another estimation node.
        assert all(stage_of[p] == "cleaning" for p in parents)
    # No estimation -> estimation edge (M1 is NOT chained before M2).
    assert not any(
        stage_of.get(e["source"]) == "estimation" and stage_of.get(e["target"]) == "estimation"
        for e in hs["edges"]
    )

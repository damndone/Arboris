"""Typed proposal setup for existing lifecycle and execution tests."""

from contextlib import contextmanager


def assert_status(response, expected):
    actual = response.status_code
    if actual != expected:
        raise AssertionError(f"Expected HTTP {expected}, received {actual}. {response.text}")


def project_get(client, path, root, **params):
    return client.get(path, params={"project_root": str(root), **params})


def project_request(send, path, root, body):
    return send(path, params={"project_root": str(root)}, json=body)


def admit_proposal(orchestrator, *, chain_id, command_id=None, proposal_id=None, session_id=None, **arguments):
    from workbench.agent.operation_requests import OperationRequest

    return orchestrator.admit_operation_request(
        OperationRequest.from_arguments(arguments), chain_id=chain_id, command_id=command_id,
        proposal_id=proposal_id, session_id=session_id,
    ).proposal


def tool_definition(tool_id, side_effect, input_schema, handler, **options):
    from workbench.agent.tools import ToolDefinition
    return ToolDefinition(tool_id=tool_id, version="v1", side_effect=side_effect,
                          input_schema=input_schema, handler=handler, **options)


def async_test(test):
    """Run each asynchronous scenario in its own event loop, preserving pytest fixtures and marks."""
    import asyncio
    from functools import wraps

    @wraps(test)
    def run(*args, **kwargs):
        return asyncio.run(test(*args, **kwargs))

    return run


def execute_tool(registry, request, *, session_id, **options):
    import asyncio
    return asyncio.run(registry.execute(request, session_id=session_id, **options))


def call_tool(registry, call_id, name, arguments, *, session_id, **options):
    return execute_tool(registry, tool_request(call_id, name, arguments), session_id=session_id, **options)


def tool_event(request_id, call_id, name, arguments):
    from workbench.agent.model import ModelStreamEvent
    return ModelStreamEvent.tool_call_delta(request_id, tool_request(call_id, name, arguments))


def tool_request(call_id, name, arguments):
    return {"tool_call_id": call_id, "tool_id": name, "arguments": arguments}


def node_target(run_id, ref, node_hash, forest_key):
    return {"run_id": run_id, "node_ref": ref, "node_hash": node_hash, "forest_node_key": forest_key}


def node_conditions(version, fingerprint, head, resolution):
    return {"context_version": version, "context_fingerprint": fingerprint,
            "active_head_run_id": head, "owner_resolution": resolution}


def post_project(client, parent, name):
    return client.post("/projects", json={"parent": str(parent), "name": name})


def post_csv_run(client, form, filename, content):
    return client.post("/runs", data=form, files={"file": (filename, content, "text/csv")})


def fetch_run(client, run_id, root):
    return client.get(f"/runs/{run_id}", params={"project_root": root})


@contextmanager
def captured_workflow(timeout=5):
    from unittest.mock import patch
    from workbench.events import get_event_manager

    from workbench.orchestrator._manifest import _write_manifest

    def finish(root, run_id, paths, mode, y, x, config, started_at, **kwargs):
        _write_manifest(root, run_id, mode, "completed", [], started_at=started_at, y=y, x=x)
        return {"run_id": run_id, "status": "completed"}

    with patch("workbench.services.run_service._run_workflow", side_effect=finish) as workflow:
        try:
            yield workflow
        finally:
            get_event_manager().executor.submit(lambda: None).result(timeout=timeout)


class RunRequests:
    def __init__(self, client, tries=100):
        self.client = client
        self.tries = tries

    def detail(self, project_root, run_id, tries=None, *, interval=0.1, deadline_s=None):
        import time
        from workbench.domain import TERMINAL_RUN_STATUSES

        deadline = time.monotonic() + deadline_s if deadline_s is not None else None
        remaining = self.tries if tries is None else tries
        status = None
        while (time.monotonic() < deadline if deadline is not None else remaining > 0):
            response = fetch_run(self.client, run_id, str(project_root))
            assert response.status_code == 200, response.text
            body = response.json()
            status = body.get("status")
            if status in TERMINAL_RUN_STATUSES:
                return body
            remaining -= 1
            time.sleep(interval)
        raise TimeoutError(f"run {run_id} did not finish, last status={status!r}")

    def wait(self, *args, **kwargs):
        return self.detail(*args, **kwargs)["status"]

    def create(self, project_root, model_type="ols", *, two_x=False, require_completed=False):
        import io

        x = "x1,x2" if two_x else "x"
        rows = [f"y,{x}"] + [f"{1+2*i},{i}" + (f",{i*3}" if two_x else "") for i in range(35)]
        response = post_csv_run(self.client, {
            "project_root": str(project_root), "mode": "auto", "model_type": model_type, "y": "y", "x": x,
        }, "d.csv", io.BytesIO(("\n".join(rows) + "\n").encode()))
        response.raise_for_status()
        run_id = response.json()["run_id"]
        status = self.wait(project_root, run_id)
        if require_completed:
            assert status == "completed"
        return run_id

    def model_node(self, project_root, run_id):
        graph = self.client.get(f"/runs/{run_id}/graph", params={"project_root": str(project_root)}).json()
        return next(n["id"] for n in graph["nodes"].values() if n.get("stage") == "model")


def make_family_run(runs_dir, run_id, *, rerun_of=None):

    run_root = runs_dir / run_id
    run_root.mkdir(parents=True)
    write_fixture(run_root / "run_inputs.json", {"run_input_schema_version": 1, "rerun_of": rerun_of, "form": {}})
    write_fixture(run_root / "node_index.json", {})
    return run_root


def write_fixture(path, value, *, encoding="utf-8", **options):
    import json

    return path.write_text(json.dumps(value), encoding=encoding, **options)


def write_project_run(project_root, *, run_id="run-a", with_upload=False, report_available=True):
    from workbench.graph_model import Graph, Node, NodeKind, Stage
    from workbench.graph_store import GraphStore

    runs_root = project_root / "runs"
    run_root = runs_root / run_id
    run_root.mkdir(parents=True)
    inputs = {"rerun_of": None, "form": {"model_type": "ols"}}
    if with_upload:
        from workbench.lineage.upload_store import store_upload_bytes
        upload_sha = store_upload_bytes(project_root, b"y,x\n2,1\n4,2\n6,3\n", filename="source.csv")
        inputs["form"].update(y="y", x="x")
        inputs["upload"] = {"sha256": upload_sha, "filename": "source.csv"}
    GraphStore(runs_root).write(
        Graph(
            schema_version=3,
            run_id=run_id,
            nodes={
                "model:ols_1": Node(
                    id="model:ols_1",
                    kind=NodeKind.MODEL,
                    display_label="OLS",
                    created_at="2026-07-14T00:00:00+00:00",
                    parent_stage_id=None,
                    branch_id="main",
                    stage=Stage.MODEL,
                )
            },
            edges={},
            branches={},
        )
    )
    write_fixture(run_root / "node_index.json", {"model:ols_1": {"node_hash": "hash-a"}})
    write_fixture(run_root / "run_inputs.json", inputs)
    write_fixture(run_root / "run_manifest.json", {
        "status": "completed",
        "started_at": "2026-07-14T00:00:00+00:00",
        "model_routing": {
            "requested_model_type": "ols",
            "effective_model_type": "ols",
        },
    })
    (run_root / "model_results").mkdir()
    write_fixture(run_root / "model_results" / "ols_1.json", {
        "model_id": "ols_1",
        "model_type": "ols",
        "nobs": 100,
        "coefficients": {"x1": {"estimate": 1.2}},
    })
    write_fixture(run_root / "diagnostic_summary.json", {
        "model_identity": {
            "model_label": "OLS regression",
            "model_family": "ols",
            "y_variable": "y",
            "x_variables": ["x1"],
            "n_observations": 100,
        },
        "diagnostics": {
            "blockers": [],
            "warnings": [
                {
                    "issue_id": "issue-1",
                    "severity": "WARNING",
                    "code": "MODEL_DIAGNOSTIC_WARNING",
                    "message": "Review residual variance before interpretation.",
                    "variables": ["x1"],
                    "is_user_action_required": True,
                }
            ],
            "cautions": [],
            "info": [],
        },
        **({"run_status": {"report_render_status": "complete", "report_available": True}}
           if report_available else {}),
        "narrative_contract": {
            "constraints": {"causal_language_allowed": False}
        },
        "coefficients_summary": {"rows": []},
        "model_quality": {
            "metrics": {"r_squared": 0.72, "aic": 120.5, "bic": 125.1},
            "primary_metric_keys": ["r_squared", "aic"],
        },
    })

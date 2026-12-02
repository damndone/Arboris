"""An explicit fit can be proposed from the first real Ask request."""
import json

from tests.test_v192_agent_prefetch import chain, panel_seed


def fit_contract(body):
    return next((json.loads(m["content"])["observations"] for m in body["messages"]
                 if m.get("name") == "workbench_fit_contract"), None)


def test_explicit_fit_first_request_binds_live_workflow(panel_seed, monkeypatch):
    focus = {"kind": "node", "id": "model:ols_1", "run_id": panel_seed[1].name}
    _, _, send = chain(panel_seed, monkeypatch, focus=focus)
    payload = fit_contract(send("Fit 2SLS to the registered data."))
    assert payload is not None
    assert payload["iv_workflow_fields"]["changes.steps[].spec.model_family"] == "iv_2sls"
    target = payload["inspected_address"]["target"]
    assert target == {"node_ref": focus["id"], "run_id": panel_seed[1].name}
    assert payload["inspected_address"]["preconditions"]["active_head_run_id"] == target["run_id"]
    assert fit_contract(send("Fit GMM instead of 2SLS.")) is None
    assert fit_contract(send("只读取保存的结果，不要重新拟合。比较当前 IV/2SLS 与同源 OLS。")) is None


def test_narrowed_or_stale_scope_skips_bound_fit(panel_seed, monkeypatch):
    from tests.test_v192_agent_prefetch import REMOTE
    from workbench.egress import EgressPolicy, save_policy

    run = panel_seed[1].name
    focus = {"kind": "node", "id": "model:ols_1", "run_id": run}
    orch, core, send = chain(panel_seed, monkeypatch, focus=focus)
    question = "Fit two-stage least squares."
    save_policy(panel_seed[0].project_root, EgressPolicy(providers={REMOTE.provider_id: frozenset({"metadata"})}))
    assert "inspected_address" not in (fit_contract(send(question)) or {})
    save_policy(panel_seed[0].project_root, EgressPolicy())
    tools = core.tools
    core.attach_tools([t for t in tools if t["tool_id"] != "inspect_operation_contract"], core.tool_runtime)
    assert fit_contract(send(question)) is None
    core.attach_tools(tools, core.tool_runtime)
    orch.repository.append("session", "custom_message", {
        "message_type": "agent_focus", "name": "workbench_agent_focus", "audience": "model",
        "content": "A different focus.", "metadata": {"focus": {**focus, "run_id": "different-run"}},
    })
    assert fit_contract(send(question)) is None

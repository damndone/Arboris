"""Ask can bind a registered two-period workflow without a provider contract lookup."""
import json

import pytest

from tests.test_agent_initial_plan_facts import panel_seed
from tests.test_v192_agent_prefetch import chain
from tests.test_v192_agent_prefetch_did_intent import QUESTION
from tests.test_v192_agent_prefetch_explicit_fit import fit_contract
from workbench.artifacts import register_artifact, write_json
from workbench.egress import EgressPolicy, save_policy


@pytest.fixture
def cross_section(panel_seed):
    _, run = panel_seed
    node_index = run / "node_index.json"
    write_json(node_index, {**json.loads(node_index.read_text()), "stage:cleaned": {"node_hash": "b" * 64}})
    index_path = run / "artifacts_index.json"
    index = json.loads(index_path.read_text())
    index["artifacts"] = [item for item in index["artifacts"] if item["artifact_id"] not in
                          {"data_profile", "analysis_router"}]
    write_json(index_path, index)
    profile = run / "staged" / "data_profile.json"
    document = json.loads(profile.read_text())
    for name, count in (("site", 2), ("quarter", 2), ("outcome", 12)):
        document["columns"][name]["unique_count"] = count
    write_json(profile, document)
    register_artifact(run, "data_profile", profile, "profile", "profiling", ["cleaned_dataset"])
    router = run / "staged" / "analysis_router.json"
    write_json(router, {"kind": "cross_section"})
    register_artifact(run, "analysis_router", router, "metadata", "analysis_router", ["data_profile"])
    return panel_seed


def test_two_period_receives_only_the_scoped_address(cross_section, monkeypatch):
    _, run = cross_section
    _, _, send = chain(cross_section, monkeypatch, focus={"kind": "node", "id": "stage:cleaned", "run_id": run.name})
    body = send(QUESTION)
    view = fit_contract(body)
    packet = next(json.loads(m["content"]) for m in body["messages"] if m.get("name") == "workbench_fit_contract")
    assert "only fit_ref and playbook" in packet["guidance"]
    assert view["playbook_id"] == "two_group_two_period"
    assert view["inspected_address"]["target"] == {"run_id": run.name, "node_ref": "stage:cleaned"}
    assert view["inspected_address"]["preconditions"]["active_head_run_id"] == run.name
    assert set(view) == {"playbook_id", "fit_ref", "inspected_address"}
    assert len(bytes.fromhex(view["fit_ref"])) == 32


@pytest.mark.parametrize("limit", ["other_method", "private_indicator", "denied_step", "read", "wrong_focus", "no_state", "no_inspection"])
def test_two_period_address_requires_admitted_fit_and_visible_design(cross_section, monkeypatch, limit):
    from workbench.agent.permissions import Rule, Rules, PermissionClass, permission_class

    provider, run = cross_section
    focus = {"kind": "node", "id": "model:ols_1" if limit == "wrong_focus" else "stage:cleaned", "run_id": run.name}
    orch, core, send = chain(cross_section, monkeypatch, focus=focus)
    if limit == "private_indicator":
        save_policy(provider.project_root, EgressPolicy(columns={"site": "restricted"}))
    if limit == "denied_step":
        orch.permission_rules = Rules(deny=(Rule(permission_class("data.feature_recipe"), "data.feature_recipe"),))
    if limit == "no_state":
        save_policy(provider.project_root, EgressPolicy(providers={"remote": frozenset({"metadata"})}))
    if limit == "no_inspection":
        core.attach_tools([t for t in core.tools if t["tool_id"] != "inspect_operation_contract"], core.tool_runtime)
    if limit == "read":
        orch.permission_rules = Rules(deny=(Rule(PermissionClass.READ),))
    assert fit_contract(send("Estimate OLS instead of a 2×2 DID." if limit == "other_method" else QUESTION)) is None


def test_saved_plan_rechecks_address_and_respects_focus_change(cross_section, monkeypatch):
    import httpx
    from workbench.llm import client

    _, run = cross_section
    orch, core, send = chain(cross_section, monkeypatch)
    captured = []
    def reply(request):
        captured.append(json.loads(request.content))
        if len(captured) == 1:
            args = {"question": QUESTION, "criteria": ["Compare four observed means"], "steps": [
                {"step_id": "analysis", "title": "Check cells and contrast", "expected_outputs": ["contrast"],
                 "operation_ids": ["statistical.explore", "data.feature_recipe", "model.genesis"]}],
                "completion": {"scope": "question", "source": {"artifact_id": "cleaned_dataset", "run_id": run.name},
                               "playbooks": []}}
            delta = {"tool_calls": [{"index": 0, "id": "plan", "type": "function", "function":
                     {"name": "update_plan", "arguments": json.dumps(args)}}]}
            reason = "tool_calls"
        else:
            delta, reason = {"content": "Recorded."}, "stop"
        event = {"choices": [{"index": 0, "delta": delta, "finish_reason": reason}]}
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              text="data: " + json.dumps(event) + "\n\ndata: [DONE]\n\n")
    monkeypatch.setattr(client, "_async_client_factory", lambda config: httpx.AsyncClient(
        transport=httpx.MockTransport(reply), event_hooks={"request": [client._agent_request_hook]}))
    import asyncio
    from workbench.egress import egress_project
    with egress_project(cross_section[0].project_root):
        asyncio.run(core.prompt(QUESTION, budget={"max_steps": 2, "timeout_s": 300}))
    first, second = [fit_contract(body) for body in captured]
    assert first["inspected_address"] == second["inspected_address"]
    assert orch._current_plan("session").status == "draft"
    entry = next(e for e in orch.repository.get_branch("session")
                 if (e.idempotency or {}).get("stage") == "first_turn_prefetch")
    orch.repository.append("session", "custom_message", {"message_type": "agent_focus", "name": "workbench_agent_focus",
                           "metadata": {"focus": {"kind": "node", "id": "model:ols_1", "run_id": run.name}}})
    assert core.two_period_contract_target(entry.idempotency["key"], {tool["tool_id"] for tool in core.tools}) is None


def test_focus_change_during_local_inspection_withholds_address(cross_section, monkeypatch):
    _, run = cross_section
    orch, core, send = chain(cross_section, monkeypatch)
    execute = core.tool_runtime.execute
    async def inspect(call, **kwargs):
        result = await execute(call, **kwargs)
        if call.get("tool_id") == "inspect_operation_contract":
            orch.repository.append("session", "custom_message", {"message_type": "agent_focus",
                                   "name": "workbench_agent_focus", "metadata": {"focus":
                                   {"kind": "node", "id": "model:ols_1", "run_id": run.name}}})
        return result
    monkeypatch.setattr(core.tool_runtime, "execute", inspect)
    assert fit_contract(send(QUESTION)) is None

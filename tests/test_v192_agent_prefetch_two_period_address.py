"""Ask can bind a registered two-period workflow without a provider contract lookup."""
import asyncio
import json

import pandas as pd
import pytest

from tests.test_agent_initial_plan_facts import panel_seed
from tests.test_egress import capture_agent_requests
from tests.test_v192_agent_prefetch import chain, chain_runtime, initial_packets
from tests.test_v192_agent_prefetch_did_intent import QUESTION
from tests.test_v192_agent_prefetch_explicit_fit import fit_contract
from workbench.artifacts import register_artifact, write_json
from workbench.egress import EgressPolicy, egress_project, save_policy


@pytest.fixture(autouse=True)
def _forms_kept_by_progressive_disclosure(monkeypatch):
    """The fit_ref, playbook and intent forms reach the model only under progressive disclosure, which keeps
    them until it is redesigned on the single workflow form (decisions.md, 2026-12-14)."""
    monkeypatch.setenv("WORKBENCH_AGENT_PROGRESSIVE", "1")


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
    from tests.test_progressive_disclosure import attach_protocol, offered

    _, core, send = chain(cross_section, monkeypatch, focus={"kind": "node", "id": "stage:cleaned", "run_id": run.name})
    attach_protocol(core.repository, core.session_id)
    body = send(QUESTION)
    trace = [entry.payload.get("declaration_reasons") for entry in core.repository.get_branch(core.session_id)
             if entry.payload.get("role") == "assistant"]
    assert trace and all("verified_fit" in reasons for reasons in trace)
    assert len(offered(body)) <= 12
    assert set(offered(body)["run_operation"]["parameters"]["properties"]) == {"fit_ref", "playbook", "source", "intent"}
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
    _, run = cross_section
    orch, core = chain_runtime(cross_section)

    def reply(captured):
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
        return delta, reason

    captured = capture_agent_requests(monkeypatch, reply, indexed=True)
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


@pytest.mark.parametrize("boundary", ["method", "target", "focus", "head", "sha", "deny", "egress", "offered", "proposal"])
def test_scoped_fit_after_read_and_rejected_proposal(cross_section, monkeypatch, boundary):
    provider, run = cross_section
    path = run / "processed" / "cleaned_dataset.parquet"
    pd.DataFrame([(g, t, 2 * g + t + g * t + i) for g in (0, 1) for t in (0, 1)
                  for i in range(10)], columns=["site", "quarter", "outcome"]).to_parquet(path)
    index_path = run / "artifacts_index.json"
    index = json.loads(index_path.read_text())
    index["artifacts"] = [r for r in index["artifacts"] if r["artifact_id"] != "cleaned_dataset"]
    write_json(index_path, index)
    register_artifact(run, "cleaned_dataset", path, "processed_data", "cleaning", [])
    orch, core = chain_runtime(cross_section)
    read = ("show_dataset_rows", {"run_id": run.name, "node_id": "stage:cleaned", "limit": 1})
    other = ("update_plan", {"question": "Estimate OLS instead of a 2×2 DID.", "criteria": ["OLS fit"],
             "steps": [{"step_id": "fit", "title": "Fit OLS", "operation_ids": ["model.genesis"],
                        "expected_outputs": ["coefficients"]}],
             "completion": {"scope": "question", "source": {"artifact_id": "cleaned_dataset", "run_id": run.name},
                            "playbooks": []}})
    boundary_call = read
    if boundary == "method":
        boundary_call = other
    if boundary == "target":
        boundary_call = (read[0], {**read[1], "node_id": "model:ols_1"})
    actions = [read, ("run_operation", {"unknown_argument": True}), boundary_call,
               ("calculate", {"calculations": [{"expression": "1 + 1"}]})]

    def reply(captured):
        i = len(captured) - 1
        if boundary == "focus" and i == 2:
            orch.repository.append("session", "custom_message", {"message_type": "agent_focus",
                "name": "workbench_agent_focus", "metadata": {"focus": {"kind": "node", "id": "model:ols_1"}}})
        if i == 2 and boundary == "head":
            monkeypatch.setattr(orch, "_resolve_chain_head", lambda *_: "other-run")
        if i == 2 and boundary == "sha":
            index_path = run / "artifacts_index.json"
            index = json.loads(index_path.read_text())
            for artifact in index["artifacts"]:
                if artifact["artifact_id"] == "cleaned_dataset":
                    artifact["sha256"] = "d" * 64
            index_path.write_text(json.dumps(index))
        if i == 2 and boundary == "deny":
            from workbench.agent.permissions import Rules, Rule, permission_class
            op = "data.feature_recipe"
            orch.permission_rules = Rules(deny=(Rule(permission_class(op), op),))
        if i == 2 and boundary == "egress":
            from workbench.egress import EgressPolicy, save_policy
            save_policy(provider.project_root, EgressPolicy(columns={"site": "restricted"}))
        if i == 2 and boundary == "offered":
            monkeypatch.setattr(core, "tools", [t for t in core.tools if t["tool_id"] != "inspect_operation_contract"])
        if i < len(actions):
            name, args = actions[i]
            if i == 2 and boundary == "proposal":
                name, args = "run_operation", {"fit_ref": fit_contract(captured[-1])["fit_ref"],
                    "playbook": {"id": "two_group_two_period", "outcome": "outcome", "group": "site",
                                 "period": "quarter", "control": 0, "treated": 1, "pre": 0, "post": 1}}
            delta = {"tool_calls": [{"index": 0, "id": f"call-{i}", "type": "function",
                     "function": {"name": name, "arguments": json.dumps(args)}}]}
            reason = "tool_calls"
        else:
            delta, reason = {"content": "Recorded."}, "stop"
        return delta, reason

    captured = capture_agent_requests(monkeypatch, reply)
    with egress_project(provider.project_root):
        asyncio.run(core.prompt(QUESTION, budget={"max_steps": 5, "timeout_s": 300}))
    views = list(map(fit_contract, captured))
    assert views[0] and views[:3] == [views[0]] * 3
    if boundary == "proposal":
        assert not any(views[3:])
        assert len(list(orch.proposal_store.proposals_dir.glob("*.jsonl"))) == 1
        assert orch.operation_store.list_records() == []
    else:
        assert views[3:] == [None, None]
    if boundary == "method":
        assert orch._current_plan("session").question == other[1]["question"]

def test_only_argument_validation_can_bridge_a_run_operation_receipt():
    from workbench.agent.request_projection import continues_two_period_fit

    call = {"role": "assistant", "tool_calls": [{"tool_id": "run_operation", "tool_call_id": "proposal",
                                                 "arguments": {}}]}
    for receipt in ({"ok": True, "output": {"requires_confirmation": True}},
                    {"ok": True, "output": {"status": "completed"}},
                    {"ok": False, "error": "permission_denied"}):
        result = {"role": "tool", "name": "run_operation", "tool_call_id": "proposal",
                  "content": json.dumps(receipt)}
        assert not continues_two_period_fit([call, result], [], {})


def test_invalid_intent_for_another_dataset_does_not_carry_the_previous_fit_reference():
    from workbench.agent.request_projection import continues_two_period_fit

    source = {"run_id": "r", "node_ref": "stage:current"}
    call = {"role": "assistant", "tool_calls": [{"tool_id": "run_operation", "tool_call_id": "c",
            "arguments": {"source": {**source, "node_ref": "stage:other"}, "intent": {}}}]}
    result = {"role": "tool", "name": "run_operation", "tool_call_id": "c",
              "content": json.dumps({"ok": False, "error": "invalid_tool_arguments"})}
    assert not continues_two_period_fit([call, result], [], source)


@pytest.mark.parametrize("change", [None, "digest", "command", "focus", "delivery", "mixed",
                                    "policy", "head", "source", "address", "other_design"])
def test_bound_two_period_first_card(cross_section, monkeypatch, change):
    _, run = cross_section
    path = run / "processed" / "cleaned_dataset.parquet"
    pd.DataFrame([(g, t, 2 * g + t + g * t + i) for g in (0, 1) for t in (0, 1)
                  for i in range(10)], columns=["site", "quarter", "outcome"]).to_parquet(path)
    index_path = run / "artifacts_index.json"
    index = json.loads(index_path.read_text())
    index["artifacts"] = [r for r in index["artifacts"] if r["artifact_id"] != "cleaned_dataset"]
    write_json(index_path, index)
    register_artifact(run, "cleaned_dataset", path, "processed_data", "cleaning", [])
    orch, core, send = chain(cross_section, monkeypatch)
    body = send(QUESTION)
    [facts] = initial_packets(body)
    command = next(e.idempotency["key"] for e in orch.repository.get_branch("session")
                   if (e.idempotency or {}).get("stage") == "first_turn_prefetch")
    design = {"id": "two_group_two_period", "outcome": "outcome", "group": "site", "period": "quarter",
              "control": 0, "treated": 1, "pre": 0, "post": 1}
    from workbench.agent.playbook_chains import fit_reference
    contract = fit_contract(body)
    ref = contract.get("fit_ref") or fit_reference(session_id="session", command_id=command, source=facts["source"],
        inspected_address=contract["inspected_address"], playbook_id=design["id"])
    args = {"fit_ref": ref, "playbook": design}
    if change == "digest":
        args["fit_ref"] = "0" * 64
    if change == "command":
        command = "unrelated"
    if change == "focus":
        orch.repository.append("session", "custom_message", {"message_type": "agent_focus",
            "metadata": {"focus": {"kind": "node", "id": "model:ols_1", "run_id": run.name}}})
    if change == "delivery":
        from workbench.agent.prefetch_design import _DELIVERY
        orch.repository.append("session", _DELIVERY, {"request_id": "withheld", "advice": None})
    if change == "policy":
        from workbench.agent.permissions import Rule, Rules, PermissionClass
        orch.permission_rules = Rules(deny=(Rule(PermissionClass.HIGH, "model.genesis"),))
    if change == "head":
        from workbench.agent.chains import ChainStore
        ChainStore(orch.repository.root).activate("a", active_head_run_id="other")
    if change == "source":
        index = json.loads(index_path.read_text())
        next(r for r in index["artifacts"] if r["artifact_id"] == "cleaned_dataset")["sha256"] = "c" * 64
        write_json(index_path, index)
    if change == "address":
        node_index = run / "node_index.json"
        nodes = json.loads(node_index.read_text())
        nodes["stage:cleaned"]["node_hash"] = "d" * 64
        write_json(node_index, nodes)
    if change == "other_design":
        args["playbook"] = {"id": "binary_response", "outcome": "outcome", "predictors": ["site"]}
    if change == "mixed":
        args["target"] = {"run_id": run.name, "node_ref": "model:ols_1"}
    result = asyncio.run(core.tool_runtime.execute({"tool_id": "run_operation", "tool_call_id": "fit",
        "arguments": args}, session_id="session", metadata={"command_id": command}))
    if change is None:
        assert result.ok and result.output["requires_confirmation"], result
        card = result.output["proposal"]
        assert card["target"] == {k: facts["source"][k] for k in ("run_id", "node_ref", "artifact_id")}
        assert card["preconditions"]["source_artifact_fingerprint"] == facts["source"]["sha256"]
        assert card["changes"]["steps"][-1]["operation_id"] == "model.genesis"
    else:
        assert not result.ok, result
    assert len(list(orch.proposal_store.proposals_dir.glob("*.jsonl"))) == int(change is None)
    assert orch.operation_store.list_records() == []

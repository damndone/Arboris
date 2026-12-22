"""Exercise the registered reads, live turn loop and real policy at the HTTP transport boundary."""
import asyncio
import json

import pandas as pd
import pytest

from tests.test_v192_agent_column_variation import source
from tests.test_agent_initial_plan_facts import panel_seed
from tests.test_v192_agent_prefetch import chain
from tests.test_v192_agent_request_projection import offered, setup
from workbench.agent.bounds import expand_column_table
from workbench.agent.context_tools_support import datasets
from workbench.agent.context_tools_support.requests import InspectNodeContextRequest
from workbench.egress import EgressPolicy, save_policy
from workbench.agent.initial_plan_facts import facts_message


CONTRACT = "inspect_operation_contract"
SCHEMA = "inspect_data_schema"
STEPS = ["test.t_tests", "statistical.explore"]


def selected(tmp_path):
    frame = pd.DataFrame({"arm": [0, 0, 1, 1], "balance": [2.3, 3.7, 4.0, 5.9],
                          "fixed": [4] * 4, "stratum": ["hidden value"] * 4})
    root, run, provider = source(tmp_path, frame)
    return root, dict(run_id=run, node_id="stage:source", active_head_run_id=run), provider


def request(args):
    return dict(args, operation_id="operation.multi_step", step_operation_ids=STEPS)


def read(registry, tool, args, *, scope=(CONTRACT, SCHEMA)):
    call = {"tool_call_id": "read", "tool_id": tool, "arguments": args}
    return asyncio.run(registry.execute(call, session_id="chain", metadata={"request_tool_names": scope}))


def test_one_preparation_preserves_both_registered_views_and_only_opens_one_snapshot(tmp_path, monkeypatch):
    root, args, provider = selected(tmp_path)
    _, registry, _ = setup(root, monkeypatch)
    schema = read(registry, SCHEMA, args).output
    contract = read(registry, CONTRACT, request(args)).output
    reads = []
    original = type(provider)._read_node_snapshot

    def count(self, address):
        reads.append(address.op_node_id)
        return original(self, address)

    monkeypatch.setattr(type(provider), "_read_node_snapshot", count)
    result = read(registry, CONTRACT, dict(request(args), include_data_schema=True))
    assert result.ok, "Serve both registered views from one scoped node snapshot"
    assert reads == [args["node_id"]]
    assert result.output["data_schema"] == schema["data_schema"]
    assert result.output["inspected_address"] == schema["inspected_address"] == contract["inspected_address"]
    assert result.output["contract"] == contract["contract"] and "data_schema" not in contract
    assert "hidden value" not in str(result.output)


@pytest.mark.parametrize("question,targets,field", [
    ("Estimate ATT for outcome.", ["ATT"], "completion.target"),
    ("Estimate ATE and ATC.", ["ATC", "ATE"], "completion.targets"),
    ("Estimate ATT for income and savings.", ["ATT"], "completion.targets"),
    ("Estimate the effect of dose on the outcome.", [], None),
])
def test_first_address_carries_only_requested_plan_roles(panel_seed, monkeypatch, question, targets, field):
    from workbench.artifacts import write_json
    from workbench.agent.completion_targets import TARGET_SCHEMA

    _, run = panel_seed
    index = run / "node_index.json"
    write_json(index, {**json.loads(index.read_text()), "stage:cleaned": {"node_hash": "b" * 64}})
    monkeypatch.setenv("WORKBENCH_AGENT_PROGRESSIVE", "1")
    _, _, send = chain(panel_seed, monkeypatch)
    body = send(question)
    address, = [json.loads(m["content"]) for m in body["messages"] if m.get("name") == "workbench_source_address"]
    if not targets:
        assert "update_plan" not in address
        return
    hint = address["update_plan"]
    assert hint["requested_estimands"] == targets and hint["bind_in"] == field
    assert "completion.source" not in hint and "artifact_id" in hint["guidance"], (
        "Reference the registered source already in the profile instead of publishing its stage as another artifact")
    assert hint["required_per_target"] == TARGET_SCHEMA["required"], "Publish the plan owner's actual binding keys"
    assert not {"outcome", "treatment"} & hint.keys(), "Leave the research bindings under user control"
    assert "estimand does not select the estimator" in hint["guidance"]
    assert "predictors=[treatment]" in hint["guidance"]


@pytest.mark.parametrize("tool,question,targets", [
    (CONTRACT, "Estimate ATT using the selected cohort.", ["ATT"]),
    (SCHEMA, "请同时报告 ATE 与 ATC。", ["ATC", "ATE"]),
    (CONTRACT, "Compare the two arms.", []),
])
def test_plan_roles_reach_the_request_after_a_read(tmp_path, monkeypatch, tool, question, targets):
    from tests.test_progressive_disclosure import replies
    from workbench.agent.completion_targets import TARGET_SCHEMA

    root, args, _ = selected(tmp_path)
    query = dict(request(args), include_data_schema=True) if tool == CONTRACT else args
    sent = []

    def respond(bodies):
        sent.append(bodies[-1])
        if len(sent) > 1:
            return {"content": "Checked."}, "stop"
        return {"tool_calls": [{"index": 0, "id": "read", "type": "function",
                "function": {"name": tool, "arguments": json.dumps(query)}}]}, "tool_calls"

    monkeypatch.setenv("WORKBENCH_AGENT_PROGRESSIVE", "1")
    repo, _, ask = setup(root, monkeypatch, respond=respond)
    ask(question)
    initial, inspected = sent
    assert initial["tools"][:-1] == inspected["tools"][:-1]
    for body in (initial, inspected):
        assert body["tools"][-1]["function"]["name"] == "run_operation"
    assert ("changes" in inspected["tools"][-1]["function"]["parameters"]["properties"]) == (tool == CONTRACT)
    output = replies(inspected)[-1]["output"]
    if not targets:
        assert "update_plan" not in output
        return
    hint = output["update_plan"]
    assert hint["requested_estimands"] == targets
    assert hint["bind_in"] == ("completion.targets" if len(targets) > 1 else "completion.target")
    assert hint["required_per_target"] == TARGET_SCHEMA["required"]
    assert len(json.dumps(hint)) < 512 and "arm" not in json.dumps(hint)
    receipt, = [e.payload for e in repo.get_branch("chain") if e.payload.get("role") == "tool"]
    assert "update_plan" not in json.loads(receipt["content"])["output"], "Keep the inspection reusable across questions"


def test_only_one_visible_read_in_the_latest_batch_carries_plan_roles():
    from workbench.agent.prefetch_design import project_inspected_plan

    user = {"role": "user", "content": "Estimate ATT for both health and income."}
    batch = {"role": "assistant", "tool_calls": [{"id": name, "function": {"name": name}}
                                                 for name in (SCHEMA, CONTRACT)]}
    view = {"data_schema": {"available": True, "columns": [{"name": "health"}]},
            "inspected_address": {"target": {"run_id": "cohort", "node_ref": "stage:sample"}}, "next_actions": ["update_plan"]}
    reply = {"role": "tool", "tool_call_id": SCHEMA, "content": json.dumps({"ok": True, "output": view})}
    other = dict(reply, tool_call_id=CONTRACT, content='{"egress_withheld":true}')
    offered = {SCHEMA, CONTRACT, "update_plan"}
    history = [user, batch, reply, other]
    projected = project_inspected_plan(history, offered)
    assert projected[-1] == other
    assert json.loads(projected[-2]["content"])["output"]["update_plan"]["bind_in"] == "completion.targets"
    assert "completion.source" not in projected[-2]["content"], "Do not choose a source across competing reads"
    single = dict(batch, tool_calls=[batch["tool_calls"][0]])
    for run in ("cohort", "other"):
        source = {"run_id": run, "node_ref": "stage:sample", "artifact_id": "panel"}
        prefetch = {"role": "system", "name": "workbench_data_prefetch", "content": facts_message({"source": source}, "Prefetched.")}
        visible = project_inspected_plan([user, prefetch, single, reply], offered)
        hint = json.loads(visible[-1]["content"])["output"]["update_plan"]
        assert ("completion.source" in hint) == (run != "cohort"), "Only reuse a profile for the exact inspected stage"
        assert ("copy_source_from" in hint) == (run == "cohort")
        assert "panel" not in str(hint)
    assert project_inspected_plan(history, offered - {"update_plan"}) == history
    assert project_inspected_plan(history, offered - {SCHEMA}) == history
    prior = {"role": "assistant", "tool_calls": [{"id": "save", "function": {"name": "update_plan"}}]}
    for boundary in (prior, dict(user, name="check"), dict(user, content="Describe the sample.")):
        separated = [user, boundary, *history[1:]]
        assert project_inspected_plan(separated, offered) == separated


@pytest.mark.parametrize("capability", ["treatment_effect", "treatment_effects.estimate"])
def test_selected_capability_keeps_the_inspected_plan_address(tmp_path, monkeypatch, capability):
    from tests.test_agent_plan_preflight import _execute_tool
    from tests.test_progressive_disclosure import replies
    from tests.test_v192_agent_chain_two_period import design_fixture
    from workbench.research_actions import inspection_actions

    frame = pd.DataFrame({"arm": [0, 1, 1, 0], "balance": [7., 3., 8., 5.], "age": [30, 35, 37, 32]})
    case = design_fixture(tmp_path, monkeypatch, frame)
    args = dict(run_id=case.run_id, node_id="stage:source", active_head_run_id=case.run_id)
    query = dict(args, operation_id="operation.multi_step", research_capability=capability, include_data_schema=True)
    sent = []

    def respond(bodies):
        sent.append(bodies[-1])
        if len(sent) == 1:
            return {"tool_calls": [{"index": 0, "id": "inspect", "type": "function",
                    "function": {"name": CONTRACT, "arguments": json.dumps(query)}}]}, "tool_calls"
        return {"content": "Checked."}, "stop"

    monkeypatch.setenv("WORKBENCH_AGENT_PROGRESSIVE", "1")
    repo, _, ask = setup(case.project_root, monkeypatch, respond=respond)
    question = "请先检查能否估计 ATT。"
    ask(question)
    first, inspected = sent
    output = replies(inspected)[-1]["output"]
    assert "update_plan" in output["next_actions"], "Preserve the plan path after selecting a specific capability"
    hint = output["update_plan"]
    assert hint["bind_in"] == "completion.target" and hint["requested_estimands"] == ["ATT"]
    assert hint["completion.source"] == {"run_id": args["run_id"], "artifact_id": args["node_id"]}
    assert "arm" not in str(hint) and len(json.dumps(hint)) <= 512
    assert first["tools"] == inspected["tools"]
    assert "update_plan" not in inspection_actions(CONTRACT, output, {"request_tool_names": [CONTRACT]})["next_actions"]
    receipt, = [e.payload for e in repo.get_branch("chain") if e.payload.get("role") == "tool"]
    assert "update_plan" not in json.loads(receipt["content"])["output"]
    case.repository.append("chain-session", "message", {"role": "user", "content": question})
    completion = {"scope": "question", "playbooks": [], "source": hint["completion.source"],
                  "target": {"estimand": hint["requested_estimands"][0], "treatment": "arm", "outcome": "balance"}}
    plan = _execute_tool(case, "update_plan", {"question": question, "completion": completion, "steps": [
        {"step_id": "study", "title": "Estimate", "operation_ids": ["treatment_effects.estimate"]}]})
    assert plan.ok and plan.output["saved"], plan
    assert "omit plan_step_id" in plan.output["update_hint"], "Explain how to submit new work after saving a plan"
    assert plan.output["plan"]["completion"]["source"]["artifact_id"] == case.artifact_id


@pytest.mark.parametrize("share_rows", [False, True])
def test_first_binding_explains_user_only_rows_under_the_current_provider_policy(panel_seed, monkeypatch, share_rows):
    from tests.test_egress import REMOTE
    from workbench.artifacts import write_json
    from workbench.egress import REMOTE_DEFAULT_ALLOW

    provider, run = panel_seed
    index = run / "node_index.json"
    write_json(index, {**json.loads(index.read_text()), "stage:cleaned": {"node_hash": "b" * 64}})
    if share_rows:
        save_policy(provider.project_root, EgressPolicy(providers={REMOTE.provider_id: REMOTE_DEFAULT_ALLOW | {"rows"}}))
    monkeypatch.setenv("WORKBENCH_AGENT_PROGRESSIVE", "1")
    _, _, send = chain(panel_seed, monkeypatch)
    body = send("Estimate the effect of dose on the outcome.")
    address, = [json.loads(m["content"]) for m in body["messages"] if m.get("name") == "workbench_source_address"]
    assert "show_dataset_rows" in offered(body)
    assert ("show_dataset_rows" in address.get("row_access", "")) is not share_rows, (
        "Explain user-only displays before binding and keep the user's local viewer available")


def test_missing_scope_or_invalid_operation_never_opens_data(tmp_path, monkeypatch):
    root, args, _ = selected(tmp_path)
    _, registry, _ = setup(root, monkeypatch)
    reads = []
    monkeypatch.setattr(datasets, "resolve_data_column_cast_source", lambda *a, **kw: reads.append(1))
    grab = dict(request(args), include_data_schema=True)
    denied = read(registry, CONTRACT, grab, scope=[CONTRACT])
    assert not denied.ok and SCHEMA in str(denied.error_details)
    assert not read(registry, CONTRACT, dict(grab, operation_id="unregistered")).ok
    assert not read(registry, CONTRACT, dict(grab, run_id="unrelated")).ok
    assert not reads


def test_snapshot_projects_the_validated_node_without_an_extra_graph_read(tmp_path, monkeypatch):
    from workbench.graph_store import GraphStore, graph_to_json

    root, args, provider = selected(tmp_path)
    original = GraphStore.read
    run, node_id = args["run_id"], args["node_id"]
    expected = graph_to_json(GraphStore(root / "runs").read(run))["nodes"][node_id]
    opened = []

    def observe(store, name):
        opened.append(name)
        return original(store, name)

    monkeypatch.setattr(GraphStore, "read", observe)
    canonical, node, _ = provider._read_node_snapshot(InspectNodeContextRequest("inspect", run, node_id, run))
    assert canonical["op_node_id"] == node_id and node == expected
    assert opened == [run, run], "Use one owner snapshot per fingerprint check and return the final validated node"


def test_registered_chain_checks_current_project_rules_before_joint_read(panel_seed, monkeypatch):
    from workbench.agent.permissions import PermissionClass, Rule, Rules

    _, run = panel_seed
    orch, core, _ = chain(panel_seed, monkeypatch)
    orch.permission_rules = Rules(deny=(Rule(PermissionClass.READ, SCHEMA),))
    args = request(dict(run_id=run.name, node_id="stage:cleaned", active_head_run_id=run.name))
    denied = asyncio.run(core.tool_runtime.execute({
        "tool_id": CONTRACT, "tool_call_id": "read", "arguments": dict(args, include_data_schema=True)},
        session_id="session", metadata={"request_tool_names": [CONTRACT, SCHEMA]}))
    assert not denied.ok and SCHEMA in str(denied.error_details)


def test_single_and_joint_reads_recheck_current_rights_before_loading_any_node(tmp_path, monkeypatch):
    from tests.test_research_intents import data, design_fixture
    from workbench.agent.permission_config import MISSING_PERMISSIONS_REVISION, save_project_permission_settings
    from workbench.agent.permissions import PermissionClass, Rule, Rules

    case = design_fixture(tmp_path, monkeypatch, data())
    session, core = case.orchestrator._chain("chain-a")
    args = dict(run_id=case.run_id, node_id="stage:source", active_head_run_id=case.run_id)
    provider = case.orchestrator.context_provider
    opened = []
    original = provider._read_node_snapshot

    def observe(address):
        opened.append(address.op_node_id)
        return original(address)

    monkeypatch.setattr(provider, "_read_node_snapshot", observe)

    def invoke(tool, params):
        call = {"tool_call_id": "read", "tool_id": tool, "arguments": params}
        return asyncio.run(core.tool_runtime.execute(call, session_id=session,
            metadata={"request_tool_names": [SCHEMA, CONTRACT, "inspect_node_context"]}))

    case.orchestrator.permission_rules = Rules(deny=(Rule(PermissionClass.READ, "inspect_node_context"),))
    save_project_permission_settings(case.project_root, expected_revision=MISSING_PERMISSIONS_REVISION,
                                     payload={"deny": [{"class": "read", "operation_id": SCHEMA}]})
    for tool, params in ((SCHEMA, args), ("inspect_node_context", args),
                         (CONTRACT, dict(request(args), include_data_schema=True))):
        reply = invoke(tool, params)
        assert not reply.ok and not opened, "Apply the live project rule and the original grant before reading a node"
    assert invoke(CONTRACT, request(args)).ok and opened == ["stage:source"]


def test_joint_read_respects_original_schema_budget(tmp_path, monkeypatch):
    from workbench.agent.context_tools_support import tool_specs

    root, args, _ = selected(tmp_path)
    monkeypatch.setattr(tool_specs, "DATA_SCHEMA_BUDGET", 64)
    _, registry, _ = setup(root, monkeypatch)
    result = read(registry, CONTRACT, dict(request(args), include_data_schema=True))
    assert result.ok and result.output["data_schema"]["available"] is False
    assert "balance" not in str(result.output["data_schema"])
    assert set(result.output["contract"]["step_vocabulary"]["step_operations"]) == set(STEPS)


def preparation(root, args, monkeypatch):
    requests = []

    def respond(bodies):
        requests.append(bodies[-1])
        if len(bodies) == 1:
            return {"tool_calls": [{"index": 0, "id": "joint", "type": "function", "function": {
                "name": CONTRACT, "arguments": json.dumps(dict(request(args), include_data_schema=True))}}]}, "tool_calls"
        return {"content": "Checked."}, "stop"

    repo, _, ask = setup(root, monkeypatch, respond=respond)
    ask("查看所选数据结构和这两种操作的适用条件。")
    return repo, ask, requests


def receipt(body):
    msg, = [m for m in body["messages"] if m.get("tool_call_id") == "joint"]
    return json.loads(msg["content"])


def test_one_wire_read_returns_fields_and_contract_then_obeys_policy_changes(tmp_path, monkeypatch):
    root, args, _ = selected(tmp_path)
    _, ask, bodies = preparation(root, args, monkeypatch)
    assert len(bodies) == 2
    assert "include_data_schema" in offered(bodies[0])[CONTRACT]["parameters"]["properties"]
    packet = receipt(bodies[1])["output"]
    assert set(packet["contract"]["step_vocabulary"]["step_operations"]) == set(STEPS)
    assert [c["name"] for c in expand_column_table(packet["data_schema"])["columns"]] == [
        "arm", "balance", "fixed", "stratum"]
    assert "hidden value" not in str(bodies)
    save_policy(root, EgressPolicy(providers={"nvidia": frozenset({"workbench_state"})}))
    withheld = receipt(ask("Resume."))
    assert withheld["egress_withheld"] and "balance" not in str(withheld)


def test_historical_read_keeps_joint_constraints_and_requires_both_tools_for_recall(tmp_path, monkeypatch):
    from workbench.agent.request_details import resolve_references
    from workbench.agent.tools import ToolVisibleError

    root, args, _ = selected(tmp_path)
    repo, ask, bodies = preparation(root, args, monkeypatch)
    first = receipt(bodies[-1])
    later = receipt(ask("Which fields are compatible?"))
    assert "result_ref" in later and len(json.dumps(later)) < len(json.dumps(first))
    view = later["output"]
    assert "data_schema" in view, "Keep the actual column types and stored variation beside the method contract"
    columns = expand_column_table(view["data_schema"])["columns"]
    assert [c.get("distinct_non_null") for c in columns] == [2, None, 1, None]
    assert set(view["contract"]["step_vocabulary"]["step_operations"]) == set(STEPS)
    ref = later["result_ref"]
    with pytest.raises(ToolVisibleError):
        resolve_references(repo, "chain", [ref], {CONTRACT})
    original = resolve_references(repo, "chain", [ref], {CONTRACT, SCHEMA})
    assert json.loads(original[ref]["content"])["output"]["data_schema"] == first["output"]["data_schema"]


@pytest.mark.parametrize("sensitive", ["sensitive", "restricted"])
def test_joint_metadata_goes_through_the_column_redactor(tmp_path, monkeypatch, sensitive):
    root, args, _ = selected(tmp_path)
    save_policy(root, EgressPolicy(columns={"arm": sensitive}))
    _, _, bodies = preparation(root, args, monkeypatch)
    columns = expand_column_table(receipt(bodies[1])["output"]["data_schema"])["columns"]
    arm = next(c for c in columns if c["name"] == "arm")
    assert arm.get("distinct_non_null") != 2, "Do not restore a protected count in a joint contract"


def test_field_check_reuses_the_original_joint_schema_only_while_authorized(tmp_path, monkeypatch):
    from workbench.agent.completion import _Products
    from workbench.agent.permission_config import MISSING_PERMISSIONS_REVISION, save_project_permission_settings
    from workbench.agent.prefetch_field_evidence import field_delivery
    from workbench.agent.tool_receipts import persist

    root, args, _ = selected(tmp_path)
    repo, registry, _ = setup(root, monkeypatch)

    def original(name, arguments):
        call = dict(tool_call_id="read", tool_id=name, arguments=arguments)
        result = read(registry, name, arguments)
        assert result.ok
        identity = dict(session_id="chain", command_id="ask", provider_step=1, tool_call_id="read",
                        tool_call=call, invocation_id=name)
        intent = repo.append_once("chain", "tool_intent", identity, key=name, stage="tool_intent")
        payload = json.loads(json.dumps(result.to_payload(), allow_nan=False))
        return [intent, persist(repo, **identity, payload=payload)]

    def verify(entries, field="stratum"):
        return field_delivery(root, f"Is {field} numerical or categorical?", entries, _Products(root))

    standalone = original(SCHEMA, args)
    joint = original(CONTRACT, dict(request(args), include_data_schema=True))
    separate = verify(standalone)["evidence"]
    assert separate["classification"] == "categorical"
    expected = dict(separate, entry_id=joint[1].entry_id)
    assert verify(joint)["evidence"] == expected, "Bind the same registered schema without a second tool call"
    assert verify(joint, "arm")["missing"], "Two stored codes alone do not determine the measurement level"
    save_policy(root, EgressPolicy(providers={"remote": frozenset({"metadata", "schema"})}))
    assert verify(joint)["missing"] and verify(standalone)["evidence"] == separate
    save_policy(root, EgressPolicy())
    save_project_permission_settings(root, expected_revision=MISSING_PERMISSIONS_REVISION,
                                     payload={"deny": [{"class": "read", "operation_id": CONTRACT}]})
    assert verify(joint)["missing"] and verify(standalone)["evidence"] == separate

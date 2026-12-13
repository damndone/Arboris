"""The next permitted step comes from the local receipt without exposing evidence to MCP."""

import pytest

from tests.test_agent_initial_plan_facts import panel_seed
from tests.test_manual_operations import _confirm, client
from tests.test_research_intents import DID, data, design_fixture, target
from workbench.agent.operation_outcome import outcome_text
from workbench.agent.operations import OperationRecordStore
from workbench.egress import egress_project, guard_outgoing_messages
from workbench.mcp_client import connect
from workbench.services import manual_operations


def test_status_is_local_and_does_not_rebuild_workflow_results(tmp_path, monkeypatch, client):
    case = design_fixture(tmp_path, monkeypatch, data())
    root = str(case.project_root)
    with connect(root, case.run_id, "stage:source", case.artifact_id) as mcp:
        catalog = client.get("/research/intents").json()["intents"]
        public = {item["name"]: item["inputSchema"] for item in mcp.list_tools()}
        for item in catalog:
            schema = public["arboris_preview_" + item["id"]]
            assert schema == item["schema"] and schema["description"], "Publish the declared checks before binding"
            assert "deposits" not in str(schema)
        draft = mcp.call_tool("arboris_preview_" + DID["design"], DID, next_actions=True)["structuredContent"]
        assert draft["next_actions"] == ["review_in_workbench"]
        assert mcp.call_tool("arboris_status", {"request_id": "foreign"}, next_actions=True)["isError"]
        ref = {"request_id": draft["request_id"]}
        review = client.get("/research/preview", params=dict(ref, project_root=root)).json()
        assert review["next_actions"] == draft["next_actions"]
        done = _confirm(client, root, review).json()
        assert done["status"] == "completed" and done["research"]["results"]
        status = mcp.call_tool("arboris_status", ref, next_actions=True)["structuredContent"]
        assert set(status) == {"status", "request_id", "steps", "next_actions"}
        assert status["next_actions"] == done["next_actions"] == ["inspect_evidence_in_workbench"]
        assert all(set(s) == {"step_id", "operation_id"} for s in status["steps"])

    record = OperationRecordStore(case.project_root / "workbench", create=False).get(done["operation_record_id"])
    steps = case.orchestrator.context_provider.executed_workflow_results(record)
    content = outcome_text({"status": record.status, "operation_id": record.operation_id, "results": steps})
    messages = [{"role": "system", "name": "workbench_operation_result", "content": content}]
    with egress_project(case.project_root):
        sent = guard_outgoing_messages(messages, base_url="https://remote.example/v1")[0]["content"]
    assert "Difference in differences" in sent
    assert status["next_actions"][0] in sent, "Keep actions inside the research receipt sent after confirmation"

    def unexpected_read(*args, **kwargs):
        raise AssertionError("A status lookup must not open the graph or recompute a result projection")

    monkeypatch.setattr(manual_operations, "_result", unexpected_read)
    light = manual_operations.research_status(root, ref["request_id"])
    assert light["status"] == "completed" and light["steps"] == status["steps"]
    assert light["target"]["artifact_id"] == target(case)["artifact_id"]
    assert set(light) == {"target", "request_id", "status", "steps"}


def test_schema_decisions_use_only_visible_profiles_and_keep_joint_read_equivalent(tmp_path, monkeypatch):
    from tests.test_progressive_disclosure import exchange, replies
    from tests.test_research_preparation import CONTRACT, SCHEMA, request, selected
    from workbench.egress import EgressPolicy, save_policy
    from workbench.research_intents import catalog

    for label in ("single", "joint", "restricted"):
        root, args, _ = selected(tmp_path / label)
        if label == "restricted":
            save_policy(root, EgressPolicy(columns={"arm": "restricted"}))
        call = (CONTRACT, dict(request(args), include_data_schema=True)) if label == "joint" else (SCHEMA, args)
        sent = exchange(root, monkeypatch, [call])[0]
        assert len(sent) == 2
        output = replies(sent[1])[0]["output"]
        if label == "restricted":
            hidden = next(c for c in output["data_schema"]["columns"] if c["name"] == "arm")
            assert "binding_facts" not in output and hidden["values_withheld"] and "distinct_non_null" not in hidden
            continue
        checks = {item["id"]: item["schema"]["description"] for item in catalog()}
        assert output["design_checks"] == checks
        facts = output["binding_facts"]
        assert facts["two_observed_levels"] == ["arm"] and facts["at_most_one_level"] == ["fixed"]
        assert facts["descriptive_only"] == [DID["design"]]
        assert "0/1" in checks["compare_binary_specs"] and "balance" not in str(facts)
        assert "ready" not in facts and "hidden value" not in str(sent)


def test_discovery_intersects_current_reads_and_required_steps_without_granting_optional_fits(tmp_path, monkeypatch):
    import asyncio
    from tests.test_research_preparation import CONTRACT, SCHEMA
    from workbench.agent.permission_config import MISSING_PERMISSIONS_REVISION, save_project_permission_settings
    from workbench.agent.permissions import PermissionClass, Rule, Rules

    case = design_fixture(tmp_path, monkeypatch, data(1))
    session, core = case.orchestrator._chain("chain-a")
    case.orchestrator.permission_rules = Rules(deny=(Rule(PermissionClass.HIGH, "model.genesis"),))
    save_project_permission_settings(case.project_root, expected_revision=MISSING_PERMISSIONS_REVISION,
        payload={"deny": [{"class": "read", "operation_id": CONTRACT}, {"class": "analyze", "operation_id": "test.t_tests"}]})
    call = {"tool_call_id": "inspect", "tool_id": SCHEMA, "arguments": {
            "run_id": case.run_id, "node_id": "stage:source", "active_head_run_id": case.run_id}}
    scope = {"request_tool_names": [SCHEMA, CONTRACT, "run_operation"], "discovery": True}
    def inspect(**extra):
        result = asyncio.run(core.tool_runtime.execute(call, session_id=session, metadata={**scope, **extra}))
        assert result.ok
        return result.output
    result = inspect()
    assert CONTRACT not in result["next_actions"], "Filter all follow-up reads with the current project grants"
    assert "compare_means" not in result["design_checks"] and "compare_binary_specs" not in result["design_checks"]
    assert DID["design"] in result["design_checks"], "Recheck optional steps once the sample is bound"
    limited = inspect(allowed_operations=[])
    assert "run_operation" not in limited.get("next_actions", []) and "design_checks" not in limited


def test_named_design_rechecks_project_permission_before_binding(tmp_path, monkeypatch):
    from tests.test_agent_plan_preflight import _execute_tool
    from workbench.agent.permission_config import MISSING_PERMISSIONS_REVISION, save_project_permission_settings

    case = design_fixture(tmp_path, monkeypatch, data())
    case.orchestrator.tool_registry("chain-a")
    save_project_permission_settings(case.project_root, expected_revision=MISSING_PERMISSIONS_REVISION,
        payload={"deny": [{"class": "analyze", "operation_id": "test.t_tests"}]})
    args = {"source": {"run_id": case.run_id, "node_ref": "stage:source"},
            "intent": {"design": "compare_means", "group": "city", "outcome": "deposits"}}
    result = _execute_tool(case, "run_operation", args)
    assert not result.ok and "Project permission required" in str(result), "Check mandatory steps before binding"


def test_only_completed_records_offer_evidence():
    from workbench.research_actions import next_actions

    for status in ("cancelled", "stale", "rejected", "failed", "aborted", "refused"):
        assert next_actions(status) == ["inspect_failure_in_workbench"]
    for status in ("submitted", "pending", "running", "recovering", "unknown"):
        assert not next_actions(status)
    assert next_actions("completed") == ["inspect_evidence_in_workbench"]


def test_catalog_lists_the_followup_read_only_when_available_and_permitted():
    from workbench.agent.permissions import PermissionClass, Rule, Rules
    from workbench.research_actions import inspection_actions

    tool = "inspect_operation_contract"
    view = {"contract": {"step_vocabulary": {"step_index": ["a"], "how_to_get_specs": "Read fields"}}}
    denied = Rules(deny=(Rule(PermissionClass.READ, tool),))
    for offered, policies, expect in [([tool], (), True), ([], (), False), ([tool], (denied,), False)]:
        actions = inspection_actions(tool, view, {"request_tool_names": offered, "read_policies": policies})
        assert (tool in actions.get("next_actions", [])) == expect, "Keep the permitted path from index to fields"


def test_family_lookups_keep_the_capability_and_direct_step_distinct(tmp_path, monkeypatch):
    from jsonschema import Draft202012Validator
    from tests.test_progressive_disclosure import exchange, replies
    from tests.test_research_preparation import CONTRACT, request, selected
    from workbench.agent.permissions import PermissionClass, Rule, Rules
    from workbench.research_actions import inspection_actions
    from workbench.research_intents import compile_intent
    from workbench.research_orchestration import COMPOSE_SCHEMA, operation_for

    root, args, _ = selected(tmp_path)
    capability = "model.logit"
    step = operation_for(capability)
    specific = dict(args, operation_id="operation.multi_step", research_capability=capability)
    mixed = dict(request(args), step_operation_ids=["data.recode", capability])
    _, single, corrected = exchange(root, monkeypatch, [(CONTRACT, specific)], [(CONTRACT, mixed)])[0]
    assert replies(single)[-1]["output"]["compose"]["step_operation_id"] == step, (
        "Show the direct step ID beside its capability before the model builds a workflow")
    selected_view = replies(single)[-1]["output"]
    template = selected_view["compose"]["intent_template"]
    Draft202012Validator(COMPOSE_SCHEMA).validate(template)
    goal, = template["goals"]
    assert goal == {"capability": capability, "bindings": {}}, "Leave choices empty in a single-goal template"
    binding = Draft202012Validator(selected_view["research_capability"]["schema"])
    assert not binding.is_valid(goal["bindings"])
    goal["bindings"] = {"outcome": "arm", "predictors": ["balance"]}
    binding.validate(goal["bindings"])
    frame = data().assign(arm=lambda x: x.city.eq("A").astype(int), balance=lambda x: x.deposits)
    compiled, research, _ = compile_intent(template, selected_view["inspected_address"]["target"], frame)
    assert [s["operation_id"] for s in compiled] == [step] and research["intent"] == template
    output = replies(corrected)[-1]["output"]
    assert output["contract"]["step_vocabulary"]["unknown_step_operation_ids"] == [capability]
    roles = output["compose"]["goal_bindings"]
    assert "spec.source" in output["compose"]["use"] and "from:[" in output["compose"]["use"]
    assert roles[capability]["step_operation_id"] == step and roles["data.recode"]["produces_dataset"]
    assert roles[capability]["required"] == replies(single)[-1]["output"]["research_capability"]["schema"]["required"]
    deny = Rules(deny=(Rule(PermissionClass.HIGH, step),))
    scope = {"request_tool_names": [CONTRACT, "run_operation"], "read_policies": (deny,)}
    assert "compose" not in inspection_actions(CONTRACT, selected_view, scope)
    assert "compose" not in inspection_actions(CONTRACT, output, scope)
    assert "intent_template" not in output["compose"], "A list of choices is not an ordered design"
    scope["read_policies"] = ()
    output["contract"]["step_vocabulary"]["unknown_step_operation_ids"].append("nonexistent")
    assert "compose" not in inspection_actions(CONTRACT, output, scope)


def test_parallel_schema_and_steps_offer_the_composer_from_the_binding_contract(tmp_path, monkeypatch):
    from tests.test_progressive_disclosure import exchange, replies
    from tests.test_research_preparation import CONTRACT, SCHEMA, request, selected, STEPS
    from workbench.research_orchestration import capability_page
    from workbench.research_actions import inspection_actions

    root, args, _ = selected(tmp_path)
    first, second = exchange(root, monkeypatch, [(SCHEMA, args), (CONTRACT, request(args))])[0]
    schema, contract = (reply["output"] for reply in replies(second))
    assert schema["binding_facts"]["two_observed_levels"] == ["arm"]
    assert contract["next_actions"][0] == "run_operation"
    hint = contract["compose"]
    assert hint["design"] == "compose" and set(hint["goal_bindings"]) == set(STEPS)
    for name, roles in hint["goal_bindings"].items():
        item, = capability_page(capability=name)["items"]
        assert roles["required"] == item["schema"]["required"]
        assert set(roles["required"] + roles["optional"]) == set(item["schema"]["properties"])
        assert bool(roles.get("consumes_frame")) == item["requirements"]["consumes_frame"]
        assert roles.get("produces_dataset") == item["requirements"].get("produces_dataset")
    scope = {"request_tool_names": ["run_operation", SCHEMA, CONTRACT], "allowed_operations": []}
    assert "compose" not in inspection_actions(CONTRACT, contract, scope)
    assert first["messages"][0] == second["messages"][0]


@pytest.mark.parametrize("capability", [True, False])
def test_declared_input_limits_reach_the_model_on_joint_reads(tmp_path, monkeypatch, capability):
    import pandas as pd
    from tests.test_progressive_disclosure import exchange, replies
    from tests.test_research_preparation import CONTRACT, source
    from workbench.egress import EgressPolicy, REMOTE_DEFAULT_ALLOW, save_policy

    name = "test.causal_direction"
    args = {"operation_id": "operation.multi_step", "research_capability": name} if capability else {"operation_id": name}
    frame = pd.DataFrame({"flag": [0, 1] * 20, "reading": range(40)})
    for permitted in (True, False):
        root, run, _ = source(tmp_path / str(permitted), frame)
        call = (CONTRACT, dict(args, run_id=run, node_id="stage:source", active_head_run_id=run, include_data_schema=True))
        if not permitted:
            save_policy(root, EgressPolicy(providers={"nvidia": REMOTE_DEFAULT_ALLOW - {"aggregate"}}))
        first, second = exchange(root, monkeypatch, [call])[0]
        output = replies(second)[0]["output"]
        limits = output.get("binding_facts", {}).get("unmet_on_source")
        if permitted:
            assert limits == {name: {"min_columns": 2, "min_distinct": 3}}, "Name the unmet method condition before submission"
        else:
            assert not limits, "Do not derive conditions from withheld counts"
        assert first["messages"][0] == second["messages"][0] and "unmet_on_source" not in str(second["tools"])


def test_wide_schema_keeps_visible_limits_without_promoting_unknown_counts(tmp_path, monkeypatch):
    import json
    import pandas as pd

    from tests.test_progressive_disclosure import exchange, replies
    from tests.test_research_preparation import SCHEMA, source
    from workbench.egress import EgressPolicy, save_policy
    from workbench.research_actions import BINDING_FACTS_BUDGET

    for kind in ("complete", "mixed", "restricted"):
        frame = pd.DataFrame({f"observation_flag_{i}": [0, 0, 1] for i in range(48)})
        frame["fixed"] = [7] * 3
        if kind == "mixed":
            frame["unclassified"] = [2, 3, 4]
        root, run, _ = source(tmp_path / kind, frame)
        if kind == "restricted":
            save_policy(root, EgressPolicy(columns={"fixed": "restricted"}))
        args = dict(run_id=run, node_id="stage:source", active_head_run_id=run)
        first, second = exchange(root, monkeypatch, [(SCHEMA, args)])[0]
        result = replies(second)[0]["output"]
        if kind == "restricted":
            assert "binding_facts" not in result, "Recheck current egress before summarizing any counts"
            continue
        facts = result.get("binding_facts")
        assert facts, "Summarize level counts instead of dropping the entire wide-table decision"
        assert len(json.dumps({"binding_facts": facts}).encode()) <= BINDING_FACTS_BUDGET
        assert facts["level_counts"] == {"at_most_one": 1, "two": 48, "unspecified": int(kind == "mixed")}
        assert ("No column" in facts["scope"]) == (kind == "complete")
        assert first["tools"] == second["tools"] and "binding_facts" not in str(first["tools"])


def test_schema_counts_follow_current_aggregate_permission_on_every_send(tmp_path, monkeypatch):
    import json
    from tests.test_progressive_disclosure import exchange, replies
    from tests.test_research_preparation import CONTRACT, SCHEMA, request, selected
    from workbench.egress import EgressPolicy, REMOTE_DEFAULT_ALLOW, save_policy

    root, args, _ = selected(tmp_path)
    calls = [(SCHEMA, args), (CONTRACT, dict(request(args), include_data_schema=True))]
    sent, _, ask, _ = exchange(root, monkeypatch, calls)
    assert all("distinct_non_null" in str(reply) for reply in replies(sent[1]))
    save_policy(root, EgressPolicy(providers={"nvidia": REMOTE_DEFAULT_ALLOW - {"aggregate"}}))
    ask("Review the columns again.")
    historical = replies(sent[-1])
    assert len(historical) == 2
    for reply in historical:
        assert "distinct_non_null" not in json.dumps(reply), "Remove level counts before compacting earlier reads"
        assert "binding_facts" not in str(reply) and "arm" in str(reply)


@pytest.mark.parametrize("case", ["many", "binary", "unknown", "protected", "no_aggregates"])
def test_first_request_distinguishes_source_levels_from_complete_pairs(panel_seed, monkeypatch, case):
    import json
    from tests.test_v192_agent_prefetch import chain, initial_packets
    from workbench.artifacts import sha256_file, write_json
    from workbench.egress import EgressPolicy, REMOTE_DEFAULT_ALLOW, save_policy

    provider, run = panel_seed
    index = run / "node_index.json"
    write_json(index, {**json.loads(index.read_text()), "stage:cleaned": {"node_hash": "c" * 64}})
    profile = run / "staged" / "data_profile.json"
    doc = json.loads(profile.read_bytes())
    for item in doc["columns"].values():
        if case != "unknown":
            item["unique_count"] = 2 if case == "binary" else 7
    write_json(profile, doc)
    artifacts = run / "artifacts_index.json"
    inventory = json.loads(artifacts.read_bytes())
    entry, = [item for item in inventory["artifacts"] if item["artifact_id"] == "data_profile"]
    entry["sha256"] = sha256_file(profile)
    write_json(artifacts, inventory)
    if case == "protected":
        save_policy(provider.project_root, EgressPolicy(columns={"site": "restricted"}))
    elif case == "no_aggregates":
        save_policy(provider.project_root, EgressPolicy(providers={"remote": REMOTE_DEFAULT_ALLOW - {"aggregate"}}))
    monkeypatch.setenv("WORKBENCH_AGENT_PROGRESSIVE", "1")
    _, _, send = chain(panel_seed, monkeypatch)
    body = send("Calculate the difference in means between the selected groups.")
    assert initial_packets(body)
    if case in {"unknown", "protected", "no_aggregates"}:
        assert "level_scope" not in str(body), "Never infer a group restriction from incomplete or withheld metadata"
        return
    address, = [json.loads(m["content"]) for m in body["messages"] if m.get("name") == "workbench_source_address"]
    hint = address.get("level_scope", "")
    if case == "binary":
        assert "three" in hint and "causal direction" in hint
    else:
        assert "two" in hint and "complete" in hint and "subset" in hint, "Explain the binding before the first proposal"
    assert "level_scope" not in str(body["tools"]) and len(hint.encode()) < 256

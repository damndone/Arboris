"""First planning decisions should see the scientific facts and the contract they requested.

Declared dictionary metadata is bounded, registered and governed on each send."""
import asyncio
import json
import pytest
from tests.test_v192_agent_request_projection import append_result, setup
from tests.test_v192_agent_prefetch import QUESTION, chain, initial_packets, panel_seed
from tests.test_egress import REMOTE
from workbench.egress import EgressPolicy, save_policy
from tests.test_agent_initial_plan_facts import RUN_ID
from tests.test_v192_agent_prefetch import track_source_reads
from workbench.agent.initial_plan_facts import prefetch_message
from workbench.artifacts import register_artifact, write_json


@pytest.mark.parametrize(("outcome_type", "is_served", "alternative"), [
    ("binary", False, "logit"), ("count", False, "poisson"), ("continuous", True, None),
])
def test_seed_compatibility_before_inspecting_estimates(panel_seed, monkeypatch, outcome_type, is_served, alternative):
    from workbench.egress import EgressPolicy, save_policy
    provider, run = panel_seed
    path = run / "run_manifest.json"
    manifest = json.loads(path.read_text())
    manifest["model_routing"].update(current_y="outcome", data_detected_y_type=outcome_type)
    path.write_text(json.dumps(manifest))
    _, _, send = chain(panel_seed, monkeypatch)
    facts, = initial_packets(send(QUESTION))
    assert facts["design"]["seed_family_serves_outcome"] is is_served
    if alternative:
        assert alternative in facts["design"]["families_serving_outcome_type"]
    else:
        assert "families_serving_outcome_type" not in facts["design"]
    save_policy(provider.project_root, EgressPolicy(columns={"outcome": "restricted"}))
    guarded, = initial_packets(send("Continue."))
    assert "seed_family_serves_outcome" not in guarded["design"]
    assert "families_serving_outcome_type" not in guarded["design"]


@pytest.mark.parametrize("contract", [
    {"op_type": "operation.multi_step", "step_vocabulary": {
        "unknown_step_operation_ids": ["unsupported.operation"], "step_operations": {}}},
    {"op_type": "operation.multi_step", "step_vocabulary": {"step_operations": {
        "test.example": {"required": ["outcome"], "optional": ["weight"],
                         "fields": {"outcome": "Selected outcome", "weight": "Optional weight"}}}}},
    {"op_type": "ols", "family_switch_requirements": {"example": {
        "required_fields": ["x"], "not_writable_fields": ["x"], "takes_model_options": False}},
     "family_switch_guidance": "Use the target family's registered fields."},
])
def test_contract_inspection_delivers_the_requested_rules(tmp_path, monkeypatch, contract):
    repo, _, ask = setup(tmp_path, monkeypatch)
    append_result(repo, "chain", "inspect_operation_contract", "contract",
                  {"contract": {**contract, "unrelated": "unused " * 1800}})
    body = ask("Plan the analysis.")
    message = next(m for m in body["messages"] if m.get("tool_call_id") == "contract")
    receipt = json.loads(message["content"])
    assert receipt["result_ref"]
    for key, value in contract.items():
        preview = receipt["output"]["contract"]
        if key == "family_switch_requirements":
            assert {family: group["requirements"] for group in preview["family_switch_rules"]
                    for family in group["families"]} == value
        else:
            assert preview[key] == value
    assert "unused " not in message["content"]


def test_summary_inspection_exposes_family_caution_before_another_lookup(tmp_path, monkeypatch):
    repo, _, ask = setup(tmp_path, monkeypatch)
    caution = {"check_id": "outcome.type_served", "status": "caution",
               "evidence": {"family": "example", "outcome_type": "count"}}
    append_result(repo, "chain", "inspect_result_summary", "fit", {"result_summary": {
        "run_status": {"safe_to_interpret": "partial"}, "checks": [caution],
        "model_identity": {"model_family": "example"}, "other": "unused " * 1800}})
    body = ask("Review the fit.")
    msg = next(m for m in body["messages"] if m.get("tool_call_id") == "fit")
    output = json.loads(msg["content"])["output"]["result_summary"]
    assert output["model_identity"] == {"model_family": "example"}
    assert output["checks"] == [caution]
    assert output["run_status"]["safe_to_interpret"] == "partial"


def test_row_inspection_publishes_integer_bounds_in_the_wire_schema(tmp_path, monkeypatch):
    _, _, ask = setup(tmp_path, monkeypatch)
    body = ask("Inspect a few rows.")
    schema = next(t["function"]["parameters"] for t in body["tools"]
                  if t["function"]["name"] == "show_dataset_rows")
    assert schema["properties"]["limit"]["type"] == "integer"
    assert schema["properties"]["offset"]["type"] == "integer"


def test_run_operation_wire_is_the_registered_schema(tmp_path, monkeypatch):
    from tests.test_v192_agent_request_projection import offered

    _, registry, ask = setup(tmp_path, monkeypatch)
    wire = offered(ask("Plan the next operation."))["run_operation"]["parameters"]
    from workbench.agent.toolsets import single_workflow_form

    assert wire == next(t["input_schema"] for t in single_workflow_form(registry.descriptors())
                        if t["tool_id"] == "run_operation")


@pytest.mark.parametrize("deny", [False, True])
def test_progressive_seed_reader_is_independent_of_deferred_artifact_readers(panel_seed, monkeypatch, deny):
    from tests.test_progressive_disclosure import SWITCH, attach_protocol
    from workbench.agent.permissions import PermissionClass, Rule, Rules

    monkeypatch.setenv(SWITCH, "1")
    orch, core, send = chain(panel_seed, monkeypatch)
    attach_protocol(core.repository, core.session_id)
    if deny:
        orch.permission_rules = Rules(deny=(Rule(PermissionClass.READ, "inspect_result_summary"),))
    body = send(QUESTION)
    offered = {t["function"]["name"] for t in body["tools"]}
    assert "inspect_result_summary" in offered and "inspect_operation_artifact" not in offered
    facts, = initial_packets(body)
    if deny:
        assert "seed_summary_read" not in facts
    else:
        assert facts["seed_summary_read"]["arguments"]["node_id"] == facts["model"]["node_ref"]
    prefetch = next(m for m in body["messages"] if m.get("name") == "workbench_data_prefetch")
    assert "inspect_completed_operations" not in prefetch["content"]


def test_seed_summary_address_reaches_the_registered_reader(panel_seed, monkeypatch):
    from workbench.artifacts import register_artifact, write_json

    _, run = panel_seed
    result = run / "model_results/ols_1.json"
    write_json(result, {"model_id": "ols_1", "model_type": "ols", "y_column": "outcome", "coefficients": {}})
    index_path = run / "artifacts_index.json"
    index = json.loads(index_path.read_bytes())
    index["artifacts"] = [row for row in index["artifacts"] if row["artifact_id"] != "ols_1"]
    write_json(index_path, index)
    register_artifact(run, "ols_1", result, "model_result", "estimation", ["cleaned_dataset"])
    orch, _, send = chain(panel_seed, monkeypatch)
    body = send(QUESTION)
    facts, = initial_packets(body)
    read = facts["seed_summary_read"]
    assert read["tool_id"] == "inspect_result_summary"
    assert read["arguments"] == {"run_id": facts["source"]["run_id"],
                                 "active_head_run_id": facts["source"]["run_id"],
                                 "node_id": facts["model"]["node_ref"]}
    reply = asyncio.run(orch.tool_registry("a").execute({**read, "tool_call_id": "check"}, session_id="session"))
    assert reply.ok and reply.output["node"]["id"] == facts["model"]["node_ref"]
    assert "result_summary" in reply.output
    note, = [json.loads(m["content"]) for m in body["messages"] if m.get("name") == "workbench_data_prefetch"]
    assert "operation_record_id and one of its artifact_ids" in note["guidance"]


@pytest.mark.parametrize("missing", ["inspect_result_summary", "inspect_operation_artifact", "inspect_completed_operations"])
def test_seed_read_help_rechecks_offered_tools(panel_seed, monkeypatch, missing):
    _, core, send = chain(panel_seed, monkeypatch)
    assert "seed_summary_read" in initial_packets(send(QUESTION))[0]
    core.attach_tools([t for t in core.tools if t["tool_id"] != missing], core.tool_runtime)
    assert "seed_summary_read" not in initial_packets(send("Continue."))[0]


def test_auto_draft_offers_no_seed_reader(panel_seed, monkeypatch):
    _, _, send = chain(panel_seed, monkeypatch, mode="auto")
    assert "seed_summary_read" not in initial_packets(send(QUESTION))[0]


def test_existing_ask_address_respects_tightened_metadata_policy(panel_seed, monkeypatch):
    provider, _ = panel_seed
    _, _, send = chain(panel_seed, monkeypatch)
    assert "seed_summary_read" in initial_packets(send(QUESTION))[0]
    save_policy(provider.project_root, EgressPolicy(providers={REMOTE.provider_id: frozenset({"schema"})}))
    assert all("seed_summary_read" not in item for item in initial_packets(send("Continue.")))


def dictionary(run, *, owner=RUN_ID):
    path = run / "diagnostic_summary.json"
    write_json(path, {"run_id": owner, "table_1": [{"private": "row"}], "labels": {
        "variable_labels": {"dose": "Income in thousands of dollars", "other": "FOREIGN", "quarter": "a" * 121},
        "value_labels": {"outcome": {"0": "Absent", "1": "Present"}, "site": {str(i): "site" for i in range(13)}},
    }})
    register_artifact(run, "diagnostic_summary", path, "metadata", "diagnostics", [])
    return path


def packet(orch, *, opted=True, question="How does the probability change?"):
    return prefetch_message(orch, "a", "session", question, config=REMOTE, declared_labels=opted)


def dictionary_fields(raw):
    return json.loads(raw)["context"]["observations"].get("declared_labels", {})


def test_dictionary_is_opt_in_registered_and_bounded(panel_seed, monkeypatch):
    _, run = panel_seed
    dictionary(run)
    orch, _, _ = chain(panel_seed, monkeypatch)
    reads = track_source_reads(run, monkeypatch)
    assert "variable_label" not in packet(orch, opted=False, question=QUESTION)
    assert reads["diagnostic_summary.json"] == 0
    raw = packet(orch)
    cols = dictionary_fields(raw)
    assert cols["dose"]["variable_label"] == "Income in thousands of dollars"
    assert cols["outcome"]["value_labels"] == {"0": "Absent", "1": "Present"}
    assert set(cols) == {"dose", "outcome"}
    assert "FOREIGN" not in raw and "table_1" not in raw
    assert reads["diagnostic_summary.json"] == 1
    assert reads["processed/cleaned_dataset.parquet"] == reads["model_results/ols_1.json"] == 0


@pytest.mark.parametrize("defect", ["wrong_run", "tampered", "duplicate", "wrong_type"])
def test_dictionary_requires_verified_identity(panel_seed, monkeypatch, defect):
    _, run = panel_seed
    path = dictionary(run, owner="other-run" if defect == "wrong_run" else RUN_ID)
    if defect == "tampered":
        path.write_bytes(path.read_bytes() + b" ")
    if defect in {"duplicate", "wrong_type"}:
        index = run / "artifacts_index.json"
        registry = json.loads(index.read_text())
        record = next(r for r in registry["artifacts"] if r["artifact_id"] == "diagnostic_summary")
        if defect == "duplicate":
            registry["artifacts"].append({**record, "artifact_id": "other"})
        else:
            record["artifact_type"] = "other"
        write_json(index, registry)
    orch, _, _ = chain(panel_seed, monkeypatch)
    raw = packet(orch)
    assert not dictionary_fields(raw)


def test_dictionary_follows_recipient_policy_at_read_and_replay(panel_seed, monkeypatch):
    provider, run = panel_seed
    dictionary(run)
    orch, core, send = chain(panel_seed, monkeypatch)
    monkeypatch.setattr(core, "first_turn_prefetch", lambda question: packet(orch, question=question))
    assert "Income in thousands" in json.dumps(send(QUESTION))
    save_policy(provider.project_root, EgressPolicy(columns={"dose": "restricted", "outcome": "sensitive"}))
    replay = send("Continue.")
    previous, = [m["content"] for m in replay["messages"] if m.get("name") == "workbench_data_prefetch"]
    assert dictionary_fields(previous)["dose"] == "[withheld: sensitive column]"
    assert "Income in thousands" not in previous and "Present" not in previous


def test_dictionary_follows_recipient_policy_on_first_read(panel_seed, monkeypatch):
    provider, run = panel_seed
    dictionary(run)
    orch, _, _ = chain(panel_seed, monkeypatch)
    save_policy(provider.project_root, EgressPolicy(columns={"dose": "restricted", "outcome": "sensitive"}))
    raw = packet(orch)
    assert "Income in thousands" not in raw and "Present" not in raw
    save_policy(provider.project_root, EgressPolicy(providers={REMOTE.provider_id: frozenset({"schema"})}))
    reads = track_source_reads(run, monkeypatch)
    assert packet(orch) is None
    assert reads["diagnostic_summary.json"] == 0

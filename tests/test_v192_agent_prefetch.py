"""First-turn evidence goes through the selected Chain and the real HTTP payload builder."""
import asyncio
import json
from collections import Counter
from importlib.util import find_spec
from pathlib import Path

import httpx
import pytest

from tests.test_agent_initial_plan_facts import MODEL_REF, RUN_ID, panel_seed
from tests.test_egress import LOCAL, REMOTE, _send
from workbench.agent.chains import ChainStore
from workbench.agent.core import AgentCore
from workbench.agent.events import AgentEventStream
from workbench.agent.initial_plan_facts import prefetch_message
from workbench.agent.model import OpenAICompatibleModelAdapter
from workbench.agent.orchestrator import WorkbenchOrchestrator
from workbench.agent.session import JsonlSessionRepository
from workbench.egress import EgressPolicy, egress_project, save_policy
from workbench.llm import client


QUESTION = "Estimate the effect of dose on the outcome and report robustness."


def chain(panel_seed, monkeypatch, *, mode="ask", focus=None, replies=()):
    provider, run = panel_seed
    root = provider.project_root
    repo = JsonlSessionRepository(root / "workbench")
    repo.create_session("main", chain_id="project", role="main")
    repo.create_session("session", chain_id="a", role="chain")
    events = AgentEventStream(repo.root)
    core = AgentCore(repo, events, OpenAICompatibleModelAdapter(REMOTE), session_id="session")
    orch = WorkbenchOrchestrator(repo, events, main_session_id="main", context_provider=provider)
    orch.execution_mode = mode
    ChainStore(repo.root).create_root(chain_id="a", run_family_id="family",
                                     active_head_run_id=RUN_ID, agent_session_id="session")
    if focus is not None:
        repo.append("session", "custom_message", {
            "message_type": "agent_focus", "name": "workbench_agent_focus", "audience": "model",
            "content": "The selected focus.", "metadata": {"focus": focus},
        })
    orch.register_chain("a", "session", core)
    bodies = []
    def respond(request):
        bodies.append(json.loads(request.content))
        content = replies[len(bodies) - 1] if len(bodies) <= len(replies) else "Recorded."
        chunk = {"choices": [{"delta": {"content": content}, "finish_reason": "stop"}]}
        return httpx.Response(200, headers={"content-type": "text/event-stream"},
                              text="data: " + json.dumps(chunk) + "\n\ndata: [DONE]\n\n")
    monkeypatch.setattr(client, "_async_client_factory", lambda config: httpx.AsyncClient(
        transport=httpx.MockTransport(respond), event_hooks={"request": [client._agent_request_hook]}))
    def send(question):
        with egress_project(root):
            asyncio.run(core.prompt(question, budget={"max_steps": 2, "timeout_s": 300}))
        return bodies[-1]
    return orch, core, send


def initial_packets(body):
    return [json.loads(m["content"])["context"]["observations"] for m in body["messages"]
            if m.get("name") in {"workbench_data_prefetch", "workbench_initial_plan"}]


def track_source_reads(run, monkeypatch):
    reads = Counter()
    original = Path.open
    def track(path, *args, **kwargs):
        if path.is_relative_to(run):
            reads[path.relative_to(run).as_posix()] += 1
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Path, "open", track)
    return reads


def test_ask_first_wire_packet_uses_the_bound_profile_once_and_keeps_tools(panel_seed, monkeypatch):
    provider, run = panel_seed
    orch, core, send = chain(panel_seed, monkeypatch)
    reads = track_source_reads(run, monkeypatch)
    body = send(QUESTION)
    [facts] = initial_packets(body)
    assert facts["source"]["node_ref"] == "stage:cleaned"
    assert facts["dataset"]["row_count"] == 18
    assert facts["model"]["outcome"] == "outcome"
    assert facts["model"]["predictors"] == ["dose"]
    assert facts["panel"] == {"entity_col": "site", "time_col": "quarter"}
    assert facts["design"]["cluster_col"] == "site"
    assert facts["design"]["cluster_basis"] == "panel entity candidate"
    assert facts["design"]["cluster_count"] == 6
    assert "private" not in json.dumps(facts)
    assert {"run_operation", "inspect_data_schema", "update_plan"} <= {
        t["function"]["name"] for t in body["tools"]}
    assert not body.get("tool_choice") and orch._current_plan("session") is None
    assert reads["staged/data_profile.json"] == reads["staged/analysis_router.json"] == 1
    assert not (set(reads) & {"processed/cleaned_dataset.parquet", "model_results/ols_1.json"})
    before = reads.copy()
    again = send("Fit a sensitivity model for the same outcome.")
    assert len(initial_packets(again)) == 1
    assert reads["staged/data_profile.json"] == before["staged/data_profile.json"]
    assert reads["staged/analysis_router.json"] == before["staged/analysis_router.json"]


@pytest.mark.parametrize(("question", "focus", "restricted"), [
    ("What does a full analysis require?", None, False),
    ("What does the existing result say?", None, False),
    (QUESTION, {"kind": "node", "id": MODEL_REF, "run_id": "another-run"}, False),
    (QUESTION, {"kind": "report", "id": "personal-report", "run_id": RUN_ID}, False),
    (QUESTION, None, True),
])
def test_unbound_or_private_requests_skip_profile_reads(panel_seed, monkeypatch, question, focus, restricted):
    provider, run = panel_seed
    if restricted:
        save_policy(provider.project_root, EgressPolicy(providers={REMOTE.provider_id: frozenset({"schema"})}))
    _, _, send = chain(panel_seed, monkeypatch, focus=focus)
    reads = track_source_reads(run, monkeypatch)
    assert initial_packets(send(question)) == []
    assert reads["staged/data_profile.json"] == reads["staged/analysis_router.json"] == 0


def test_policy_change_redacts_historical_counts_before_deriving_advice(panel_seed, monkeypatch):
    provider, run = panel_seed
    _, _, send = chain(panel_seed, monkeypatch)
    first, = initial_packets(send(QUESTION))
    assert first["design"]["cluster_count"] == 6
    save_policy(provider.project_root, EgressPolicy(columns={"site": "restricted"}))
    second, = initial_packets(send("Continue."))
    site, = [c for c in second["dataset"]["columns"] if c["name"] == "site"]
    assert site["values_withheld"] and "unique_count" not in site
    assert "cluster_count" not in second.get("design", {})
    save_policy(provider.project_root, EgressPolicy(providers={REMOTE.provider_id: frozenset({"schema"})}))
    withheld, = initial_packets(send("Continue."))
    assert withheld["egress_withheld"] and set(withheld) == {"egress_withheld", "content_class", "reason"}


def test_existing_packet_stays_inside_the_current_tool_scope(panel_seed, monkeypatch):
    _, core, send = chain(panel_seed, monkeypatch)
    assert len(initial_packets(send(QUESTION))) == 1
    core.attach_tools([t for t in core.tools if t["tool_id"] != "inspect_node_context"], core.tool_runtime)
    assert initial_packets(send("Continue.")) == []


def test_auto_gets_one_profile_and_retains_draft_approval_boundary(panel_seed, monkeypatch):
    provider, run = panel_seed
    orch, _, send = chain(panel_seed, monkeypatch, mode="auto")
    reads = track_source_reads(run, monkeypatch)
    body = send(QUESTION)
    [facts] = initial_packets(body)
    assert facts["design"]["cluster_count"] == 6
    assert [t["function"]["name"] for t in body["tools"]] == ["update_plan"]
    assert reads["staged/data_profile.json"] == 1
    assert orch._current_plan("session") is None


def test_first_turn_reader_rejects_another_session_project_or_missing_tool(panel_seed, monkeypatch, tmp_path):
    from workbench.agent.context_tools import NodeOperationContextProvider

    _, run = panel_seed
    orch, core, send = chain(panel_seed, monkeypatch)
    reads = track_source_reads(run, monkeypatch)
    orch.repository.create_session("other", chain_id="b", role="chain")
    assert prefetch_message(orch, "a", "other", QUESTION, config=REMOTE) is None
    assert prefetch_message(orch, "a", "main", QUESTION, config=REMOTE) is None
    with monkeypatch.context() as patch:
        patch.setattr(orch, "context_provider", NodeOperationContextProvider(tmp_path / "other-project"))
        assert prefetch_message(orch, "a", "session", QUESTION, config=REMOTE) is None
    core.attach_tools([t for t in core.tools if t["tool_id"] != "inspect_data_schema"], core.tool_runtime)
    assert initial_packets(send(QUESTION)) == []
    assert reads["staged/data_profile.json"] == 0


def test_detected_outcome_is_bound_and_reclassified_at_each_send(panel_seed, monkeypatch):
    from workbench.agent.initial_plan_facts import initial_plan_facts
    from workbench.agent.prefetch_design import project_guarded_prefetch
    from workbench.egress import guard_outgoing_messages

    provider, run = panel_seed
    manifest_path = run / "run_manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["model_routing"].update(current_y="outcome", data_detected_y_type="continuous")
    manifest_path.write_text(json.dumps(manifest))
    facts = initial_plan_facts(provider, owner_run_id=RUN_ID, active_head_run_id=RUN_ID)
    note = {"role": "system", "name": "workbench_data_prefetch", "content": json.dumps({
        "context": {"protocol_version": "initial-plan-facts/v1", "observations": facts}})}
    def send():
        with egress_project(provider.project_root):
            guarded, = guard_outgoing_messages([note], base_url=REMOTE.base_url, provider_id=REMOTE.provider_id)
        return initial_packets({"messages": [project_guarded_prefetch(guarded)]})[0]
    public = send()
    assert public["model"]["model_type"] == "ols"
    assert public["design"]["outcome_column"] == "outcome" and public["design"]["outcome_type"] == "continuous"
    save_policy(provider.project_root, EgressPolicy(columns={"outcome": "sensitive"}))
    private = send()
    assert "outcome_type" not in private["design"]
    assert private["model"]["observed_outcome"]["values_withheld"]
    assert not private.get("design_advice", {}).get("candidates")
    manifest["model_routing"]["current_y"] = "dose"
    manifest_path.write_text(json.dumps(manifest))
    other = initial_plan_facts(provider, owner_run_id=RUN_ID, active_head_run_id=RUN_ID)
    assert "observed_outcome" not in other["model"]


def test_missing_registered_profile_is_not_reconstructed_from_rows(panel_seed, monkeypatch):
    _, run = panel_seed
    orch, _, _ = chain(panel_seed, monkeypatch)
    (run / "staged" / "data_profile.json").write_text('{"row_count":999}')
    reads = track_source_reads(run, monkeypatch)
    assert prefetch_message(orch, "a", "session", QUESTION, config=REMOTE) is None
    assert reads["staged/data_profile.json"] == 1
    assert not (set(reads) & {"processed/cleaned_dataset.parquet", "model_results/ols_1.json"})


def test_snapshot_reads_each_bound_metadata_file_once(panel_seed, monkeypatch):
    from workbench.agent.initial_plan_facts import initial_plan_facts

    provider, run = panel_seed
    reads = track_source_reads(run, monkeypatch)
    assert initial_plan_facts(provider, owner_run_id=RUN_ID, active_head_run_id=RUN_ID)
    assert reads == Counter({
        "graph.json": 1, "artifacts_index.json": 1, "staged/data_profile.json": 1,
        "staged/analysis_router.json": 1, "run_manifest.json": 1, "node_index.json": 1,
    })


@pytest.mark.parametrize(("selected", "eligible"), [
    ("a" * 64 + "::" + MODEL_REF, True),
    ("b" * 64 + "::" + MODEL_REF, False),
    ("", True),
    ("stage:raw", False),
])
def test_browser_forest_focus_is_bound_to_its_indexed_node(panel_seed, monkeypatch, selected, eligible):
    _, run = panel_seed
    orch, _, _ = chain(panel_seed, monkeypatch, focus={"kind": "node", "id": selected, "run_id": RUN_ID})
    counts = track_source_reads(run, monkeypatch)
    message = prefetch_message(orch, "a", "session", QUESTION, config=REMOTE)
    assert bool(message) == eligible
    assert counts["staged/data_profile.json"] == int(eligible)
    assert counts["node_index.json"] <= 1


@pytest.mark.parametrize("name", ["workbench_initial_plan", "workbench_data_prefetch"])
def test_fork_and_compaction_do_not_flatten_the_parents_source_packet(tmp_path, name):
    from workbench.agent.compaction import serialize_for_summary
    from workbench.agent.context import ContextBuilder
    from workbench.agent.session import EntryRef

    repo = JsonlSessionRepository(tmp_path / "workbench")
    repo.create_session("parent", chain_id="a", role="chain")
    repo.append("parent", "message", {"role": "user", "content": "Study the selected source."})
    entry = repo.append("parent", "custom_message", {
        "name": name, "audience": "model", "content": '{"sensitive_profile":"old-private-count"}'})
    repo.create_session("child", chain_id="b", role="chain", inherited_parent_ref=EntryRef("parent", entry.entry_id))
    assert "old-private-count" in str(ContextBuilder(repo).build("parent").messages)
    inherited = str(ContextBuilder(repo).build("child").messages)
    assert "Study the selected source." in inherited and "old-private-count" not in inherited
    transcript = serialize_for_summary(repo.get_branch("parent"))
    assert "Study the selected source." in transcript and "old-private-count" not in transcript


@pytest.mark.parametrize(("evidence", "expected"), [
    ({"covariance": "clustered", "cluster_variable": "dose", "cluster_entity": False}, "dose"),
    ({"covariance": "clustered", "cluster_entity": True}, "site"),
    ({"covariance": "clustered"}, None),
])
def test_model_cluster_requires_evidence_of_the_actual_group(panel_seed, evidence, expected):
    from workbench.agent.initial_plan_facts import initial_plan_facts

    provider, run = panel_seed
    path = run / "run_manifest.json"
    manifest = json.loads(path.read_text())
    manifest["result_contract"].update(covariance="clustered", entity_col="site", covariance_evidence=evidence)
    path.write_text(json.dumps(manifest))
    facts = initial_plan_facts(provider, owner_run_id=RUN_ID, active_head_run_id=RUN_ID)
    assert facts["model"].get("cluster_col") == expected


def test_numeric_annotation_uses_only_public_prefetch_values(panel_seed, monkeypatch):
    """Since 2026-12-11 an unverified number is annotated rather than sent back; the note still names no restricted value."""
    provider, _ = panel_seed
    orch, _, send = chain(panel_seed, monkeypatch, replies=("The missing rate was 0.871931.",))
    facts = {"schema": "workbench.initial_plan_facts.v1", "dataset": {"columns": [
        {"name": "site", "dtype": "float64", "missing_rate": 0.871929, "unique_count": 6}]}}
    orch.repository.append("session", "custom_message", {"name": "workbench_data_prefetch", "audience": "model",
        "content": json.dumps({"context": {"protocol_version": "initial-plan-facts/v1", "observations": facts}})})
    save_policy(provider.project_root, EgressPolicy(columns={"site": "restricted"}))
    body = send("What was the result?")
    assert not [m for m in body["messages"] if m.get("name") == "numeric_check"]
    final = [e.payload for e in orch.repository.get_branch("session") if e.payload.get("role") == "assistant"][-1]
    assert final["numeric_check"]["unverified"][0]["text"] == "0.871931"
    assert "0.871929" not in json.dumps(body) and "0.871929" not in final["content"]


@pytest.mark.parametrize(("config", "level", "permitted"), [
    (REMOTE, "public", True), (REMOTE, "sensitive", False),
    (LOCAL, "sensitive", True), (LOCAL, "restricted", False),
])
def test_design_uses_the_recipient_specific_public_view(panel_seed, monkeypatch, config, level, permitted):
    from workbench.agent.initial_plan_facts import initial_plan_facts

    provider, run = panel_seed
    path = run / "run_manifest.json"
    manifest = json.loads(path.read_text())
    manifest["model_routing"].update(current_y="outcome", data_detected_y_type="continuous")
    path.write_text(json.dumps(manifest))
    facts = initial_plan_facts(provider, owner_run_id=RUN_ID, active_head_run_id=RUN_ID)
    note = {"role": "system", "name": "workbench_data_prefetch", "content": json.dumps({
        "context": {"protocol_version": "initial-plan-facts/v1", "observations": facts}})}
    save_policy(provider.project_root, EgressPolicy(columns={"outcome": level, "site": level}))
    with egress_project(provider.project_root):
        body = _send(monkeypatch, [note], config)
    projected, = initial_packets(body)
    assert ("outcome_type" in projected["design"]) is permitted
    assert ("cluster_count" in projected["design"]) is permitted
    if find_spec("workbench.design_advisor") is not None:
        families = [item["family"] for item in projected["design_advice"]["candidates"]]
        assert families == (["panel_ols"] if permitted else [])


def test_complete_profile_address_is_live_metadata_for_the_first_send_only(panel_seed, monkeypatch):
    from workbench.artifacts import write_json

    _, run = panel_seed
    index = run / "node_index.json"
    write_json(index, {**json.loads(index.read_text()), "stage:cleaned": {"node_hash": "b" * 64}})
    _, _, send = chain(panel_seed, monkeypatch)
    reads = track_source_reads(run, monkeypatch)
    body = send(QUESTION)
    message, = [m for m in body["messages"] if m.get("name") == "workbench_source_address"]
    view = json.loads(message["content"])["observations"]
    assert set(view) == {"inspected_address"}
    address = view["inspected_address"]
    assert address["target"] == {"run_id": run.name, "node_ref": "stage:cleaned"}
    assert address["preconditions"]["active_head_run_id"] == run.name
    assert set(address["preconditions"]) == {"active_head_run_id", "context_version", "context_fingerprint", "owner_resolution"}
    assert "inspect_profile_source" not in json.dumps(body)
    assert reads["staged/data_profile.json"] == 1
    assert not (set(reads) & {"processed/cleaned_dataset.parquet", "model_results/ols_1.json"})
    assert all(m.get("name") != "workbench_source_address" for m in send("Continue.")["messages"])


@pytest.mark.parametrize("boundary", ["partial", "type", "focus", "read", "permission", "scope"])
def test_first_profile_address_requires_complete_visible_authorized_schema(panel_seed, monkeypatch, boundary):
    from workbench.agent.permissions import PermissionClass, Rule, Rules
    from workbench.artifacts import sha256_file, write_json

    provider, run = panel_seed
    focus = {"kind": "node", "id": MODEL_REF, "run_id": run.name} if boundary == "focus" else None
    orch, core, send = chain(panel_seed, monkeypatch, focus=focus)
    if boundary in {"partial", "type"}:
        profile = run / "staged" / "data_profile.json"
        document = json.loads(profile.read_text())
        if boundary == "partial":
            document["column_count"] += 1
        else:
            document["columns"]["dose"].pop("dtype")
        write_json(profile, document)
        index_path = run / "artifacts_index.json"
        index = json.loads(index_path.read_text())
        entry, = [item for item in index["artifacts"] if item["artifact_id"] == "data_profile"]
        entry["sha256"] = sha256_file(profile)
        write_json(index_path, index)
    if boundary == "permission":
        save_policy(provider.project_root, EgressPolicy(providers={REMOTE.provider_id: frozenset({"metadata"})}))
    if boundary == "read":
        orch.permission_rules = Rules(deny=(Rule(PermissionClass.READ),))
    if boundary == "scope":
        core.attach_tools([t for t in core.tools if t["tool_id"] != "inspect_operation_contract"], core.tool_runtime)
    async def no_hidden_reads(*args, **kwargs):
        raise AssertionError("A partial, denied or out-of-scope profile must not read the target")
    monkeypatch.setattr(core.tool_runtime, "execute", no_hidden_reads)
    body = send(QUESTION)
    facts, = initial_packets(body)
    if boundary == "partial":
        assert facts["dataset"]["columns_omitted"] == 1
    if boundary == "type":
        assert any("dtype" not in column for column in facts["dataset"]["columns"])
    assert all(m.get("name") != "workbench_source_address" for m in body["messages"])


@pytest.mark.parametrize("change", ["source", "policy"])
def test_address_rechecks_registration_and_outgoing_policy(panel_seed, monkeypatch, change):
    from workbench.artifacts import write_json

    provider, run = panel_seed
    index = run / "node_index.json"
    write_json(index, {**json.loads(index.read_text()), "stage:cleaned": {"node_hash": "b" * 64}})
    _, core, send = chain(panel_seed, monkeypatch)
    execute = core.tool_runtime.execute
    calls = []

    async def change_after_read(call, **kwargs):
        result = await execute(call, **kwargs)
        calls.append(call["tool_id"])
        assert result.ok
        if change == "policy":
            save_policy(provider.project_root, EgressPolicy(columns={"dose": "restricted"}))
        else:
            path = run / "artifacts_index.json"
            entries = json.loads(path.read_text())
            source, = [entry for entry in entries["artifacts"] if entry["artifact_id"] == "cleaned_dataset"]
            source["sha256"] = "f" * 64
            write_json(path, entries)
        return result

    monkeypatch.setattr(core.tool_runtime, "execute", change_after_read)
    body = send(QUESTION)
    assert calls == ["inspect_node_context"]
    assert all(m.get("name") != "workbench_source_address" for m in body["messages"])


@pytest.fixture
def selected_import(panel_seed):
    from workbench.artifacts import register_artifact, write_json

    _, run = panel_seed
    upload = run / "raw_snapshot/visits.csv"
    upload.parent.mkdir()
    upload.write_text("private observations")
    register_artifact(run, "original", upload, "raw_data", "import", [])
    path = run / "artifacts_index.json"
    index = json.loads(path.read_text())
    cleaned, = [record for record in index["artifacts"] if record["artifact_id"] == "cleaned_dataset"]
    cleaned["inputs"] = ["original"]
    write_json(path, index)
    write_json(run / "node_index.json", {"stage:cleaned": {"node_hash": "b" * 64}})
    return {"kind": "node", "id": "stage:cleaned", "run_id": RUN_ID}


@pytest.mark.parametrize("question", [
    "For visits.csv, how strong is the correlation between outcome and dose?",
    "请问 visits.csv 中 outcome 和 dose 的相关性如何？",
])
def test_named_import_binds_complete_profile_without_opening_observations_or_seed(
        panel_seed, monkeypatch, selected_import, question):
    _, run = panel_seed
    orch, _, send = chain(panel_seed, monkeypatch, focus=selected_import)
    reads = track_source_reads(run, monkeypatch)
    body = send(question)
    packet, = initial_packets(body)
    assert "model" not in packet and "seed_summary_read" not in packet
    assert packet["dataset"]["columns_omitted"] == 0
    address, = [json.loads(m["content"]) for m in body["messages"] if m.get("name") == "workbench_source_address"]
    assert address["observations"]["inspected_address"]["target"] == {"run_id": RUN_ID, "node_ref": "stage:cleaned"}
    assert orch._current_plan("session") is None
    assert reads["staged/data_profile.json"] == 1
    assert not (set(reads) & {"processed/cleaned_dataset.parquet", "raw_snapshot/visits.csv", "model_results/ols_1.json"})


@pytest.mark.parametrize("question", [
    "The data is in visits.csv. Is dose numerical or categorical?",
    "For another.csv, how strong is the correlation between outcome and dose?",
    "Do not use visits.csv. How strong is the correlation?",
    "For visits.csv and other.dta, how strong is the correlation?",
    "For visits.csv, what does correlation mean?",
    'Translate "For visits.csv, how strong is the correlation?"',
])
def test_no_unsolicited_profile_for_unrelated_or_unregistered_upload(panel_seed, monkeypatch, selected_import, question):
    _, run = panel_seed
    _, _, send = chain(panel_seed, monkeypatch, focus=selected_import)
    reads = track_source_reads(run, monkeypatch)
    assert not initial_packets(send(question))
    assert reads["staged/data_profile.json"] == 0


def test_named_import_needs_a_complete_permitted_profile(panel_seed, monkeypatch, selected_import):
    provider, _ = panel_seed
    save_policy(provider.project_root, EgressPolicy(columns={"dose": "restricted"}))
    _, _, send = chain(panel_seed, monkeypatch, focus=selected_import)
    body = send("How strong is the correlation between site and outcome in visits.csv?")
    assert not initial_packets(body)
    assert all(m.get("name") != "workbench_source_address" for m in body["messages"])

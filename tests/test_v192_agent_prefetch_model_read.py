"""Disambiguate a selected model node and an operation record on the public Ask wire."""
import asyncio
import json

import pytest

from tests.test_v192_agent_prefetch import QUESTION, chain, initial_packets, panel_seed
from workbench.egress import EgressPolicy, save_policy
from tests.test_egress import REMOTE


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
    assert read["arguments"] == {"owner_run_id": facts["source"]["run_id"],
                                 "active_head_run_id": facts["source"]["run_id"],
                                 "op_node_id": facts["model"]["node_ref"]}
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

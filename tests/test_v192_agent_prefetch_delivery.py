"""Delivery evidence comes from the actual, policy-filtered provider request."""
import asyncio
import json

import httpx

from tests.test_v192_agent_prefetch import QUESTION, chain, initial_packets, panel_seed, set_detected_outcome
from workbench.agent.prefetch_design import delivered_design_advice
from workbench.agent.session import EntryRef
from workbench.llm import client
from workbench.design_advisor import advise_design
from workbench.canonical import sha256_canonical
from workbench.egress import EgressPolicy, egress_project, save_policy


def test_delivery_receipt_binds_the_wire_request_and_supersedes_older_advice(panel_seed, monkeypatch):
    provider, run = panel_seed
    set_detected_outcome(run)
    orch, core, send = chain(panel_seed, monkeypatch)
    facts, = initial_packets(send(QUESTION))
    source = facts["source"]
    def receipt(source=source):
        return delivered_design_advice(orch.repository, "session", source=source)
    first = receipt()
    assert first["advice"] == advise_design(facts)
    assert facts["design_advice"] == {k: first["advice"][k] for k in ("candidates", "needs_confirmation")}
    assert first["advice_sha256"] == sha256_canonical(first["advice"])
    assert first["request_id"]
    assert [c["family"] for c in first["advice"]["candidates"]] == ["panel_ols"]
    assert receipt({**source, "sha256": "0" * 64}) is None
    latest = orch.repository.get_metadata("session")["leaf_entry_id"]
    orch.repository.create_session("fork", role="chain", chain_id="b",
                                   inherited_parent_ref=EntryRef("session", latest))
    assert delivered_design_advice(orch.repository, "fork", source=source) is None
    save_policy(provider.project_root, EgressPolicy(columns={"outcome": "sensitive"}))
    restricted, = initial_packets(send("Use the same source."))
    assert receipt()["advice"] == advise_design(restricted)
    assert not receipt()["advice"]["candidates"]
    assert receipt()["request_id"] != first["request_id"]
    core.attach_tools([t for t in core.tools if t["tool_id"] != "inspect_data_schema"], core.tool_runtime)
    assert not initial_packets(send("Use the same source again."))
    assert receipt() is None


def send_once(core, provider, monkeypatch, *, status=200, on_retry=None):
    requests = []

    def respond(request):
        requests.append(json.loads(request.content))
        if on_retry and len(requests) == 1:
            on_retry()
            return httpx.Response(503)
        if status != 200:
            return httpx.Response(status)
        return httpx.Response(200, text='data: {"choices":[{"delta":{"content":"OK"},"finish_reason":"stop"}]}\n\n')

    monkeypatch.setattr(client, "_async_client_factory",
                        lambda config: httpx.AsyncClient(transport=httpx.MockTransport(respond)))
    if status == 200:
        monkeypatch.setattr(core.adapter, "retry_delays_s", (0,))
    with egress_project(provider.project_root):
        asyncio.run(core.prompt(QUESTION, budget={"max_steps": 1, "timeout_s": 300}))
    return requests


def test_unsent_seed_and_rejected_provider_request_have_no_delivery_receipt(panel_seed, monkeypatch):

    provider, _ = panel_seed
    orch, core, _ = chain(panel_seed, monkeypatch)
    requests = send_once(core, provider, monkeypatch, status=403)
    facts, = initial_packets(requests[0])
    assert facts["source"] and "design_advice" in facts
    assert delivered_design_advice(orch.repository, "session", source=facts["source"]) is None


def test_retry_receipt_uses_the_successful_attempts_current_policy(panel_seed, monkeypatch):
    provider, run = panel_seed
    set_detected_outcome(run)
    orch, core, _ = chain(panel_seed, monkeypatch)
    def restrict():
        save_policy(provider.project_root, EgressPolicy(columns={"outcome": "restricted"}))
    requests = send_once(core, provider, monkeypatch, on_retry=restrict)
    before, after = [initial_packets(r)[0] for r in requests]
    assert before["design_advice"]["candidates"] and not after["design_advice"]["candidates"]
    receipt = delivered_design_advice(orch.repository, "session", source=after["source"])
    assert receipt["advice"] == advise_design(after)
    entries = orch.repository.get_branch("session")
    assert sum(e.entry_type == "design_advice_delivered" for e in entries) == 1


def test_failed_receipt_write_does_not_retry_an_accepted_request(panel_seed, monkeypatch):
    provider, _ = panel_seed
    orch, core, _ = chain(panel_seed, monkeypatch)
    original = orch.repository.append
    def fail_receipt(session_id, entry_type, payload):
        if entry_type == "design_advice_delivered":
            raise ValueError("invalid local journal")
        return original(session_id, entry_type, payload)
    monkeypatch.setattr(orch.repository, "append", fail_receipt)
    requests = send_once(core, provider, monkeypatch)
    assert len(requests) == 1
    facts, = initial_packets(requests[0])
    assert delivered_design_advice(orch.repository, "session", source=facts["source"]) is None

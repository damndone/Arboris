"""A normal Ask two-period design needs only its scientific choices and a verified address."""
import asyncio
import json

import pandas as pd
import pytest

from tests.test_agent_initial_plan_facts import panel_seed
from tests.test_v192_agent_prefetch import chain, initial_packets
from tests.test_v192_agent_prefetch_did_intent import QUESTION
from tests.test_v192_agent_prefetch_explicit_fit import fit_contract
from tests.test_v192_agent_prefetch_two_period_address import cross_section
from workbench.artifacts import register_artifact, write_json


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

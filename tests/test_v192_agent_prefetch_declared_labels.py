"""Declared dictionary metadata is bounded, registered and governed on each send."""
import json

import pytest

from tests.test_agent_initial_plan_facts import RUN_ID, panel_seed
from tests.test_v192_agent_prefetch import QUESTION, chain, track_source_reads
from tests.test_egress import REMOTE
from workbench.agent.initial_plan_facts import prefetch_message
from workbench.artifacts import register_artifact, write_json
from workbench.egress import EgressPolicy, save_policy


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

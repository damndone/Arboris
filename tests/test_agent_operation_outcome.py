"""After a confirmed proposal runs, the Agent is told what it produced."""
from __future__ import annotations
from workbench.http import agent_operation_routes

import json

from workbench.agent.operation_outcome import identical_runs, outcome, outcome_text, produced_run
from workbench.agent.session import JsonlSessionRepository


def run(root, run_id, node_hash, covariance):
    path = root / "runs" / run_id
    (path / "model_results").mkdir(parents=True)
    (path / "node_index.json").write_text(json.dumps({"stage:raw": {"node_hash": "raw"}, "model:ols_1": {"node_hash": node_hash}}))
    (path / "model_results" / "ols_1.json").write_text(json.dumps({"covariance": covariance, "covariance_estimator": {"robust": "HC1", "unadjusted": "nonrobust"}[covariance]}))


RECORD = {
    "record_id": "oprec_1", "operation_id": "model.rerun", "proposal_id": "proposal_1", "status": "completed",
    "outputs": {"status": "completed", "target_run_id": "r3"},
    "execution": {"bindings": {"child_run_id": "r3"}},
}


def test_the_produced_run_and_an_identical_earlier_run_are_named(tmp_path):
    run(tmp_path, "r1", "h-robust", "robust")
    run(tmp_path, "r2", "h-unadjusted", "unadjusted")
    run(tmp_path, "r3", "h-unadjusted", "unadjusted")
    assert produced_run(RECORD) == "r3"
    assert identical_runs(tmp_path, "r3") == {"model:ols_1": ["r2"]}
    text = outcome_text(outcome(tmp_path, RECORD))
    assert "executed it: status completed" in text and "It produced run r3" in text
    assert "covariance unadjusted (nonrobust)" in text
    assert "already existed in run(s) r2" in text and "result is not new" in text
    assert "inspect_project_model_coefficients using run_ids [r3]" in text
    assert "Do not say you could not execute it" in text


def test_a_new_result_is_not_called_a_duplicate_and_a_failure_says_so(tmp_path):
    run(tmp_path, "r1", "h-robust", "robust")
    run(tmp_path, "r3", "h-hc3", "robust")
    assert "already existed" not in outcome_text(outcome(tmp_path, RECORD))
    failed = outcome_text(outcome(tmp_path, {**RECORD, "status": "failed", "outputs": {}, "execution": {},
                                             "error": {"code": "FIT_FAILED"}}))
    assert "status failed" in failed and "FIT_FAILED" in failed and "produced run" not in failed


def test_the_confirm_route_leaves_the_outcome_in_the_conversation(tmp_path):
    from workbench.http.agent_routes import _tell_agent_the_outcome

    run(tmp_path, "r3", "h-unadjusted", "unadjusted")
    repository = JsonlSessionRepository(tmp_path / "workbench")
    repository.create_session("agent_chain_s", chain_id="chain:r1", role="chain")
    _tell_agent_the_outcome(tmp_path, "agent_chain_s", RECORD)
    entry = repository.get_branch("agent_chain_s")[-1]
    assert entry.payload["name"] == "workbench_operation_result" and entry.payload["audience"] == "model"
    assert "It produced run r3" in entry.payload["content"] and entry.payload["metadata"]["produced_run_id"] == "r3"


def test_repeated_confirmation_does_not_republish_the_same_execution(tmp_path):
    from workbench.http.agent_routes import _tell_agent_the_outcome

    repository = JsonlSessionRepository(tmp_path / "workbench")
    repository.create_session("agent_chain_s", chain_id="chain:r1", role="chain")
    _tell_agent_the_outcome(tmp_path, "agent_chain_s", {**RECORD, "agent_session_id": "elsewhere"})
    for status in ("running", "running", "completed", "completed", "failed", "recovering", "running"):
        _tell_agent_the_outcome(tmp_path, "agent_chain_s", {**RECORD, "status": status})
    entries = repository.get_branch("agent_chain_s")
    assert [item.payload["metadata"]["status"] for item in entries] == ["running", "completed"]


def test_competing_result_notifications_publish_a_single_terminal_state(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from workbench.http.agent_routes import _tell_agent_the_outcome

    repository = JsonlSessionRepository(tmp_path / "workbench")
    repository.create_session("agent_chain_s", chain_id="chain:r1", role="chain")
    with ThreadPoolExecutor(max_workers=4) as workers:
        list(workers.map(lambda status: _tell_agent_the_outcome(tmp_path, "agent_chain_s", {**RECORD, "status": status}),
                         ["running", "completed"] * 4))
    entries = repository.get_branch("agent_chain_s")
    assert [e.payload["metadata"]["status"] for e in entries] in (["completed"], ["running", "completed"])


def test_a_running_operation_is_told_again_when_it_finishes(tmp_path, monkeypatch):
    """Confirming returns while a rerun still runs (live run on 2026-10-14):
    the first message says so, the next turn's message carries the result."""
    from workbench.http import agent_routes

    run(tmp_path, "r2", "h-unadjusted", "unadjusted")
    run(tmp_path, "r3", "h-unadjusted", "unadjusted")
    repository = JsonlSessionRepository(tmp_path / "workbench")
    repository.create_session("agent_chain_s", chain_id="chain:r1", role="chain")
    running = {**RECORD, "status": "running"}
    agent_routes._tell_agent_the_outcome(tmp_path, "agent_chain_s", running)
    first = repository.get_branch("agent_chain_s")[-1].payload["content"]
    assert "has not finished yet" in first and "already existed" not in first

    class Store:
        def __init__(self, *args, **kwargs):
            pass

        def get(self, record_id):
            assert record_id == "oprec_1"
            return type("R", (), {"to_dict": lambda self: RECORD})()

    monkeypatch.setattr(agent_operation_routes, "OperationRecordStore", Store)
    agent_routes._tell_agent_finished_outcomes(tmp_path, "agent_chain_s")
    second = repository.get_branch("agent_chain_s")[-1].payload["content"]
    assert "status completed" in second and "already existed in run(s) r2" in second
    agent_routes._tell_agent_finished_outcomes(tmp_path, "agent_chain_s")
    assert len(repository.get_branch("agent_chain_s")) == 2  # told once


def test_confirmation_reads_model_metadata_once_and_skips_unmatchable_history(tmp_path, monkeypatch):
    from workbench.agent import operation_outcome
    from workbench.http.agent_operation_routes import _tell_agent_the_outcome
    from tests.test_agent_refit_outcome_estimates import _record
    from tests.test_agent_context_tools import _write_project_run

    root = tmp_path / "project"
    _write_project_run(root)
    run(root, "r2", "h-other", "robust")
    repository = JsonlSessionRepository(root / "workbench")
    repository.create_session("agent_chain_s", chain_id="chain:r1", role="chain")
    reads = []
    read = operation_outcome._json

    def observe(path):
        reads.append(path.relative_to(root / "runs").as_posix())
        return read(path)

    monkeypatch.setattr(operation_outcome, "_json", observe)
    _tell_agent_the_outcome(root, "agent_chain_s", _record())
    message = repository.get_branch("agent_chain_s")[-1].payload
    assert message["metadata"]["model_estimates"]["models"]
    assert reads.count("run-a/node_index.json") == 1
    assert len(reads) == len(set(reads))
    assert any(path.startswith("run-a/model_results/") for path in reads)
    reads.clear()
    assert outcome(root, RECORD)["identical_runs"] == {}
    assert reads == ["r3/node_index.json"]


def test_all_receipt_nodes_share_one_index_without_falling_back_to_untrusted_files(tmp_path, monkeypatch):
    from workbench.agent.operation_outcome import model_nodes
    from workbench.artifacts import initialize_artifact_index, register_artifact
    from workbench.services import server_run_artifacts as registry

    root = tmp_path / "runs" / "r"
    models = root / "model_results"
    models.mkdir(parents=True)
    initialize_artifact_index(root)
    nodes = {}
    for key in ("first", "second"):
        path = models / f"{key}.json"
        path.write_text(json.dumps({"model_id": key, "coefficients": {}, "covariance": "robust"}))
        register_artifact(root, key, path, "model_result", "fit", [])
        nodes[f"model:{key}"] = {"node_hash": key}
    (root / "node_index.json").write_text(json.dumps(nodes))
    reads = []
    read = registry._artifact_records

    def load_index(directory):
        reads.append(directory)
        return read(directory)

    monkeypatch.setattr(registry, "_artifact_records", load_index)
    assert model_nodes(tmp_path, "r").keys() == nodes.keys()
    assert len(reads) == 1
    index = root / "artifacts_index.json"
    with monkeypatch.context() as edits:
        verify = registry.RegisteredRunArtifacts.verified

        def replace_index(self, artifact_id, **options):
            result = verify(self, artifact_id, **options)
            if artifact_id == "second":
                index.rename(root / "earlier-index.json")
            return result

        edits.setattr(registry.RegisteredRunArtifacts, "verified", replace_index)
        assert not model_nodes(tmp_path, "r"), "Discard the complete set if the index changes during assembly"
        (root / "earlier-index.json").rename(index)
    path.write_text("{}")
    assert set(model_nodes(tmp_path, "r")) == {"model:first"}
    original = index.rename(root / "saved-index.json")
    index.symlink_to(original)
    assert not model_nodes(tmp_path, "r")
    original.rename(root / "missing-index.json")
    assert not model_nodes(tmp_path, "r")

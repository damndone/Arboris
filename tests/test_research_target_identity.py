"""One run, node and dataset identity, however a request names it.

Recorded on the v1.9.2 candidate (2026-12-24): the context named nodes only by lineage key ``<hash>::<node id>``.
The Agent took the hash for a run id, then for a dataset id, and wrote covariance inside model_options as the
context had shown it: three refused calls and one hint from the person before one OLS could be added.
"""
from __future__ import annotations

import asyncio
import json

import numpy as np
import pandas as pd
import pytest

from tests.test_read_only_analysis import _Fixture
from workbench.agent.context_tools import NodeOperationContextProvider
from workbench.agent.core import AgentCore
from workbench.agent.tools import _TOOL_NOTES
from workbench.artifacts import sha256_file
from workbench.contracts.common.errors import OperationValidationError
from workbench.data_operations.casts import dataset_node_artifact_id
from workbench.http.agent_route_context import _canonicalize_chain_context_packet
from workbench.http.agent_route_requests import AgentFocus
from workbench.http.agent_session_routes import _refresh_focus
from workbench.lineage.node_index import named_nodes, read_node_index, runs_recording
from workbench.orchestrator import run_workflow
from workbench.projects import create_project
from workbench.research_orchestration import family_step

CLEANED = "stage:cleaned"


@pytest.fixture(scope="module")
def two_fits(tmp_path_factory):
    root = tmp_path_factory.mktemp("identity")
    project = create_project(root, "identity")
    rng = np.random.default_rng(11)
    frame = pd.DataFrame({"training": rng.integers(0, 2, 160), "age": rng.integers(20, 60, 160), "year": 2010 + np.arange(160) % 8})
    frame["score"] = 50 + 6 * frame.training + 0.1 * frame.age + 0.4 * (frame.year - 2010) + rng.normal(0, 4, 160)
    source = root / "data.csv"
    frame.to_csv(source, index=False)
    fits = [run_workflow(project.root, [source], mode="auto", model_type="ols", y="score", x=x)["run_id"]
            for x in (["training", "age"], ["training"])]
    return project.root, *fits


@pytest.fixture
def fits(two_fits, tmp_path):
    import shutil

    root, selected, other = two_fits
    copy = tmp_path / "project"
    shutil.copytree(root, copy)
    return copy, selected, other


def runtime(root, run_id):
    return _Fixture(root, source=(root, run_id, "cleaned_dataset"))


def call(fixture, tool_id, arguments, *, session_id="chain-session", chain_id="chain-a"):
    return asyncio.run(fixture.orchestrator.tool_registry(chain_id).execute(
        {"tool_call_id": tool_id, "tool_id": tool_id, "arguments": arguments}, session_id=session_id))


def hash_of(root, run_id, node):
    return read_node_index(root / "runs" / run_id)[node]["node_hash"]


def plan(run_id, artifact_id):
    return {"question": "Add year to the selected OLS.", "steps": [
                {"step_id": "fit", "title": "Fit OLS with year", "operation_ids": ["model.ols"]}],
            "completion": {"scope": "question", "playbooks": [], "source": {"run_id": run_id, "artifact_id": artifact_id}}}


def test_two_fits_of_one_dataset_share_its_hash_and_keep_their_own_runs(fits):
    root, selected, other = fits
    digest = hash_of(root, selected, CLEANED)
    assert digest == hash_of(root, other, CLEANED)
    assert set(runs_recording(root / "runs", digest)) == {selected, other}
    index = read_node_index(root / "runs" / selected)
    model = next(node for node in index if node.startswith("model:"))
    assert named_nodes(index, f"{digest}::{CLEANED}") == [CLEANED] == named_nodes(index, CLEANED)
    assert named_nodes(index, hash_of(root, selected, model)) == [model]
    assert len(named_nodes(index, digest)) > 1, "the cleaned data and its variables share one hash"
    assert named_nodes(index, f"{'0' * 64}::{CLEANED}") == [] == named_nodes(index, "0" * 64)


@pytest.mark.parametrize("run", [1, 2])
@pytest.mark.parametrize("name", ["artifact", "node", "key", "hash"])
def test_a_plan_source_binds_the_same_dataset_however_it_is_named(fits, name, run):
    root, run_id = fits[0], fits[run]
    digest = hash_of(root, run_id, CLEANED)
    given = {"artifact": "cleaned_dataset", "node": CLEANED, "key": f"{digest}::{CLEANED}", "hash": digest}[name]
    fixture = runtime(root, run_id)
    result = call(fixture, "update_plan", plan(run_id, given))
    assert result.output["saved"] is True, result.output
    source = fixture.orchestrator.plan_store.current("chain-session").completion["source"]
    assert source == {"run_id": run_id, "artifact_id": "cleaned_dataset",
                      "sha256": sha256_file(root / "runs" / run_id / "processed" / "cleaned_dataset.parquet")}


def test_a_source_that_is_no_dataset_is_refused_with_what_is_registered(fits):
    root, selected, _other = fits
    model = next(node for node in read_node_index(root / "runs" / selected) if node.startswith("model:"))
    fixture = runtime(root, selected)
    for wrong in (hash_of(root, selected, model), model, "0" * 64, "../../data.csv"):
        result = call(fixture, "update_plan", plan(selected, wrong))
        assert result.output["saved"] is False and "cleaned_dataset" in result.output["error"].split("registers:")[1]
    digest = hash_of(root, selected, CLEANED)
    refused = call(fixture, "update_plan", plan(digest, "cleaned_dataset")).output
    assert refused["saved"] is False and selected in refused["error"] and "not a run" in refused["error"]
    assert fixture.orchestrator.plan_store.current("chain-session") is None


def test_ambiguous_dataset_names_bind_nothing(monkeypatch, fits):
    from workbench.data_operations import casts

    root, selected, _other = fits
    monkeypatch.setattr(casts, "locate_source", lambda _root, _run, node: (None, None, None, {"artifact_id": node}, None))
    assert dataset_node_artifact_id(root, selected, hash_of(root, selected, CLEANED)) is None


def test_the_content_hash_given_as_the_run_reads_this_conversations_head(fits):
    root, selected, other = fits
    digest = hash_of(root, selected, CLEANED)
    fixture = runtime(root, selected)
    exact = call(fixture, "inspect_data_schema", {"run_id": selected, "node_id": CLEANED})
    read = call(fixture, "inspect_data_schema", {"run_id": digest, "node_id": CLEANED, "active_head_run_id": selected})
    assert exact.ok and read.ok, read
    assert read.output["owner_run_id"] == selected
    assert read.output["data_schema"] == exact.output["data_schema"]
    assert any("not a run" in note for note in read.output["workbench_notes"])
    model = next(node for node in read_node_index(root / "runs" / selected) if node.startswith("model:"))
    wrong = call(fixture, "inspect_data_schema", {"run_id": digest, "node_id": model})
    message = str(wrong.error_details)
    assert not wrong.ok and "not a run" in message and selected in message and other in message
    unknown = call(fixture, "inspect_data_schema", {"run_id": "0" * 64, "node_id": CLEANED})
    assert not unknown.ok and "not a run" not in str(unknown.error_details)


def test_the_context_names_nodes_as_the_tools_take_them(fits):
    root, selected, _other = fits
    index = read_node_index(root / "runs" / selected)
    model = next(node for node in index if node.startswith("model:"))
    key = f"{index[model]['node_hash']}::{model}"
    fixture = runtime(root, selected)
    _refresh_focus(fixture.repository, "chain-session", AgentFocus(kind="node", id=key, run_id=selected, label="ols (primary)"))
    entry = fixture.repository.get_branch("chain-session")[-1].payload
    assert f"node_id {model})" in entry["content"] and "::" not in entry["content"] and selected in entry["content"]
    assert entry["metadata"]["focus"]["id"] == key
    packet = _canonicalize_chain_context_packet(root, chain_id="chain-a", active_head_run_id=selected, packet={
        "operation_target": {"owner_run_id": selected, "op_node_id": model}, "ownership": {"owner_run_id": selected},
        "lineage_summary": {"path_run_id": selected, "upstream_path": [
            {"key": f"{index[CLEANED]['node_hash']}::{CLEANED}", "label": "Cleaned data"}]}})
    assert packet["lineage_summary"]["upstream_path"] == [{"node_id": CLEANED, "label": "Cleaned data"}]


def main_session(root, run_id, focus):
    fixture = runtime(root, run_id)
    _refresh_focus(fixture.repository, "main-session", AgentFocus(kind="node", id="", run_id=focus, label="Model"))
    fixture.orchestrator.register_main("main-session", AgentCore(
        fixture.repository, fixture.orchestrator.events, None, session_id="main-session"))
    return fixture


def test_a_plan_reads_the_run_selected_now_unless_the_person_names_another(fits):
    root, selected, other = fits
    fixture = main_session(root, selected, other)
    fixture.repository.append("main-session", "message", {"role": "user", "content": "Add year to this OLS."})
    ask = lambda: call(fixture, "update_plan", plan(selected, "cleaned_dataset"), session_id="main-session", chain_id="project")
    refused = ask()
    assert not refused.ok and "ACTIVE_RUN_REQUIRED" in str(refused.error_details) and other in str(refused.error_details)
    assert fixture.orchestrator.plan_store.current("main-session") is None
    fixture.repository.append("main-session", "message", {"role": "user", "content": f"Use {selected}."})
    assert ask().output["saved"] is True
    fixture.repository.append("main-session", "message", {"role": "user", "content": "Mark it in progress."})
    assert ask().output["saved"] is True, "the source this plan already has stays its own"


@pytest.mark.parametrize(("spec", "covariance"), [
    ({"model_options": {"covariance": "unadjusted"}}, "unadjusted"),
    ({"covariance": "robust", "model_options": {"covariance": "clustered"}}, None),
    ({"model_options": {"covariance": 3}}, None),
    ({"model_options": {"unknown": "unadjusted"}}, None),
])
def test_a_step_field_written_in_model_options_moves_only_when_it_has_one_reading(spec, covariance):
    given = {"outcome": "y", "predictors": ["x"], **spec}
    token = _TOOL_NOTES.set([])
    try:
        if covariance is None:
            with pytest.raises(OperationValidationError, match="model_options"):
                family_step("model.ols", given, "fit")
            assert _TOOL_NOTES.get() == []
        else:
            assert family_step("model.ols", given, "fit") == family_step(
                "model.ols", {"outcome": "y", "predictors": ["x"], "covariance": covariance, "model_options": {}}, "fit")
            assert "covariance is a field of the step itself" in _TOOL_NOTES.get()[0]
        assert given == {"outcome": "y", "predictors": ["x"], **spec}
    finally:
        _TOOL_NOTES.reset(token)


def test_adding_year_to_the_selected_ols_needs_no_correction(fits):
    """The recorded conversation with the names the Agent used then: no refusal, and the first fit is untouched."""
    root, selected, other = fits
    before = {path: sha256_file(path) for run in (selected, other) for path in (root / "runs" / run).rglob("*") if path.is_file()}
    digest = hash_of(root, selected, CLEANED)
    fixture = runtime(root, selected)
    fixture.repository.append("chain-session", "message", {"role": "user", "content": "Add year to the selected OLS."})
    calls = [
        call(fixture, "inspect_data_schema", {"run_id": digest, "node_id": CLEANED, "active_head_run_id": selected}),
        call(fixture, "update_plan", plan(selected, digest)),
        call(fixture, "run_operation", {
            "operation_id": "operation.multi_step", "target": {"run_id": selected, "node_ref": CLEANED},
            "changes": {"steps": [{"step_id": "fit", "operation_id": "model.ols", "spec": {
                "outcome": "score", "predictors": ["training", "age", "year"], "model_options": {"covariance": "unadjusted"}}}]}}),
    ]
    assert [item.ok and item.output.get("saved") is not False for item in calls] == [True] * 3, calls
    proposal = calls[-1].output["proposal"]
    assert calls[-1].output["requires_confirmation"] is True and proposal["target"]["run_id"] == selected
    [step] = proposal["changes"]["steps"]
    assert step["spec"]["covariance"] == "unadjusted"
    assert fixture.orchestrator.plan_store.current("chain-session").completion["source"]["run_id"] == selected
    changed = [path for path, digest in before.items() if sha256_file(path) != digest]
    assert changed == []

"""A refit the delivery check offers can be proposed as given (live round e472ea031, 2026-12-26).

The plan's fit ran in a new run while the person still had the first run selected. The check offered a refit on the
new run "with its workflow target exactly as given", and the change guard refused that target, because a project
conversation changes only the selected run. Both runs held the same data, so the offer names the selected run. When
only the other run holds the data, the offer says so before it is tried. The guard itself is unchanged."""

import asyncio
import hashlib
import shutil

import numpy as np
import pandas as pd
import pytest

from tests.test_agent_main_execution import _Fixture
from workbench.agent.core import AgentCore
from workbench.agent.delivery import delivery_check
from workbench.agent.plans import Plan
from workbench.data_operations import graph
from workbench.http.agent_route_requests import AgentFocus
from workbench.http.agent_session_routes import _refresh_focus
from workbench.lineage.model_inputs import same_dataset_in
from workbench.lineage.node_index import read_node_index
from workbench.orchestrator import run_workflow
from workbench.projects import create_project

CLEANED = "stage:cleaned"
MAIN = "main-session"
INFLUENCE = "ols:sensitivity:influence_sample_comparison"


def _frame(seed, rows=90):
    rng = np.random.default_rng(seed)
    dose, weight = rng.normal(10, 2, rows), rng.normal(70, 9, rows)
    response = 5 + dose + 0.1 * weight + rng.normal(0, 2, rows)
    dose[:3], response[:3] = [30, 32, 35], [5, 4, 6]
    return pd.DataFrame({"plot": [f"p{i}" for i in range(rows)], "dose": dose.round(3), "weight": weight.round(3),
                         "response": response.round(3)})


@pytest.fixture(scope="module")
def three_fits(tmp_path_factory):
    base = tmp_path_factory.mktemp("targets")
    project = create_project(base, "targets")
    for name, seed in (("same", 7), ("other", 8)):
        _frame(seed).to_csv(base / f"{name}.csv", index=False)

    def fit(name, predictors):
        done = run_workflow(project.root, [base / f"{name}.csv"], mode="auto", model_type="ols", y="response", x=predictors)
        assert done["status"] == "completed", done
        return done["run_id"]

    return project.root, fit("same", ["dose"]), fit("same", ["dose", "weight"]), fit("other", ["dose"])


@pytest.fixture
def fits(three_fits, tmp_path):
    root, *runs = three_fits
    shutil.copytree(root, tmp_path / "project")
    return tmp_path / "project", *runs


def conversation(root, fitted, selected):
    fixture = _Fixture(root, source=(root, fitted, "cleaned_dataset"))
    if selected:
        _refresh_focus(fixture.repository, MAIN, AgentFocus(kind="node", id="", run_id=selected, label="Model"))
    fixture.orchestrator.register_main(MAIN, AgentCore(fixture.repository, fixture.orchestrator.events, None, session_id=MAIN))
    fixture.repository.append(MAIN, "message", {"role": "user", "content": "Run the plan."})
    return fixture


def call(fixture, tool_id, arguments):
    return asyncio.run(fixture.orchestrator.tool_registry("project").execute(
        {"tool_call_id": tool_id, "tool_id": tool_id, "arguments": arguments}, session_id=MAIN))


def plan_of(root, fitted, source):
    """The saved plan reads ``source`` and names the fit in ``fitted`` as its primary, as after a plan's step ran."""
    data = root / "runs" / source / "processed/cleaned_dataset.parquet"
    return Plan(plan_id="plan_t", version=1, status="draft", question="Estimate the slope.", criteria=(), steps=(), allowed_classes=(),
                     completion={"playbooks": ["ols"], "source": {
                         "run_id": source, "artifact_id": "cleaned_dataset", "sha256": hashlib.sha256(data.read_bytes()).hexdigest()}},
                     completion_evidence={"models": [{"run_id": fitted, "artifact_id": "ols_1"}]})


def check(root, fitted, source, session_id=MAIN):
    return delivery_check(root, plan_of(root, fitted, source), session_id=session_id)


def propose(fixture, offer):
    return call(fixture, "run_operation", {"operation_id": "operation.multi_step", "target": offer["workflow"]["target"],
                                           "changes": {"steps": offer["workflow"]["steps"]}})


def confirm(fixture, pending):
    """The person clicks Run on the shown card, with the preconditions the card was made under."""
    shown = pending["proposal"]
    now = {"current_context_fingerprint": shown["preconditions"]["context_fingerprint"],
           "current_active_head_run_id": shown["preconditions"]["active_head_run_id"]}
    record = fixture.orchestrator.confirm_proposal(shown["proposal_id"], revision=shown["revision"],
                                                   fingerprint=shown["fingerprint"], actor_type="user", **now)
    record = asyncio.run(fixture.orchestrator.execute_confirmed_operation(
        record.record_id, project_root=fixture.project_root, **now))
    assert record.status == "completed", record.error


def test_every_offered_refit_can_be_proposed_as_given(fits):
    root, selected, fitted, _ = fits
    fixture = conversation(root, fitted, selected)
    offered = check(root, fitted, selected)["sensitivity_options"]
    assert offered and all(offer["workflow"]["target"] == {"run_id": selected, "node_ref": CLEANED} for offer in offered)
    assert all("needs" not in offer for offer in offered)
    for offer in offered:
        proposed = propose(fixture, offer)
        assert proposed.ok and proposed.output["requires_confirmation"] is True, proposed.error_details
        assert proposed.output["proposal"]["target"]["run_id"] == selected


def test_the_refit_on_the_selected_run_answers_the_requirement_it_was_offered_for(fits):
    root, selected, fitted, _ = fits
    fixture = conversation(root, selected, selected)
    before = check(root, fitted, selected)
    assert INFLUENCE in before["missing"]
    confirm(fixture, propose(fixture, before["sensitivity_options"][0]).output)
    assert INFLUENCE not in check(root, fitted, selected)["missing"]


def test_a_run_with_other_data_is_never_put_in_place_of_the_fitted_one(fits):
    root, _, fitted, other = fits
    fixture = conversation(root, fitted, other)
    offered = check(root, fitted, fitted)["sensitivity_options"]
    assert offered
    for offer in offered:
        assert offer["workflow"]["target"]["run_id"] == fitted
        assert other in offer["needs"] and fitted in offer["needs"]
    refused = propose(fixture, offered[0])
    assert not refused.ok and "ACTIVE_RUN_REQUIRED" in str(refused.error_details)


def test_offers_stay_on_the_fitted_run_where_no_other_run_is_selected(fits):
    root, selected, fitted, _ = fits
    fixture = conversation(root, fitted, None)
    _refresh_focus(fixture.repository, "chain-session", AgentFocus(kind="node", id="", run_id=selected, label="Model"))
    alone = check(root, fitted, selected, session_id=None)["sensitivity_options"]
    assert {offer["workflow"]["target"]["run_id"] for offer in alone} == {fitted}
    for session in (MAIN, "chain-session", "no-such-session"):
        assert check(root, fitted, selected, session_id=session)["sensitivity_options"] == alone
    _refresh_focus(fixture.repository, MAIN, AgentFocus(kind="node", id="", run_id=fitted, label="Model"))
    assert check(root, fitted, selected)["sensitivity_options"] == alone


def test_the_same_data_is_found_by_its_registered_content_only(fits):
    root, selected, fitted, other = fits
    assert same_dataset_in(root, fitted, CLEANED, selected) == CLEANED
    assert same_dataset_in(root, fitted, CLEANED, other) is None
    assert same_dataset_in(root, fitted, "stage:absent", selected) is None
    assert same_dataset_in(root, fitted, CLEANED, "absent-run") is None


def test_the_run_of_a_plan_step_holds_the_same_data_under_another_history(fits):
    root, selected, _, _ = fits
    fixture = conversation(root, selected, selected)
    before = {path.name for path in (root / "runs").iterdir()}
    confirm(fixture, call(fixture, "run_operation", {
        "operation_id": "operation.multi_step", "target": {"run_id": selected, "node_ref": CLEANED},
        "changes": {"steps": [{"step_id": "fit", "operation_id": "model.ols", "spec": {
            "outcome": "response", "predictors": ["dose", "weight"]}}]}}).output)
    [produced] = {path.name for path in (root / "runs").iterdir()} - before
    history = [read_node_index(root / "runs" / run)[CLEANED]["node_hash"] for run in (selected, produced)]
    assert history[0] != history[1]
    offered = check(root, produced, selected)["sensitivity_options"]
    assert offered and all(offer["workflow"]["target"] == {"run_id": selected, "node_ref": CLEANED} for offer in offered)
    assert propose(fixture, offered[0]).ok


def test_runs_without_registered_content_are_never_taken_for_the_same_data(fits, monkeypatch):
    root, selected, fitted, _ = fits
    located = graph.locate_source

    def without_content(*args, **kwargs):
        run_root, found, node, artifact, path = located(*args, **kwargs)
        return run_root, found, node, {key: value for key, value in artifact.items() if key != "sha256"}, path

    monkeypatch.setattr(graph, "locate_source", without_content)
    assert same_dataset_in(root, fitted, CLEANED, selected) is None
    conversation(root, fitted, fitted)
    offered = check(root, fitted, selected)["sensitivity_options"]
    assert offered and all(offer["workflow"]["target"]["run_id"] == fitted and "needs" not in offer for offer in offered)

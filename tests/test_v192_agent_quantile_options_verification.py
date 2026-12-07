"""A fit's model_options are part of its frozen scientific binding, so a plan that declares them can be verified.

dev5 quantile (2026-12-07): the approved plan named quantiles and bootstrap_reps; the executed branch_spec dropped
model_options and the requirement stayed model_scientific_spec_changed, so delivery could never pass.
"""
import asyncio
import hashlib
from copy import deepcopy

import numpy as np
import pandas as pd
import pytest

OPTIONS = {"quantiles": [0.25, 0.5, 0.75], "bootstrap_reps": 20, "random_state": 7}


@pytest.fixture(scope="module")
def quantile_fit(tmp_path_factory):
    from tests import test_read_only_analysis as sample

    rng = np.random.default_rng(11)
    training = rng.binomial(1, 0.5, 200)
    frame = pd.DataFrame({"training": training,
                          "earnings": 30 + 2 * training + (5 + 3 * training) * rng.normal(size=200)})
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(sample, "_frame", lambda: frame)
        runtime = sample._Fixture(tmp_path_factory.mktemp("quantile-options"))
    fit = {"step_id": "fit", "operation_id": "model.genesis", "spec": {
        "model_family": "quantile_regression", "model_options": deepcopy(OPTIONS),
        "branches": [{"branch_id": "main", "outcome": "earnings", "predictors": ["training"]}]}}
    mean = {"step_id": "mean", "operation_id": "model.genesis", "spec": {
        "model_family": "ols", "branches": [{"branch_id": "main", "outcome": "earnings", "predictors": ["training"]}]}}
    report = {"step_id": "report", "operation_id": "report.compose", "depends_on": ["fit", "mean"],
              "spec": {"sections": ["models"]}}
    pending = runtime.propose([fit, mean, report])
    proposal = runtime.orchestrator.proposal_store.latest_revision(pending["proposal"]["proposal_id"])
    record = runtime.orchestrator.confirm_proposal(proposal.proposal_id, revision=proposal.revision,
        fingerprint=proposal.fingerprint, actor_type="user", current_context_fingerprint=sample.FINGERPRINT,
        current_active_head_run_id=runtime.run_id)
    record = asyncio.run(runtime.orchestrator.execute_confirmed_operation(record.record_id,
        project_root=runtime.project_root, current_context_fingerprint=sample.FINGERPRINT,
        current_active_head_run_id=runtime.run_id))
    assert record.status == "completed", record.error
    branch = record.outputs["workflow_state"]["steps"]["fit"]["model_branches"][0]
    digest = hashlib.sha256((runtime.project_root / "runs" / runtime.run_id / "data.csv").read_bytes()).hexdigest()
    return runtime, record, {"run_id": branch["run_id"], "artifact_id": branch["model_id"]}, digest


def _ref(record, step_id):
    branch = record.outputs["workflow_state"]["steps"][step_id]["model_branches"][0]
    return {"run_id": branch["run_id"], "artifact_id": branch["model_id"]}


def _verify(quantile_fit, declaration):
    from workbench.agent.completion import _Products
    from workbench.agent.plan_criteria import _model_output

    runtime, record, ref, digest = quantile_fit
    return _model_output(_Products(runtime.project_root), {"operation": declaration}, record,
                         record.outputs["workflow_state"]["steps"]["fit"], [ref],
                         {"run_id": runtime.run_id, "artifact_id": runtime.artifact_id, "sha256": digest},
                         {"fit": declaration})


def test_executed_model_options_are_frozen_in_the_branch_spec(quantile_fit):
    _, record, _, _ = quantile_fit
    branch = record.outputs["workflow_state"]["steps"]["fit"]["model_branches"][0]
    assert branch["branch_spec"]["model_options"] == OPTIONS


def test_a_declaration_with_the_executed_options_is_verified(quantile_fit):
    _, record, ref, _ = quantile_fit
    declaration = deepcopy(next(s for s in record.changes["steps"] if s["step_id"] == "fit"))
    verified = _verify(quantile_fit, declaration)
    assert [item["artifact_id"] for item in verified] == [ref["artifact_id"]]


def test_a_declaration_with_other_quantiles_is_a_changed_specification(quantile_fit):
    _, record, _, _ = quantile_fit
    declaration = deepcopy(next(s for s in record.changes["steps"] if s["step_id"] == "fit"))
    declaration["spec"]["model_options"]["quantiles"] = [0.1, 0.5, 0.9]
    with pytest.raises(ValueError, match="scientific_spec_changed"):
        _verify(quantile_fit, declaration)


def test_a_quantile_primary_with_a_mean_comparison_completes_the_outcome_family_playbook(quantile_fit):
    """No playbook bound a quantile fit before: it served continuous outcomes, whose default OLS another playbook
    owns, so every quantile analysis stayed partial with no_eligible_primary."""
    from tests.test_agent_plan_criteria import approved_plan, requirement
    from workbench.agent.delivery import delivery_check

    runtime, record, _, digest = quantile_fit
    state = record.outputs["workflow_state"]["steps"]
    report = {"run_id": runtime.run_id, "artifact_id": next(
        a for a in state["report"]["artifact_ids"] if a.endswith("_html"))}
    steps = {s["step_id"]: s for s in record.changes["steps"]}
    definitions = [{**requirement({k: deepcopy(steps[i][k]) for k in ("step_id", "operation_id", "spec")}), "id": i}
                   for i in ("fit", "mean")]
    contract = {"scope": "analysis", "playbooks": ["outcome_family"], "source": {
        "run_id": runtime.run_id, "artifact_id": runtime.artifact_id, "sha256": digest}, "requirements": definitions}
    evidence = {"models": [_ref(record, "fit")], "sensitivity": [_ref(record, "mean")], "report": report,
                "requirements": [{"requirement_id": i, "operation_record_id": record.record_id,
                                  "workflow_step_id": i, "artifacts": [_ref(record, i)]} for i in ("fit", "mean")]}
    plan, _ = approved_plan(runtime.project_root, contract, evidence)
    checked = delivery_check(runtime.project_root, plan)
    assert not [item for item in checked["missing"] if item.startswith("outcome_family:")], checked["missing"]
    assert checked["criteria_verification"]["status"] == "requirements_met", checked["criteria_verification"]

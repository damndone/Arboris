"""An empty model_options mapping declares no setting, so it matches a fit whose frozen spec records none.

exp-lane-80b22207 collinear.open.1 (2026-12-08): the approved step and the executed step both carried
"model_options": {}, the frozen branch spec omitted the empty mapping, and the requirement stayed
model_scientific_fields_unverified until the 60-request cap.
"""
import asyncio
import hashlib
from copy import deepcopy

import numpy as np
import pandas as pd
import pytest


@pytest.fixture(scope="module")
def empty_options_fit(tmp_path_factory):
    from tests import test_read_only_analysis as sample

    rng = np.random.default_rng(5)
    price = rng.uniform(1, 10, 120)
    frame = pd.DataFrame({"price": price, "demand": 50 - 3 * price + rng.normal(size=120)})
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(sample, "_frame", lambda: frame)
        runtime = sample._Fixture(tmp_path_factory.mktemp("empty-options"))
    spec_level = {"step_id": "spec_level", "operation_id": "model.genesis", "spec": {
        "model_family": "ols", "model_options": {},
        "branches": [{"branch_id": "main", "outcome": "demand", "predictors": ["price"]}]}}
    branch_level = {"step_id": "branch_level", "operation_id": "model.genesis", "spec": {
        "model_family": "ols",
        "branches": [{"branch_id": "main", "outcome": "demand", "predictors": ["price"], "model_options": {}}]}}
    pending = runtime.propose([spec_level, branch_level])
    proposal = runtime.orchestrator.proposal_store.latest_revision(pending["proposal"]["proposal_id"])
    record = runtime.orchestrator.confirm_proposal(proposal.proposal_id, revision=proposal.revision,
        fingerprint=proposal.fingerprint, actor_type="user", current_context_fingerprint=sample.FINGERPRINT,
        current_active_head_run_id=runtime.run_id)
    record = asyncio.run(runtime.orchestrator.execute_confirmed_operation(record.record_id,
        project_root=runtime.project_root, current_context_fingerprint=sample.FINGERPRINT,
        current_active_head_run_id=runtime.run_id))
    assert record.status == "completed", record.error
    digest = hashlib.sha256((runtime.project_root / "runs" / runtime.run_id / "data.csv").read_bytes()).hexdigest()
    return runtime, record, digest


def _verify(fit, step_id, declaration):
    from workbench.agent.completion import _Products
    from workbench.agent.plan_criteria import _model_output

    runtime, record, digest = fit
    branch = record.outputs["workflow_state"]["steps"][step_id]["model_branches"][0]
    ref = {"run_id": branch["run_id"], "artifact_id": branch["model_id"]}
    return ref, _model_output(_Products(runtime.project_root), {"operation": declaration}, record,
                              record.outputs["workflow_state"]["steps"][step_id], [ref],
                              {"run_id": runtime.run_id, "artifact_id": runtime.artifact_id, "sha256": digest},
                              {step_id: declaration})


def _executed(record, step_id):
    return deepcopy(next(s for s in record.changes["steps"] if s["step_id"] == step_id))


def _with_executed_step(fit, step_id, change):
    runtime, record, digest = fit
    record = deepcopy(record)
    step = next(s for s in record.changes["steps"] if s["step_id"] == step_id)
    change(step)
    return (runtime, record, digest), _executed(record, step_id)


def test_the_frozen_spec_records_no_empty_options(empty_options_fit):
    _, record, _ = empty_options_fit
    for step_id in ("spec_level", "branch_level"):
        assert _executed(record, step_id)["spec"] != {}
        branch = record.outputs["workflow_state"]["steps"][step_id]["model_branches"][0]
        assert "model_options" not in branch["branch_spec"]


@pytest.mark.parametrize("step_id", ["spec_level", "branch_level"])
def test_the_executed_empty_options_declaration_is_verified(empty_options_fit, step_id):
    _, record, _ = empty_options_fit
    ref, verified = _verify(empty_options_fit, step_id, _executed(record, step_id))
    assert [item["artifact_id"] for item in verified] == [ref["artifact_id"]]


@pytest.mark.parametrize("where,refusal", [("spec", "model_scientific_spec_changed"),
                                           ("branch", "model_scientific_fields_unverified")])
def test_a_declared_option_the_fit_did_not_record_is_refused(empty_options_fit, where, refusal):
    """A step-level option is part of the recorded form, so a record without it is a changed fit; a branch-level
    option is not recorded at all, so it cannot be verified."""
    def declare(step):
        holder = step["spec"] if where == "spec" else step["spec"]["branches"][0]
        holder["model_options"] = {"covariance": "robust"}
    fit, declaration = _with_executed_step(empty_options_fit, "spec_level", declare)
    with pytest.raises(ValueError, match=refusal):
        _verify(fit, "spec_level", declaration)


@pytest.mark.parametrize("value", [[], "", None, 0])
def test_other_empty_values_are_not_treated_as_absent(empty_options_fit, value):
    fit, declaration = _with_executed_step(empty_options_fit, "spec_level",
                                           lambda step: step["spec"].__setitem__("model_options", value))
    with pytest.raises(ValueError, match="model_scientific_fields_unverified"):
        _verify(fit, "spec_level", declaration)

"""The outcome_family playbook against real Logit and Probit fits, not hand-built payloads.

binary_logit.open.r1 (501cdda6 round, 2026-11-08): the Agent fitted Logit and a Probit
comparison, and the gate still reported no distinct sensitivity fit for 40 requests,
because these fits write no point_estimation_fingerprint. The unit fixtures had one.
"""
import hashlib

import numpy as np
import pandas as pd
import pytest

from workbench.agent import completion
from workbench.agent.completion_outcome import OUTCOME_FAMILY
from workbench.orchestrator import run_workflow
from workbench.projects import create_project

DISTINCT = f"{OUTCOME_FAMILY}:sensitivity:distinct_point_estimation"


@pytest.fixture(scope="module")
def fits(tmp_path_factory):
    root = tmp_path_factory.mktemp("outcome-real")
    rng = np.random.default_rng(20261108)
    income = rng.normal(50, 15, 600)
    age = rng.integers(22, 70, 600)
    owns = (rng.random(600) < 1 / (1 + np.exp(-(-3 + 0.06 * income)))).astype(int)
    source = root / "binary.csv"
    pd.DataFrame({"owns_home": owns, "income_k": income, "age": age}).to_csv(source, index=False)
    project = create_project(root, "outcome")
    runs = {}
    for name, model_type in (("logit", "logit"), ("probit", "probit"), ("logit_again", "logit")):
        outcome = run_workflow(project.root, [source], mode="auto", model_type=model_type,
                               y="owns_home", x=["income_k", "age"])
        assert outcome["status"] == "completed", outcome
        runs[name] = {"run_id": outcome["run_id"], "artifact_id": f"{model_type}_1"}
    data = project.root / "runs" / runs["logit"]["run_id"] / "processed/cleaned_dataset.parquet"
    contract = {"playbooks": [OUTCOME_FAMILY], "source": {
        "run_id": runs["logit"]["run_id"], "artifact_id": "cleaned_dataset",
        "sha256": hashlib.sha256(data.read_bytes()).hexdigest()}}
    return project.root, contract, runs


def test_a_probit_comparison_is_a_distinct_point_estimation(fits):
    root, contract, runs = fits
    evidence = {"models": [runs["logit"]], "sensitivity": [runs["probit"]]}
    assert DISTINCT not in completion.evaluate(root, contract, evidence)["missing"]


def test_the_models_the_agent_named_together_bind_logit_primary_and_probit_comparison(fits):
    # The recorded update_plan put both fits under models.
    root, contract, runs = fits
    evidence, _ = completion.derive_evidence(root, contract, {"models": [runs["logit"], runs["probit"]]})
    assert evidence["models"] == [runs["logit"]] and runs["probit"] in evidence["sensitivity"]
    result = completion.evaluate(root, contract, evidence)
    assert DISTINCT not in result["missing"]
    assert f"{OUTCOME_FAMILY}:diagnostics:computed_and_model_bound" not in result["missing"]


def test_refitting_the_same_specification_is_not_a_comparison(fits):
    root, contract, runs = fits
    evidence = {"models": [runs["logit"]], "sensitivity": [runs["logit_again"]]}
    assert DISTINCT in completion.evaluate(root, contract, evidence)["missing"]


def test_the_repair_names_the_rerun_to_another_serving_family(fits):
    # The prepared options here are new specifications (model.genesis), which that project refused.
    root, contract, runs = fits
    result = completion.evaluate(root, contract, {"models": [runs["logit"]]}, suggest=True, options=True)
    repair = next(step for step in result["repair_steps"] if step["reason"] == "no_distinct_sensitivity_fit")
    assert "model.rerun" in repair["action"] and "probit" in repair["action"] and "logit," not in repair["action"]

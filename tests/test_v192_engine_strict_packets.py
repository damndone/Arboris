"""Versioned packets keep their family contract and reruns keep both admission checks."""
from pathlib import Path

import pytest

from workbench.artifacts import read_json, write_json
from workbench.contracts.common.envelope import ContractError
from workbench.contracts.model.family import MODEL_FAMILY_CONTRACTS
from workbench.contracts.model.result_versions import LEGACY_FAST, VERSIONS_KEY
from workbench.contracts.model.v186_model_families import (
    MultinomialResultContract,
    OrdinalResultContract,
    QuantileRegressionResultContract,
)
from workbench.model_options import ModelOptionsError
from workbench.orchestrator import run_workflow
from workbench.projects import create_project
from workbench.services import execution_profile
from workbench.services.run_service import _submit_run

FAMILIES = Path(__file__).parent / "fixtures/v186_families/families.csv"


@pytest.mark.parametrize(("family", "outcome", "options", "contract"), [
    ("ordinal_logit", "rating", {}, OrdinalResultContract),
    ("multinomial_logit", "choice", {}, MultinomialResultContract),
    ("quantile_regression", "y", {"quantiles": [0.5], "bootstrap_reps": 0}, QuantileRegressionResultContract),
])
def test_persisted_family_contract_round_trips_and_refuses_invalid_versions(tmp_path, family, outcome, options, contract):
    project = create_project(tmp_path, family).root
    for selection, versioned in (({"estimation_engine": "v1"}, False), ({}, True)):
        result = run_workflow(
            project, [FAMILIES], mode="auto", model_type=family, y=outcome, x=["x1"],
            model_options=options, **selection,
        )
        assert result["status"] == "completed", result
        path = project / "runs" / result["run_id"] / "model_results" / f"{family}_1.json"
        packet = read_json(path)
        assert (VERSIONS_KEY in packet) == (versioned or len(MODEL_FAMILY_CONTRACTS[family].method_versions) > 1)
        assert contract.from_dict(packet).to_dict() == packet

    versions = packet[VERSIONS_KEY]
    for invalid in (
        None, {}, {**versions, "numerical_engine_version": "unknown"},
        {"requested_engine_version": LEGACY_FAST, "numerical_engine_version": LEGACY_FAST, "inference_policy_version": "v1"},
        {**versions, "inference_policy_version": "future"},
        {**versions, "unknown_field": "v1"},
        {"requested_engine_version": "v2", "numerical_engine_version": "v1", "inference_policy_version": "v1"},
    ):
        with pytest.raises(ContractError):
            contract.from_dict({**packet, VERSIONS_KEY: invalid})
    with pytest.raises(ContractError, match="unknown"):
        contract.from_dict({**packet, "extra_result_field": 3})
    with pytest.raises(ContractError, match="missing"):
        contract.from_dict({key: value for key, value in packet.items() if key != "validation"})


@pytest.mark.parametrize(("family", "expected"), [
    ("linear_mixed_effects", "LMM_FROZEN_CONTAINMENT_REQUIRED"),
    ("ols", "INFERENCE_POLICY_VERSION_UNAVAILABLE"),
])
def test_child_refusals_keep_containment_priority_and_validate_saved_policy(tmp_path, monkeypatch, family, expected):
    monkeypatch.delenv("WORKBENCH_EXECUTION_PROFILE", raising=False)
    monkeypatch.setattr(execution_profile, "_profile", None)
    project = create_project(tmp_path, "child").root
    options = {}
    if family == "linear_mixed_effects":
        options = {
            "subject_id": "participant_id", "time": "week", "group": "arm",
            "fit_method": "reml", "random_slope": False,
        }
    form = {"model_type": family, "y": "y", "x": "x", "model_options": options}
    saved = {"requested_engine_version": "v1", "numerical_engine_version": "v1", "inference_policy_version": "future"}

    parent = project / "runs" / "parent"
    parent.mkdir()
    record = {"form": form, VERSIONS_KEY: {"fit": saved}}
    write_json(parent / "run_inputs.json", record)
    with pytest.raises(ModelOptionsError) as refusal:
        _submit_run(
            project, form=form, upload_bytes=b"x,y\n1,1\n", upload_filename="data.csv",
            started_at="2026-11-20T00:00:00Z", rerun_of="parent", from_node="model:fit",
            op_overrides={"numerical_engine_version": "v1"},
        )

    assert refusal.value.code == expected
    assert list((project / "runs").iterdir()) == [parent]
    assert read_json(parent / "run_inputs.json") == record

"""Public registration and execution of the opt-in finite Logit contrast."""
from pathlib import Path

import pytest

from workbench.artifacts import read_json
from workbench.contracts.model.inference_kernel import kernel_relative_path
from workbench.orchestrator import run_workflow
from workbench.postestimation.core import PostestimationRefusal
from workbench.postestimation.registry import COMPLETED_RUN_ORACLES, VALIDATED, run_operation
from workbench.projects import create_project
from workbench.services.operation_catalog import operation_catalog


def test_all_admitted_pairs_have_an_oracle():
    assert all(cases or pair in COMPLETED_RUN_ORACLES for pair, cases in VALIDATED.items())


def test_manual_catalog_publishes_a_numeric_delta():
    catalog = operation_catalog()
    operation = next(item for item in catalog["operations"] if item["id"] == "postestimation.discrete_change")
    assert operation["field_hints"]["delta"] == {"control": "number", "required": True}
    assert operation["spec_schema"]["required"] == ["model_ref", "variable", "delta"]
    assert operation["group"] == "check"
    assert operation["execution"] == {"kind": "workflow", "method": "POST", "path": "/operations/run"}


@pytest.fixture(scope="module")
def owner(tmp_path_factory):
    project = create_project(tmp_path_factory.mktemp("discrete-change"), "binary")
    source = Path(__file__).parent / "fixtures/postestimation/data.csv"
    fitted = run_workflow(project.root, [source], mode="auto", model_type="logit", y="yb", x=["x1", "x2", "x3"])
    assert fitted["status"] == "completed", fitted
    root = project.root / "runs" / fitted["run_id"]
    return root, read_json(root / kernel_relative_path("logit_1"))


def test_projected_visit_reads_the_completed_model_owner(owner):
    from workbench.postestimation.comparison_data import visit_completed_model_sample

    root, kernel = owner
    columns = set()
    outcome, labels, nobs = visit_completed_model_sample(root, kernel, lambda frame: columns.add(tuple(frame.columns)))
    assert (outcome, nobs) == ("yb", kernel["nobs"])
    assert columns == {("yb", "x1", "x2", "x3")}
    assert isinstance(labels, dict)


@pytest.mark.parametrize(("delta", "estimate", "std_error"), [
    (1, 0.14300969380761860, 0.01917449920282335),
    (-0.5, -0.08298604819255670, 0.01259964621104803),
    (0, 0, 0),
])
def test_registered_contrast_matches_base_r(request, owner, delta, estimate, std_error):
    # Reference program: 2026-11-29-v1.9.2-estimation-logit-finite-change.md.
    assert request.node.nodeid.split("[")[0] == COMPLETED_RUN_ORACLES["logit", "discrete_change"]
    root, kernel = owner
    result = run_operation("discrete_change", [kernel], {"variable": "x1", "delta": delta}, {"run_root": root})
    assert result["operation"] == "discrete_change"
    assert (result["model_run_id"], result["model_id"], result["nobs"]) == (root.name, "logit_1", kernel["nobs"])
    assert (result["variable"], result["delta"], result["at"], result["scale"]) == (
        "x1", delta, "observed_average", "response_probability")
    assert result["estimate"] == pytest.approx(estimate, rel=0, abs=1e-10)
    assert result["std_error"] == pytest.approx(std_error, rel=0, abs=1e-10)


def test_registered_contrast_refuses_wrong_population_or_missing_owner(owner):
    root, kernel = owner
    spec = {"variable": "x1", "delta": 1}
    with pytest.raises(PostestimationRefusal, match="ESTIMATION_DATA_UNAVAILABLE"):
        run_operation("discrete_change", [kernel], spec)
    with pytest.raises(PostestimationRefusal, match="MODEL_BINDING_CHANGED"):
        run_operation("discrete_change", [kernel], {**spec, "model_run_id": "other"}, {"run_root": root})
    with pytest.raises(PostestimationRefusal, match="INVALID_SPEC"):
        run_operation("discrete_change", [kernel], {**spec, "at": "means"}, {"run_root": root})

"""Completed product Logit compared with an independent base R binomial GLM."""
from pathlib import Path

import numpy as np
import pytest

from workbench.artifacts import read_json
from workbench.contracts.model.inference_kernel import kernel_relative_path
from workbench.orchestrator import run_workflow
from workbench.projects import create_project


@pytest.fixture(scope="module")
def fitted(tmp_path_factory):
    project = create_project(tmp_path_factory.mktemp("finite-change"), "logit")
    source = Path(__file__).parent / "fixtures/postestimation/data.csv"
    outcome = run_workflow(project.root, [source], mode="auto", model_type="logit",
                           y="yb", x=["x1", "x2", "x3"])
    assert outcome["status"] == "completed", outcome
    root = project.root / "runs" / outcome["run_id"]
    return root, read_json(root / kernel_relative_path("logit_1"))


@pytest.mark.parametrize("increment,estimate,se", [
    (1, 0.1430096938076186, 0.019174499202823346),
    (-0.5, -0.0829860481925567, 0.012599646211048025),
    (0, 0, 0),
])
def test_logit_finite_change_r_oracle(fitted, increment, estimate, se):
    from workbench.estimation_v2.finite_change import logit_average_change

    out = logit_average_change(*fitted, variable="x1", increment=increment)
    np.testing.assert_allclose([out["estimate"], out["std_error"]], [estimate, se],
                               rtol=0, atol=1e-10)
    assert out["nobs"] == fitted[1]["nobs"]
    if increment == 0:
        assert out["estimate"] == out["std_error"] == 0


def test_logit_finite_change_refuses_foreign_coefficients(fitted):
    from workbench.estimation_v2.finite_change import logit_average_change

    root, kernel = fitted
    with pytest.raises(ValueError, match="MODEL_BINDING_CHANGED"):
        logit_average_change(root, dict(kernel, params=[1]*len(kernel["params"])),
                             variable="x1", increment=1)


@pytest.mark.parametrize("variable,increment,code", [
    ("x1", float("nan"), "INVALID_SPEC"),
    ("x1", True, "INVALID_SPEC"),
    ("Intercept", 1, "DESIGN_MISMATCH"),
    ("yb", 1, "DESIGN_MISMATCH"),
])
def test_logit_shift_refuses_invalid_input(fitted, variable, increment, code):
    from workbench.estimation_v2.finite_change import logit_average_change

    with pytest.raises(ValueError, match=code):
        logit_average_change(*fitted, variable=variable, increment=increment)


def test_missing_native_build_names_rebuild_command(fitted, tmp_path, monkeypatch):
    from workbench import native_build
    from workbench.estimation_v2.finite_change import library, logit_average_change

    library.cache_clear()
    monkeypatch.setattr(native_build, "default_output", lambda module: tmp_path)
    with pytest.raises(native_build.NativeBuildError, match="native/estimation/build.py"):
        logit_average_change(*fitted, variable="x1", increment=1)

import json
import math

import pytest

from workbench.orchestrator import run_workflow
from workbench.projects import create_project


@pytest.mark.parametrize("covariance", ["unadjusted", "robust"])
def test_public_poisson_small_slope_irr_is_per_unit(tmp_path, covariance):
    # A 100-unit increase doubles the group mean from one to two.
    source = tmp_path / "counts.csv"
    source.write_text("x,y\n" + "0,0\n0,2\n100,1\n100,3\n" * 25)
    project = create_project(tmp_path, "unit-ratio")
    run = run_workflow(project.root, [source], mode="auto", model_type="poisson",
                       y="y", x=["x"], estimation_engine="v2", covariance=covariance)
    root = project.root / "runs" / run["run_id"]
    assert run["status"] == "completed", (root / "errors.json").read_text()
    model = json.loads((root / "model_results/poisson_1.json").read_bytes())
    coefficient = model["coefficients"]["x"]
    expected = {
        "irr": round(2 ** (1 / 100), 4),
        "irr_ci_lower": round(math.exp(coefficient["ci_lower"]), 4),
        "irr_ci_upper": round(math.exp(coefficient["ci_upper"]), 4),
    }
    assert model["irr"]["x"] == expected
    assert {key: coefficient[key] for key in expected} == expected

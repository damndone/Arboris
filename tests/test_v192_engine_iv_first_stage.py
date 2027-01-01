"""Saved 2SLS owners can supply a separate robust first-stage coefficient table."""

import numpy as np
import pandas as pd
import pytest

from tests.test_agent_completion_iv import build_products
from workbench.contracts.model.result_versions import PROJECTED_HC_POLICY


@pytest.fixture(scope="module")
def owner(tmp_path_factory):
    project, contract, _ = build_products(tmp_path_factory.mktemp("first-stage-owner"))
    source = contract["source"]
    run = project / "runs" / source["run_id"]
    frame = pd.read_parquet(run / "processed/cleaned_dataset.parquet")
    return run, source, frame


def test_bound_first_stage_includes_every_term_and_hc0_joint_test(owner, monkeypatch):
    from workbench.services.iv_first_stage import compute_first_stage
    from workbench.econometrics import runner
    from workbench.estimation_v2 import iv

    def forbidden(*args, **kwargs):
        pytest.fail("a first-stage supplement must never refit the structural equation")

    monkeypatch.setattr(runner, "run_iv_2sls", forbidden)
    monkeypatch.setattr(iv, "fit_2sls_frame", forbidden)
    run, source, frame = owner
    original = {path: path.read_bytes() for path in (run / "iv_diagnostics.json",
                run / "model_results/iv_2sls_1.json", run / "model_results/iv_2sls_1.completion.json")}
    result = compute_first_stage(run, "iv_2sls_1", source, frame)
    [equation] = result["equations"]
    assert equation["dependent"] == "education"
    assert result["source"] == source
    assert result["nobs"] == len(frame)
    assert result["covariance"] == "HC0"
    assert result["inference_policy_version"] == PROJECTED_HC_POLICY
    assert result["strength_certified"] is False
    rows = equation["coefficients"]
    assert [r["term"] for r in rows] == ["Intercept", "experience", "near_college"]
    assert [r["role"] for r in rows] == ["intercept", "included_exogenous", "excluded_instrument"]
    z = np.column_stack((np.ones(len(frame)), frame[["experience", "near_college"]]))
    d = frame["education"].to_numpy()
    beta = np.linalg.lstsq(z, d, rcond=None)[0]
    scores = z * (d - z @ beta)[:, None]
    inverse = np.linalg.inv(z.T @ z)
    se = np.sqrt(np.diag(inverse @ (scores.T @ scores) @ inverse))
    np.testing.assert_allclose([r["estimate"] for r in rows], beta, rtol=1e-10)
    np.testing.assert_allclose([r["std_error"] for r in rows], se, rtol=1e-10)
    test = equation["excluded_instruments_test"]
    assert test["reference_distribution"] == "chi2(1)"
    assert test["statistic"] == pytest.approx((beta[-1] / se[-1]) ** 2)
    assert all(path.read_bytes() == raw for path, raw in original.items())


def test_first_stage_refuses_reordered_retained_rows_and_foreign_source(owner):
    from workbench.services.iv_first_stage import compute_first_stage
    from workbench.postestimation.core import PostestimationRefusal

    run, source, frame = owner
    with pytest.raises(PostestimationRefusal):
        compute_first_stage(run, "iv_2sls_1", source, frame.iloc[::-1])
    with pytest.raises(PostestimationRefusal):
        compute_first_stage(run, "iv_2sls_1", {**source, "run_id": "foreign"}, frame)


def test_each_endogenous_equation_uses_the_full_model_sample(tmp_path):
    import hashlib
    from pathlib import Path

    from workbench.orchestrator import run_workflow
    from workbench.projects import create_project
    from workbench.services.iv_first_stage import compute_first_stage

    frame = pd.read_csv(Path(__file__).parent / "fixtures/fast_engine_iv/data.csv")
    frame.loc[5, "y"] = np.nan
    path = tmp_path / "missing-outcome.csv"
    frame.to_csv(path, index=False)
    project = create_project(tmp_path, "multiple-first-stages")
    fit = run_workflow(project.root, [path], mode="auto", model_type="iv_2sls", y="y", x=["w"],
                       iv_endog=["d1", "d2"], iv_instruments=["z1", "z2"], covariance="robust")
    assert fit["status"] == "completed"
    run = project.root / "runs" / fit["run_id"]
    data = run / "processed/cleaned_dataset.parquet"
    source = {"run_id": run.name, "artifact_id": "cleaned_dataset", "sha256": hashlib.sha256(data.read_bytes()).hexdigest()}
    evidence = compute_first_stage(run, "iv_2sls_1", source, pd.read_parquet(data))
    assert evidence["nobs"] == len(frame) - 1
    assert [equation["dependent"] for equation in evidence["equations"]] == ["d1", "d2"]
    sample = frame.dropna()
    design = np.column_stack((np.ones(len(sample)), sample[["w", "z1", "z2"]]))
    for equation in evidence["equations"]:
        coefficients = np.linalg.lstsq(design, sample[equation["dependent"]], rcond=None)[0]
        np.testing.assert_allclose([row["estimate"] for row in equation["coefficients"]], coefficients, rtol=1e-9)
        assert equation["excluded_instruments_test"]["reference_distribution"] == "chi2(2)"

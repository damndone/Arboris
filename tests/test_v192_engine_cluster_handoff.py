"""B31 coverage at the native producer and the existing clustered product boundary."""
import json
import sys
from types import ModuleType

import numpy as np
import pytest

from workbench.inference import cluster_covariance_qr
from workbench.orchestrator import run_workflow
from workbench.projects import create_project
from workbench.services.results_service import read_model_results


@pytest.mark.parametrize("method", ["CR2", "CR3"])
def test_b12_contrast_covariance_df_and_effective_counts_share_the_requested_order(method):
    # Ask for a non-coefficient contrast first. Matrix dimensions alone cannot
    # identify these rows as model coefficients.
    x = np.column_stack([np.ones(8), [-4, 3, -1, 0, -2, 1, 0, 3]])
    labels = np.repeat([9, -5, 88, 21], 2)
    q, r = np.linalg.qr(x)
    y = np.arange(8.)
    residual = y - q @ (q.T @ y)
    c = np.array([[1, 2], [0, 1], [1, 0]])
    contrast_map = c @ np.linalg.inv(r)
    cov, df, diag = cluster_covariance_qr(q, contrast_map, residual, labels, method, return_diagnostics=True)
    assert diag["n_clusters"] == 4 and diag["working_target"] == "identity"
    effective = diag["effective_clusters"]
    assert len(set(effective)) == 3
    assert json.loads(json.dumps(effective, allow_nan=False)) == effective
    for row in range(len(c)):
        solo_cov, solo_df, solo = cluster_covariance_qr(
            q, contrast_map[row:row+1], residual, labels, method, return_diagnostics=True)
        assert solo["effective_clusters"] == [effective[row]]
        assert solo_cov[0, 0] == cov[row, row]
        if method == "CR2":
            assert solo_df[0] == df[row]
        else:
            assert solo_df is None and df is None


def test_saved_clustered_ols_replays_legacy_kernel_without_unmeasured_diagnostics(tmp_path):
    from test_inference_kernel import _kernel, _run, _staggered
    from test_v192_engine_versions import _rerun

    data = _staggered()
    root = _run(tmp_path, data, model_type="ols", y="y", x=["x1"], entity_col="id",
                time_col="year", covariance="clustered", estimation_engine="v1")
    child = _rerun(root, {})
    for run in (root, child):
        packet, = read_model_results(run)
        assert packet["numerical_engine_version"] == packet["inference_policy_version"] == "v1"
        kernel = _kernel(run, "ols_1")
        assert kernel["n_clusters"] == data["id"].nunique()
        assert kernel["df_method"] == "clusters_minus_one"
        for item in (packet, kernel):
            assert "effective_clusters" not in item
            assert "working_target" not in item
    for path in ("model_results/ols_1.json", "model_results/inference_kernels/ols_1.json"):
        assert (child / path).read_bytes() == (root / path).read_bytes()


def test_b12_installation_alone_cannot_publish_a_clustered_v2_ols(tmp_path, monkeypatch):
    from test_inference_kernel import _staggered

    project = create_project(tmp_path, "cluster-admission").root
    source = tmp_path / "input.csv"
    _staggered().to_csv(source, index=False)
    # The numerical BE module is installed. Model the precise registration state
    # under test even after a future RE adapter is admitted.
    implementation = ModuleType("workbench.estimation_v2")
    monkeypatch.setitem(sys.modules, implementation.__name__, implementation)
    outcome = run_workflow(project, [source], mode="auto", model_type="ols", y="y", x=["x1"],
                           entity_col="id", time_col="year", covariance="clustered", estimation_engine="v2")
    assert outcome["status"] == "failed"
    root = project / "runs" / outcome["run_id"]
    issues = json.loads((root / "errors.json").read_bytes())["issues"]
    issue, = [issue for issue in issues if issue["code"] == "ENGINE_VERSION_UNAVAILABLE"]
    assert issue["evidence"]["requested_engine_version"] == "v2"
    assert issue["evidence"]["model_type"] == "ols"
    assert not (root / "model_results/ols_1.json").exists()
    assert not (root / "model_results/inference_kernels/ols_1.json").exists()

"""OLS covariance honesty (v1.7 smoke finding).

The model editable schema, the rerun UI, and run_inputs.json all accepted
covariance = robust | clustered | unadjusted for plain OLS, but `_fit_ols`
hardcoded HC1 — a silent no-op that violates the explicit-only philosophy.
These tests pin the honest behavior: every accepted value changes the fitted
result (or fails closed), and the recorded decision reflects the actual
covariance plus whether the user chose it explicitly.
"""
import json

import numpy as np
import pandas as pd
import statsmodels.formula.api as smf

from workbench.artifacts import read_json
from workbench.orchestrator import run_workflow as _rw
from workbench.projects import create_project


def _noisy_csv(tmp_path):
    rng = np.random.default_rng(11)
    n = 120
    firm = np.repeat([f"f{i}" for i in range(12)], 10)
    x1 = rng.normal(size=n)
    # Heteroskedastic + firm-correlated noise so nonrobust / HC1 / clustered
    # standard errors genuinely differ.
    firm_effect = np.repeat(rng.normal(scale=1.5, size=12), 10)
    y = 1.0 + 2.0 * x1 + firm_effect + rng.normal(scale=np.abs(x1) + 0.3, size=n)
    frame = pd.DataFrame({"y": y, "x1": x1, "firm": firm})
    src = tmp_path / "d.csv"
    frame.to_csv(src, index=False)
    return src, frame


def _run_ols(tmp_path, name, **kwargs):
    src, frame = _noisy_csv(tmp_path)
    project = create_project(tmp_path, name)
    result = _rw(
        project.root, [src], mode="explicit", y="y", x=["x1"],
        model_type="ols", **kwargs,
    )
    run_root = project.root / "runs" / result["run_id"]
    return run_root, frame


def _oracle(frame):
    return smf.ols("y ~ x1", data=frame).fit()


def _primary(run_root):
    return read_json(run_root / "model_results" / "ols_1.json")


def _robust_se_dp(run_root):
    graph = json.loads((run_root / "graph.json").read_text())
    node = graph["nodes"]["model:ols_1"]
    for dp in node["decision_points"]:
        if dp["decision_id"] == "ols_default_robust_se":
            return dp
    raise AssertionError("ols_default_robust_se decision point missing")


def test_ols_default_covariance_stays_hc1(tmp_path):
    run_root, frame = _run_ols(tmp_path, "default")
    primary = _primary(run_root)
    assert primary["model_type"] == "ols_robust"
    oracle = _oracle(frame).get_robustcov_results(cov_type="HC1")
    se = dict(zip(oracle.model.exog_names, oracle.bse))
    assert abs(primary["coefficients"]["x1"]["std_error"] - se["x1"]) < 1e-10
    dp = _robust_se_dp(run_root)
    assert dp["selected"] == "HC1"
    assert dp["source"] == "system_default"


def test_ols_unadjusted_covariance_is_honored(tmp_path):
    run_root, frame = _run_ols(tmp_path, "unadj", covariance="unadjusted")
    primary = _primary(run_root)
    assert primary["model_type"] == "ols"
    oracle = _oracle(frame)
    assert abs(primary["coefficients"]["x1"]["std_error"] - oracle.bse["x1"]) < 1e-10
    dp = _robust_se_dp(run_root)
    assert dp["selected"] == "nonrobust"
    assert dp["source"] == "user_explicit"


def test_ols_clustered_covariance_uses_entity_col(tmp_path):
    run_root, frame = _run_ols(
        tmp_path, "clustered", covariance="clustered", entity_col="firm",
    )
    primary = _primary(run_root)
    assert primary["model_type"] == "ols_clustered"
    oracle = _oracle(frame).get_robustcov_results(
        cov_type="cluster", groups=frame["firm"],
    )
    se = dict(zip(oracle.model.exog_names, oracle.bse))
    assert abs(primary["coefficients"]["x1"]["std_error"] - se["x1"]) < 1e-10
    dp = _robust_se_dp(run_root)
    assert dp["selected"] == "clustered"
    assert dp["source"] == "user_explicit"


def test_clustered_rerun_replaces_verified_parent_options_without_changing_the_fit(tmp_path):
    from tests.test_rerun_service import _model_node, _wait_terminal, _workbench_context, client
    from workbench.agent.context_tools_support.model_tools import _read_requested_models
    from workbench.analysis_loop.preflight import validate_clustered_intent
    from workbench.analysis_loop.resolver import resolve_analysis_loop_inputs
    from workbench.services.rerun_service import RerunService, RerunSubmissionRequest

    source, frame = _noisy_csv(tmp_path)
    root = create_project(tmp_path, "bound_parent").root
    response = client.post("/runs", data={
        "project_root": str(root), "mode": "explicit", "model_type": "ols", "y": "y", "x": "x1",
        "covariance": "unadjusted", "model_options": json.dumps({"covariance": "unadjusted"}),
    }, files={"file": ("observations.csv", source.read_bytes(), "text/csv")})
    response.raise_for_status()
    parent = response.json()["run_id"]
    assert _wait_terminal(root, parent) == "completed"
    node = _model_node(root, parent)
    original = root / "runs" / parent
    payload = (original / "run_inputs.json").read_bytes()
    assert json.loads(payload)["form"]["model_options_binding"]
    parent_term = _primary(original)["coefficients"]["x1"]
    receipt, = _read_requested_models(original, ("x1", "absent"))
    selected, = receipt["coefficient_selectors"]
    assert selected == {"term": "x1", "result_id": parent_term["result_id"]}
    swapped = _primary(original)
    swapped["coefficients"]["x1"]["result_id"] = swapped["coefficients"]["Intercept"]["result_id"]
    assert "coefficient_selectors" not in _read_requested_models(original, ("x1",), results=[swapped])[0]
    resolved = resolve_analysis_loop_inputs(root, run_id=parent, cluster_variable="firm")
    intent = validate_clustered_intent(
        resolved.source, action_id="ols.use_clustered_covariance_v1",
        patch={"covariance": "clustered", "cluster_variable": "firm"},
        requested_result_id=selected["result_id"], cluster_values=resolved.cluster_values,
        model_row_ids=resolved.model_row_ids)
    assert intent.valid, intent.code
    rerun = RerunService(root).submit(RerunSubmissionRequest(
        source_run_id=parent, from_node=node, op_overrides=dict(intent.wire_patch),
        rerun_reason="agent_confirmed", rerun_from={"owner_run_id": parent, "op_node_id": node},
        workbench_context=_workbench_context(root, parent, node)))
    assert _wait_terminal(root, rerun.run_id) == "completed"
    child = root / "runs" / rerun.run_id
    inputs = read_json(child / "run_inputs.json")
    assert inputs["form"]["model_options"]["covariance"] == "clustered"
    assert inputs["confirmed_payload"] == inputs["executed_payload"]
    assert (original / "run_inputs.json").read_bytes() == payload
    result = _primary(child)
    assert result["covariance"] == "clustered" and result["entity_col"] == "firm"
    assert "coefficient_selectors" not in _read_requested_models(child, ("x1",))[0]
    assert result["covariance_evidence"]["cluster_count"] == frame["firm"].nunique()
    assert result["coefficients"]["x1"]["estimate"] == parent_term["estimate"]
    oracle = _oracle(frame).get_robustcov_results(cov_type="cluster", groups=frame["firm"])
    assert abs(result["coefficients"]["x1"]["std_error"] - oracle.bse[1]) < 1e-10


def test_ols_clustered_without_entity_field_fails_closed(tmp_path):
    run_root, _ = _run_ols(tmp_path, "noentity", covariance="clustered")
    manifest = read_json(run_root / "run_manifest.json")
    assert manifest["status"] in {"failed", "blocked"}
    errors = read_json(run_root / "errors.json")
    assert "OLS_CLUSTER_FIELD_MISSING" in json.dumps(errors)
    assert not (run_root / "model_results" / "ols_1.json").exists()

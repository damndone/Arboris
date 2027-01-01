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
from workbench.contracts.model.presentation import diagnostic_family, result_presentation
from workbench.contracts.model.result_envelope_registry import RESULT_ENVELOPE_DECLARATIONS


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


def test_ols_robust_covariance_stays_hc1(tmp_path):
    run_root, frame = _run_ols(tmp_path, "default", covariance="robust")
    primary = _primary(run_root)
    assert primary["model_type"] == "ols_robust"
    oracle = _oracle(frame).get_robustcov_results(cov_type="HC1")
    se = dict(zip(oracle.model.exog_names, oracle.bse))
    assert abs(primary["coefficients"]["x1"]["std_error"] - se["x1"]) < 1e-10
    dp = _robust_se_dp(run_root)
    assert dp["selected"] == "HC1"
    assert dp["source"] == "user_explicit"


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


def _clustered_frame() -> pd.DataFrame:
    rng = np.random.default_rng(7)
    rows = 120
    firm = np.repeat(np.arange(15), 8)
    rate_a = rng.normal(size=rows)
    outcome = 1.0 + 2.0 * rate_a + np.repeat(rng.normal(scale=1.5, size=15), 8) + rng.normal(size=rows)
    return pd.DataFrame({"outcome": outcome, "rate_a": rate_a, "rate_b": rng.normal(size=rows),
                         "wave": 1 + np.arange(rows) % 3, "size": 200 + np.arange(rows), "firm": firm})


def test_genesis_parameters_are_the_wizards_clustered_parameters():
    from workbench.contracts.model.family import MODEL_FAMILY_CONTRACTS

    branch = {"branch_id": "b", "outcome": "outcome", "predictors": ["rate_a"]}
    spec = {"model_family": "ols", "covariance": "clustered", "model_options": {"cluster": "firm"}, "branches": [branch]}
    params = MODEL_FAMILY_CONTRACTS["ols"].build_model_params(spec, branch, ["rate_a"], "clustered")
    assert params["covariance"] == "clustered" and params["entity_col"] == "firm"
    assert params["model_options"] == {"covariance": "clustered"}
    robust = MODEL_FAMILY_CONTRACTS["ols"].build_model_params(spec, branch, ["rate_a"], "robust")
    assert "entity_col" not in robust


def test_an_agent_clustered_fit_is_byte_identical_to_the_manual_clustered_fit(tmp_path):
    """model.genesis OLS clusters by a named column on the same path the GUI genesis wizard uses."""
    from tests.test_workflow_runtime import _compile, _uploaded_source
    from tests.workflow_fixtures import composed_plan
    from workbench.agent.workflow_runtime import _execute_model_genesis_branches

    frame = _clustered_frame()
    project, run_id, artifact_id, upload_sha = _uploaded_source(tmp_path / "agent", frame)
    steps = composed_plan()
    model_spec = next(step["spec"] for step in steps if step["operation_id"] == "model.genesis")
    model_spec.update(covariance="clustered", model_options={"cluster": "firm"},
                      branches=[{"branch_id": "m1", "outcome": "outcome", "predictors": ["rate_a"]}])
    draft = _compile((run_id, artifact_id), frame, workflow_id="wf-ols-clustered", steps=steps)
    model_step = next(step for step in draft.steps if step.operation_id == "model.genesis")
    result = _execute_model_genesis_branches(project, draft, {"artifact_id": artifact_id, "node_ref": "stage:source",
                                                               "sha256": upload_sha}, frame, model_step)
    [branch] = result.payload["branches"]
    agent = json.loads((project / "runs" / branch["run_id"] / "model_results" / "ols_1.json").read_text())

    source = tmp_path / "manual.csv"
    frame.to_csv(source, index=False)
    manual_project = create_project(tmp_path, "manual")
    manual_run = _rw(manual_project.root, [source], mode="explicit", model_type="ols", y="outcome",
                              x=["rate_a"], covariance="clustered", entity_col="firm")
    manual = json.loads((manual_project.root / "runs" / manual_run["run_id"] / "model_results" / "ols_1.json")
                        .read_text())
    assert agent["model_type"] == manual["model_type"] == "ols_clustered"
    assert agent["coefficients"] == manual["coefficients"]


RESIDUAL_TESTS = ("breusch_pagan", "durbin_watson", "jarque_bera", "cooks_distance")


def test_a_result_type_without_its_own_presentation_family_uses_its_declared_family():
    """Every OLS covariance variant gets the OLS residual diagnostics.
    
    dev18 dirty_data (2026-12-13): a clustered OLS fit wrote a diagnostic packet with only model_id, nobs and
    model_type, because its result type had no presentation entry, so its diagnostic family was "ols_clustered" and the
    residual tests were skipped without a word. The delivery gate then waited for diagnostics no operation could add.
    Residual diagnostics do not depend on the covariance estimator, so the clustered and HC1 packets must agree.
    """
    for model_type, declaration in RESULT_ENVELOPE_DECLARATIONS.items():
        policy = result_presentation(model_type)
        if policy.diagnostic_family or policy.diagnostic_family_field:
            continue
        assert diagnostic_family({"model_type": model_type}) == declaration.family, model_type


def test_clustered_ols_reports_the_same_residual_diagnostics_as_hc1(tmp_path):
    for name in ("c", "r"):
        (tmp_path / name).mkdir()
    clustered, _ = _run_ols(tmp_path / "c", "clustered", covariance="clustered", entity_col="firm")
    robust, _ = _run_ols(tmp_path / "r", "robust")
    packets = [read_json(run / "model_results" / "diagnostics_ols_1.json") for run in (clustered, robust)]
    assert packets[0]["model_type"] == "ols_clustered" and packets[1]["model_type"] == "ols_robust"
    for key in RESIDUAL_TESTS:
        assert packets[0][key] == packets[1][key], key
    assert 0 <= packets[0]["breusch_pagan"]["p_value"] <= 1
    assert packets[0]["cooks_distance"]["max"] > 0

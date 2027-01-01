"""New robust fits record the projection covariance policy; saved fits rerun under the policy they recorded."""
from dataclasses import replace

import pytest

from test_v192_engine_versions import _read, _rerun, analysis  # noqa: F401
from test_v192_estimation_poisson_workflow import fit_workflow
from workbench import estimation_v2
from workbench.contracts.model.family import MODEL_FAMILY_CONTRACTS
from workbench.contracts.model.result_envelope import project_result_evidence
from workbench.contracts.model.result_versions import PROJECTED_HC_POLICY, ResultVersionError, ResultVersions
from workbench.services.results_service import read_model_results

ESTIMATORS = {"ols": "HC1", "poisson": "HC0"}
BEFORE = {"ols": "v1", "poisson": "v2"}


def _offer(monkeypatch, estimators):
    for family, estimator in estimators.items():
        monkeypatch.setitem(MODEL_FAMILY_CONTRACTS, family,
                            replace(MODEL_FAMILY_CONTRACTS[family], projected_covariance=estimator))


@pytest.fixture
def asked(monkeypatch):
    seen = []
    for family, resolver in estimation_v2.FITTER_RESOLVERS.items():
        def recorded(ctx, resolver=resolver):
            seen.append(ctx.artifacts["_covariance_version"])
            return resolver(ctx)
        monkeypatch.setitem(estimation_v2.FITTER_RESOLVERS, family, recorded)
    return seen


@pytest.fixture
def fit(analysis, tmp_path):  # noqa: F811
    def run(family, **options):
        options = {"covariance": "robust", "estimation_engine": "v2", **options}
        if family == "ols":
            return analysis(**options)
        return fit_workflow(tmp_path, engine=options["estimation_engine"], covariance=options["covariance"])[1]
    return run


def _policy(root, family):
    receipt = _read(root, f"model_results/{family}_1.json")["estimation_engine_versions"]
    assert receipt == _read(root, "run_inputs.json")["estimation_engine_versions"][f"{family}_1"]
    public, = read_model_results(root)
    assert public["inference_policy_version"] == receipt["inference_policy_version"]
    return receipt["inference_policy_version"]


@pytest.mark.parametrize("family", ESTIMATORS)
def test_a_new_robust_fit_and_its_rerun_use_the_projection_policy(family, fit, asked, monkeypatch):
    _offer(monkeypatch, ESTIMATORS)
    root = fit(family)
    assert _policy(root, family) == PROJECTED_HC_POLICY and asked == [2]
    assert _policy(_rerun(root, {}), family) == PROJECTED_HC_POLICY and asked == [2, 2]
    assert f"Inference policy: {PROJECTED_HC_POLICY}" in (root / "reports/report.html").read_text()


@pytest.mark.parametrize("family", ESTIMATORS)
def test_a_saved_fit_reruns_under_its_own_policy_byte_for_byte(family, fit, asked, monkeypatch):
    _offer(monkeypatch, dict.fromkeys(ESTIMATORS))
    root = fit(family)
    _offer(monkeypatch, ESTIMATORS)
    child = _rerun(root, {})
    grandchild = _rerun(child, {})
    packet = (root / f"model_results/{family}_1.json").read_bytes()
    for run in (child, grandchild):
        assert (run / f"model_results/{family}_1.json").read_bytes() == packet
        assert _policy(run, family) == BEFORE[family]
    assert asked == [1, 1, 1]


def test_moving_a_saved_fit_to_the_v2_engine_is_a_new_choice(fit, asked, monkeypatch):
    _offer(monkeypatch, dict.fromkeys(ESTIMATORS))
    root = fit("ols", estimation_engine="v1")
    _offer(monkeypatch, ESTIMATORS)
    assert _policy(_rerun(root, {"numerical_engine_version": "v2"}), "ols") == PROJECTED_HC_POLICY
    assert asked == [2]


def test_model_based_errors_and_undeclared_families_keep_the_earlier_policy(fit, asked, monkeypatch):
    _offer(monkeypatch, {"poisson": "HC0", "ols": None})
    assert _policy(fit("poisson", covariance="unadjusted"), "poisson") == "v1"
    assert _policy(fit("ols"), "ols") == "v1"
    assert asked[-1] == 1


def test_the_policy_needs_the_engine_model_and_estimator_that_produced_it(monkeypatch):
    _offer(monkeypatch, ESTIMATORS)
    receipt = ResultVersions("v2", "v2", PROJECTED_HC_POLICY).as_dict()
    packet = {"model_id": "ols_1", "model": "ols", "model_type": "ols_robust", "engine": "arboris-estimation", "covariance_estimator": "HC1",
              "estimation_engine_versions": receipt}
    assert project_result_evidence(packet)["inference_policy_version"] == PROJECTED_HC_POLICY
    for change in ({"covariance_estimator": "HC0"}, {"engine": "statsmodels"}, {"model": "poisson"},
                   {"model_id": "iv_2sls_1"}, {"estimation_engine_versions": {**receipt, "requested_engine_version": "v1",
                                                                              "numerical_engine_version": "v1"}}):
        with pytest.raises(ResultVersionError):
            project_result_evidence({**packet, **change})


def test_rate_ratios_and_script_export_accept_either_poisson_policy(monkeypatch):
    from workbench.contracts.model.script_results import DEFAULT_SCRIPT_RESULT_LAYOUT
    from workbench.report_view_model import _count_ratio_view
    from workbench.script_export.builder import _export_covariance

    _offer(monkeypatch, ESTIMATORS)
    cell = {"estimate": .2, "std_error": .1, "ci_lower": .2 - 1.959963984540054 * .1,
            "ci_upper": .2 + 1.959963984540054 * .1, "source_id": "model_results.poisson_1.coefficients.x"}
    kernel = {"model_type": "poisson", "covariance_estimator": "HC0", "vcov_scope": "full",
              "reference_distribution": "z", "weights": "none"}
    for policy in ("v2", PROJECTED_HC_POLICY):
        receipt = ResultVersions("v2", "v2", policy).as_dict()
        packet = {"model_id": "poisson_1", "model_type": "poisson", "engine": "arboris-estimation",
                  "covariance_estimator": "HC0", "estimation_engine_versions": receipt,
                  "coefficients": {"x": cell}, "irr": {"x": {}}}
        assert set(_count_ratio_view(packet)) == {"x"}
        assert _export_covariance({}, packet, {"covariance": "robust"}, kernel, DEFAULT_SCRIPT_RESULT_LAYOUT,
                                  version_receipt=receipt) == "HC0"

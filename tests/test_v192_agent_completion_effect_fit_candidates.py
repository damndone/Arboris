"""Group-time fits remain visible without appointing primary or sensitivity specifications."""
from workbench.agent.completion import partial_notice, playbook_types
from workbench.agent.completion_effect_candidates import _group_time_contract


def test_registered_group_time_methods_have_an_independent_review_path():
    for method in ("sa_did", "cs_did"):
        assert _group_time_contract(method).family == method
        assert method not in playbook_types("panel")
    assert not _group_time_contract("panel_ols") and not _group_time_contract("ols")


def test_reader_can_review_observed_diagnostics_without_an_interim_report_or_scientific_pass():
    check = {"status": "partial", "missing": ["did:diagnostics:computed_and_model_bound", "report:registered_nonempty"],
             "effect_fit_candidates": [{"method": "cs_did", "diagnostic": {"observed": {"overlap": {"ps_min": 0.5,
                                                                                                   "ps_max": 0.5}}}},
                                       {"method": "sa_did", "diagnostic": {"observed": {"collinear_cells": 9}}}]}
    reader = partial_notice(check, "en")
    assert "cs_did (propensity-score overlap)" in reader and "sa_did (collinear cells)" in reader
    assert "joint pre-trends test" in reader and "interim report" not in reader
    assert "Fit the primary model" not in reader and "sensitivity comparison" in reader


def test_diagnostic_requires_branch_publication_and_agreement_with_the_registered_fit(tmp_path):
    import json
    from types import SimpleNamespace

    from workbench.agent.completion import _Products
    from workbench.agent.completion_effect_candidates import _diagnostic
    from workbench.artifacts import register_artifact

    run = tmp_path / "runs" / "fit"
    run.mkdir(parents=True)
    (run / "artifacts_index.json").write_text(json.dumps({"schema_version": 1, "artifacts": []}))
    data = run / "data.csv"
    data.write_text("y\n1\n")
    register_artifact(run, "data", data, "raw_data", "test", [])
    diagnostic = run / "cs_did.json"
    diagnostic.write_text(json.dumps({"available": True, "metadata": {"n_units": 12},
        "aggregations": {"simple": {"overall": 2.0, "overall_se": 0.25}},
        "diagnostics": {"omitted_cells": [], "overlap": {"ps_min": 0.3, "ps_max": 0.7}}}))
    register_artifact(run, "cs_did", diagnostic, "model_diagnostic", "test", ["data"])
    products = _Products(tmp_path)
    source = {"run_id": "fit", "artifact_id": "data"}
    source["sha256"] = products.load(source).sha256
    ref = {"run_id": "fit", "artifact_id": "cs_did_1"}
    model = {"nobs": 12, "coefficients": {"ATT": {"estimate": 2.0, "std_error": 0.25}}}
    args = products, source, ref
    proof = _group_time_contract("cs_did"), SimpleNamespace(target={"run_id": "other"}), {"artifact_ids": ["fit:cs_did"]}
    branch = {"artifact_ids": ["cs_did"]}
    assert _diagnostic(*args, model, *proof, branch)["observed"]["omitted_cells"] == 0
    assert _diagnostic(*args, {**model, "nobs": 24}, *proof, branch) is None
    assert _diagnostic(*args, {"nobs": 12, "coefficients": {"ATT": {"estimate": 3, "std_error": 0.25}}},
                       *proof, branch) is None
    assert _diagnostic(*args, model, *proof, {"artifact_ids": []}) is None

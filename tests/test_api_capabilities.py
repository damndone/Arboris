"""API coverage for the V1.5.4.1 capability manifest."""
from __future__ import annotations

import jsonschema
from fastapi.testclient import TestClient

# Importing these modules registers built-in model and imputation handlers.
import workbench.engine.stages.estimation  # noqa: F401
import workbench.engine.stages.imputation  # noqa: F401
from tests.contracts.test_schema_capabilities import SCHEMA
from workbench.api import app
from workbench.engine.capabilities import build_capabilities


def test_get_capabilities_matches_contract_schema():
    response = TestClient(app).get("/capabilities")

    assert response.status_code == 200
    jsonschema.validate(response.json(), SCHEMA)


def test_get_capabilities_returns_derived_manifest():
    response = TestClient(app).get("/capabilities")

    assert response.status_code == 200
    assert response.json() == build_capabilities()


def test_initial_models_omit_the_rerun_version_override():
    models = build_capabilities()["model_types"]
    for model in models:
        assert all(param["key"] != "numerical_engine_version" for param in model.get("params", ()))


def test_covariance_choices_do_not_leak_between_families():
    from workbench.lineage.op_contract import genesis_model_editor_schema

    for family in ("iv_2sls", "ols", "panel_ols"):
        _, controls = genesis_model_editor_schema(family, ("y", "x", "z"))
        options = next(p["options"] for p in controls if p["key"] == "covariance")
        values = [option["value"] if isinstance(option, dict) else option for option in options]
        assert ("clustered" in values) == (family != "iv_2sls")
        assert ("hc3" in values) == (family == "ols")


def test_rerun_models_separate_method_upgrades_from_engine_controls_without_changing_initial_forms():
    initial = build_capabilities()["model_types"]
    rerun = {model["key"]: model for model in build_capabilities(for_rerun=True)["model_types"]}
    control = {
        "key": "numerical_engine_version", "kind": "select", "label": "Numerical engine version",
        "required": False, "options": ["v1", "v2"],
    }
    typing = {
        "key": "column_types_version", "kind": "select", "label": "Column type rule",
        "required": False, "options": ["1", "2", "3", "4"],
    }
    from workbench import column_types

    assert tuple(typing["options"]) == column_types.CHOICES
    assert typing["options"][-1] == str(column_types.CURRENT)
    assert set(rerun) == {model["key"] for model in initial}
    for model in initial:
        assert not any(item["key"] in {"method_version", "numerical_engine_version", "column_types_version"} for item in model.get("params", ()))
        method = [{"key": "method_version", "kind": "select", "label": "Upgrade method version",
                   "required": False, "options": ["2"]}] if model["key"] in {"sa_did", "ordinal_logit", "cs_did", "dcdh"} else []
        if model["key"] == "auto":
            assert "params" not in rerun["auto"]
            continue
        saved = [{**item, "value": "robust"} if item["key"] == "covariance" and item["value"] == "hc3" else item
                 for item in model.get("params", ())]
        expected = {**model, "params": [*saved, *method, control, typing]} if "params" in model else model
        assert rerun[model["key"]] == expected
    assert build_capabilities()["model_types"] == initial


def test_did_model_nodes_offer_the_executable_rerun_override():
    from workbench.lineage.op_contract import resolve_operation_contract, validate_overrides

    for family in ("cs_did", "sa_did", "dcdh"):
        contract = resolve_operation_contract(stage="model", manifest={"requested_model_type": family})
        assert contract is not None
        control, = [option for option in contract.editable_schema if option["key"] == "numerical_engine_version"]
        assert control["options"] == ["v1", "v2"]
        for version in control["options"]:
            validate_overrides(contract, {"numerical_engine_version": version})


def test_the_capability_manifest_lists_imputation_methods_in_a_fresh_process():
    """MICE registers when its stage module is imported. The manifest once listed it only because some other
    module had imported that stage first; removing an unrelated import dropped imputation.mice from the
    Agent, the CLI and the manual catalog. The registry now loads its declarations when it is read."""
    import subprocess
    import sys
    from pathlib import Path

    backend = Path(__file__).resolve().parents[1] / "backend"
    code = ("from workbench.engine.capabilities import build_capabilities;"
            "print(','.join(e['key'] for e in build_capabilities(bootstrap_packs=False)['imputation_methods']))")
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True,
                            env={"PYTHONPATH": str(backend), "PATH": "/usr/bin:/bin"})
    assert result.stdout.strip() == "mice"

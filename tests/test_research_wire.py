"""Preserve selected source names when a subsequent contract displaces the schema."""
import json

import pytest

from jsonschema import Draft202012Validator

from tests.test_research_intents import DID
from tests.test_research_treatment import INTENT
from tests.test_v192_agent_request_projection import append_result, offered, setup
from workbench.research_intents import catalog


@pytest.fixture(autouse=True)
def _forms_kept_by_progressive_disclosure(monkeypatch):
    """The fit_ref, playbook and intent forms reach the model only under progressive disclosure, which keeps
    them until it is redesigned on the single workflow form (decisions.md, 2026-12-14)."""
    monkeypatch.setenv("WORKBENCH_AGENT_PROGRESSIVE", "1")


def test_first_contract_does_not_erase_the_column_bindings(tmp_path, monkeypatch):
    repo, registry, ask = setup(tmp_path, monkeypatch)
    cols = [{"name": key, "dtype": "float64", "hidden_stat": "discard-this-metadata" * 34}
            for key in ["day_1", "Day_2", "这周总额"]]
    append_result(repo, "chain", "inspect_data_schema", "source", {
        "owner_run_id": "owner", "op_node_id": "stage:cleaned", "data_schema": {"available": True, "columns": cols}})
    append_result(repo, "chain", "inspect_operation_contract", "contract", {"operation_id": "operation.multi_step"})
    request = ask("Compare the two groups using this dataset.", answered=False)
    schema = json.loads(next(m["content"] for m in request["messages"] if m.get("tool_call_id") == "source"))
    assert "result_ref" in schema
    assert schema["output"]["column_names"] == [c["name"] for c in cols], "Keep exact names through contract discovery"
    assert "discard-this-metadata" not in json.dumps(schema)
    declaration = offered(request)["run_operation"]
    assert "intent" in declaration["description"] and "source" in declaration["description"]
    assert all(item["id"] in str(declaration["parameters"]) for item in catalog())


def test_offered_roles_match_manual_and_mcp_even_before_the_first_call(tmp_path, monkeypatch):
    _, _, ask = setup(tmp_path, monkeypatch)
    params = offered(ask("Check the design.", answered=False))["run_operation"]["parameters"]
    run = Draft202012Validator(params)
    source = {"run_id": "data", "node_ref": "stage:source"}
    bindings = [DID, INTENT, {"design": "compare_means", "group": "g", "outcome": "y"},
                {"design": "iv_first_stage", "model_ref": "model:selected"},
                {"design": "synthetic_control", "outcome": "y", "unit": "id", "time": "year",
                 "treated_indicator": "treated", "post_indicator": "post"},
                {"design": "compare_binary_specs", "outcome": "y", "predictors": ["x"]}]
    examples = {item["design"]: item for item in bindings}
    for design in catalog():
        declaration = design["schema"]
        example = examples[design["id"]]
        run.validate({"source": source, "intent": example})
        invalid = [dict(example, unknown=True), *({k: v for k, v in example.items() if k != role}
                                                  for role in declaration["required"])]
        for args in invalid:
            assert not run.is_valid({"source": source, "intent": args}), "Publish the exact required role set"
    for change in ({"method": "auto"}, {"estimand": "other"}, {"covariates": "x"},
                   {"covariates": []}, {"covariates": ["x", "x"]}):
        assert not run.is_valid({"source": source, "intent": dict(INTENT, **change)})

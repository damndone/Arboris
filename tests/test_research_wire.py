"""Preserve selected source names when a subsequent contract displaces the schema."""
import json

from tests.test_v192_agent_request_projection import append_result, offered, setup
from workbench.research_intents import catalog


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

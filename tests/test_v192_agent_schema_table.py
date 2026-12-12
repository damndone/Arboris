"""One full ordered schema at the registered tool boundary, guarded on every send."""
import json

import pandas as pd
import pytest

from tests.test_v192_agent_column_variation import source
from tests.test_v192_agent_request_projection import setup, append_result
from workbench.agent.bounds import column_table, expand_column_table
from workbench.agent.context_tools import InspectDataSchemaRequest
from workbench.agent.context_tools_support.tool_specs import DATA_SCHEMA_BUDGET
from workbench.agent.period_check import column_names
from workbench.agent.tools import ToolContext, _json_size
from workbench.egress import EgressPolicy, save_policy


def _read(tmp_path, *, private=False, frame=None):
    if frame is None:
        frame = pd.DataFrame({f"field_{i}": [i, None, i] for i in range(84)} |
                             {"income_pre": [1, 2, 3], "income_post": [1, 1, 2], "region": ["East", "West", "East"]})
    if private:
        frame["ssn"] = [1, 1, 2]
    root, run, provider = source(tmp_path, frame)
    tool = next(t for t in provider.tool_definitions(chain_id="chain", session_id="chain")
                if t.tool_id == "inspect_data_schema")
    args = dict(request_id="inspect", run_id=run, node_id="stage:source", active_head_run_id=run)
    result = tool.handler(args, ToolContext(session_id="chain"))
    original = provider.inspect_data_schema(InspectDataSchemaRequest(
        request_id="inspect", owner_run_id=run, op_node_id="stage:source", active_head_run_id=run))
    return root, original, result


def test_budget_counts_on_the_addressed_table_without_losing_names(tmp_path, monkeypatch):
    from workbench.agent.context_tools_support import datasets

    frame = pd.DataFrame({f"indicator_{i:03}": [i, i + i % 2] for i in range(124)})
    _, direct, result = _read(tmp_path / "regular", frame=frame)
    assert all("distinct_non_null" not in c for c in direct["data_schema"]["columns"])
    assert result["inspected_address"] and _json_size(result) <= DATA_SCHEMA_BUDGET
    assert result["data_schema"]["columns"] == [[name, "int64", 1 + i % 2]
                                                for i, name in enumerate(frame)]
    monkeypatch.setattr(datasets, "DATA_SCHEMA_BUDGET", _json_size(result) - 1)
    _, _, smaller = _read(tmp_path / "limited", frame=frame)
    assert smaller["data_schema"]["column_fields"] == ["name", "dtype"]
    assert smaller["data_schema"]["columns"] == [[name, "int64"] for name in frame]


def test_schema_round_trip_restores_the_same_fields_and_order_for_local_consumers(tmp_path):
    _, original, result = _read(tmp_path)
    full = original["data_schema"]
    schema = result["data_schema"]
    assert schema["column_fields"] == ["name", "dtype", "distinct_non_null"]
    assert expand_column_table(schema) == full
    assert len(json.dumps(schema)) < len(json.dumps(full))
    assert column_names([{"role": "tool", "content": json.dumps(result)}]) == {c["name"] for c in full["columns"]}
    assert schema["columns"][-3:] == [["income_pre", "int64", None], ["income_post", "int64", 2],
                                     ["region", full["columns"][-1]["dtype"], None]]
    extended = {"columns": [dict(c, label="extra") for c in full["columns"]]}
    assert column_table(extended) is extended


def _wire(project, result, monkeypatch):
    sent = []

    def respond(bodies):
        sent.append(bodies[-1])
        return {"content": "Recorded."}, "stop"

    repo, _, ask = setup(project, monkeypatch, respond=respond)
    append_result(repo, "chain", "inspect_data_schema", "schema", result)

    def receive():
        index = len(sent)
        ask("Check the columns", answered=False)
        body = sent[index]
        return json.loads(next(m["content"] for m in body["messages"] if m.get("tool_call_id") == "schema"))
    return receive


def test_full_schema_then_compact_receipt_and_reapplied_sharing_policy(tmp_path, monkeypatch):
    root, _, result = _read(tmp_path)
    receive = _wire(root, result, monkeypatch)
    assert receive()["output"] == result
    later = receive()
    groups = later["output"]["column_names_by_distinct_non_null"]
    assert groups["2"] == ["income_post"] and groups["unspecified"] == ["income_pre", "region"]
    save_policy(root, EgressPolicy(columns={"income_post": "restricted"}))
    guarded = receive()["output"]["data_schema"]
    protected = next(c for c in guarded["columns"] if c["name"] == "income_post")
    assert protected.get("values_withheld") is True and "distinct_non_null" not in protected
    assert "column_fields" not in guarded


@pytest.mark.parametrize("malformed", [False, True])
def test_personal_name_detection_and_corrupt_column_metadata_are_guarded(tmp_path, monkeypatch, malformed):
    root, _, result = _read(tmp_path, private=True)
    if malformed:
        result["data_schema"]["columns"][-1].append("must stay local")
    guarded = _wire(root, result, monkeypatch)()["output"]["data_schema"]
    if malformed:
        assert guarded == {"available": False, "egress_withheld": True}
    else:
        private = next(c for c in guarded["columns"] if c["name"] == "ssn")
        assert private["values_withheld"] is True and "distinct_non_null" not in private

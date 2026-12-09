"""A result the model has not answered yet goes to it in full; only answered results shrink to a reference.

panel qr55-ask-bcb13c27-20261209: every result of 1500 characters or more, the newest included, was replaced
by {result_ref, detail}, so the model never saw a schema or a fit before reading it back: 147
inspect_operation_artifact and 59 inspect_request_details calls against 3 and 0 on v1.9.1, 623 requests
against 292, and 30 refusals from result_refs sent as operation records.
"""
import json

from tests.test_v192_agent_request_projection import append_result, setup
from workbench.agent.request_details import first_unseen_result
from workbench.egress import EgressPolicy, save_policy

SCHEMA = {"columns": [{"name": f"column_{i}", "dtype": "float64", "missing": i} for i in range(80)],
          "rows": 4096}


def _content(body, call_id):
    return next(m["content"] for m in body["messages"] if m.get("tool_call_id") == call_id)


def test_the_newest_result_reaches_the_model_whole(tmp_path, monkeypatch):
    repo, _, ask = setup(tmp_path, monkeypatch)
    append_result(repo, "chain", "inspect_data_schema", "schema", SCHEMA)
    received = json.loads(_content(ask("Which columns are there?", answered=False), "schema"))
    assert received["output"] == SCHEMA and "result_ref" not in received


def test_an_answered_result_shrinks_to_a_reference(tmp_path, monkeypatch):
    repo, _, ask = setup(tmp_path, monkeypatch)
    append_result(repo, "chain", "inspect_data_schema", "schema", SCHEMA)
    ask("Which columns are there?", answered=False)
    later = json.loads(_content(ask("Fit the model."), "schema"))
    assert later["result_ref"] and "column_79" not in json.dumps(later)


def test_a_whole_result_still_passes_the_egress_policy(tmp_path, monkeypatch):
    repo, _, ask = setup(tmp_path, monkeypatch)
    save_policy(tmp_path, EgressPolicy(columns={"column_7": "restricted"}))
    append_result(repo, "chain", "inspect_data_schema", "schema", SCHEMA)
    received = json.loads(_content(ask("Which columns are there?", answered=False), "schema"))
    restricted = next(c for c in received["output"]["columns"] if c["name"] == "column_7")
    assert restricted["values_withheld"] is True and "missing" not in restricted


def test_every_result_after_the_last_reply_is_unseen():
    messages = [{"role": "user"}, {"role": "assistant"}, {"role": "tool"}, {"role": "assistant"},
                {"role": "tool"}, {"role": "system"}, {"role": "tool"}]
    assert first_unseen_result(messages) == 4
    assert first_unseen_result([{"role": "user"}, {"role": "tool"}]) == 0

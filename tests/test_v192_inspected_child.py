"""Child contract lookups keep the requested specification and current authorization."""
import asyncio
from copy import deepcopy
import hashlib

import pytest

from tests.test_agent_context_tools import _write_project_run
from tests.test_v192_agent_request_projection import offered, setup
from tests.test_v192_agent_wire_contract_reuse import _append, _canonical, _receipt, as_published


@pytest.mark.parametrize("change", [None, "wrong_step", "wrong_version", "not_offered", "index_only"])
def test_child_lookup_round_trip_only_for_matching_inspection(tmp_path, monkeypatch, change):
    _write_project_run(tmp_path)
    repo, tools, ask = setup(tmp_path, monkeypatch)
    name = "test.evidence"
    args = {"run_id": "run-a", "node_id": "model:ols_1", "active_head_run_id": "run-a", "operation_id": name}
    call = {"tool_call_id": "lookup", "tool_id": "inspect_operation_contract", "arguments": args}
    result = asyncio.run(tools.execute(deepcopy(call), session_id="chain"))
    assert result.ok
    original = result.output
    vocabulary = original["contract"]["step_vocabulary"]
    assert name in vocabulary["step_operations"]
    if change == "wrong_step":
        args["operation_id"] = "data.aggregate"
    elif change == "wrong_version":
        args["operation_version"] = "v2"
    elif change == "not_offered":
        args["operation_id"] = "unknown.step"
        vocabulary["step_operations"]["unknown.step"] = vocabulary["step_operations"].pop(name)
    elif change == "index_only":
        del vocabulary["step_operations"]
    repo.append("chain", "message", {"role": "assistant", "content": "", "tool_calls": [call]})
    _append(repo, original)
    body = ask("Prepare the inspected operation.", answered=False)
    sent = _receipt(body)["output"]["contract"]
    if change:
        assert _canonical(sent) == _canonical(original["contract"])
        return
    branches = offered(body)["run_operation"]["parameters"]["oneOf"]
    fields, = [b["properties"] for b in branches if b["properties"].get("operation_id", {}).get("const") == sent["op_type"]]
    steps = fields["changes"]["properties"]["steps"]
    props = sent["editable_schema"]["properties"]
    assert props["steps"]["schema_sha256"] == hashlib.sha256(_canonical(steps)).hexdigest()
    props["steps"] = steps
    source = sent["step_vocabulary"]["source"]
    excluded = source["declarable_by"]["all_step_operation_ids_except"]
    allowed = steps["items"]["properties"]["operation_id"]["enum"]
    source["declarable_by"] = [op for op in allowed if op not in excluded]
    assert _canonical(sent) == _canonical(as_published(original["contract"], allowed))

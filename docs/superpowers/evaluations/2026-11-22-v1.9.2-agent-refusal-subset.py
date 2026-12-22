"""Replay the A01 data.subset refusals through registration and workflow validation."""
import asyncio
import copy
import json

from agent_eval_v192_sentinel import DEFAULT_SOURCE, QR, digest, tool_results
from workbench.agent.operations import OperationRegistry, normalize_operation_target
from workbench.agent.toolsets import build_chain_tool_registry
from workbench.agent.workflow_contracts import validate_workflow_steps


def refuse_execution(arguments, context):
    validate_workflow_steps(arguments["changes"]["steps"])
    raise AssertionError("missing projection passed workflow validation")


def replay():
    operations = OperationRegistry()
    registry = build_chain_tool_registry(context_tools=(), proposal_tool_schema=operations.proposal_tool_schema,
        normalize_target=lambda args: normalize_operation_target(operations, args), run_operation=refuse_execution,
        update_plan=refuse_execution, plan_analysis=refuse_execution, inspect_analysis_completion=refuse_execution)
    rows = []
    for number, entry, index, sha in [
        (106, 65, 0, "58acf69a48e45b28978e5d0837a8c74f6fe9fc09535393c42d5a2464096f7ba9"),
        (380, 109, 2, "2993c2f4222b0e9ae17c1b0d4a31aa021e6db59b9f136e634aab5fbf55a36a76"),
    ]:
        position = f"qrdata.{number}"
        raw = (DEFAULT_SOURCE / QR / position / "tasks" / f"{position}.r1" / "record.json").read_bytes()
        assert digest(raw) == sha
        entries = json.loads(raw)["conversation"]["entries"]
        recorded = entries[entry - 1]["payload"]
        original = tool_results(entries)[recorded["tool_call_id"]]
        assert original["entry"] == entry and original["tool"] == "run_operation"
        old, = original["result"]["error_details"]
        assert old["message"] == "data.subset spec is missing required field(s): columns"
        call, = [c for e in entries for c in e["payload"].get("tool_calls", [])
                 if c["tool_call_id"] == recorded["tool_call_id"]]
        before = copy.deepcopy(call)
        result = asyncio.run(registry.execute(call, session_id="offline"))
        assert not result.ok and result.error == original["result"]["error"] and call == before
        detail, = result.error_details
        assert detail["path"] == f"arguments.changes.steps[{index}].spec.columns"
        assert set(detail) == {"path", "message", "retry_hint"}
        assert detail["retry_hint"] == {"tool_id": "inspect_operation_contract", "arguments_patch": {
            "operation_id": "operation.multi_step", "step_operation_ids": ["data.subset"]}}
        rows.append({"position": position, "entry": entry, "call_sha256": recorded["tool_call_sha256"],
                     "error": result.error, "path": detail["path"], "original_call_unchanged": True})
    return rows


if __name__ == "__main__":
    print(json.dumps(replay(), indent=2))

"""Compare two A01 missing-source refusals with their actual recorded resubmissions."""
import asyncio
import copy
import json

from agent_eval_v192_sentinel import DEFAULT_SOURCE, QR, digest, tool_results
from workbench.agent.operations import OperationRegistry, normalize_operation_target
from workbench.agent.toolsets import build_chain_tool_registry
from workbench.agent.workflow_contracts import validate_workflow_steps


def validate_only(arguments, context):
    steps = validate_workflow_steps(arguments["changes"]["steps"])
    return {"source_bindings": {s["step_id"]: s["spec"]["source"] for s in steps if "source" in s["spec"]}}


def main():
    operations = OperationRegistry()
    registry = build_chain_tool_registry(context_tools=(), proposal_tool_schema=operations.proposal_tool_schema,
        normalize_target=lambda args: normalize_operation_target(operations, args), run_operation=validate_only,
        update_plan=validate_only, plan_analysis=validate_only, inspect_analysis_completion=validate_only)
    rows = []
    for number, failure, retry, sha in [
        (380, 50, 57, "2993c2f4222b0e9ae17c1b0d4a31aa021e6db59b9f136e634aab5fbf55a36a76"),
        (390, 29, 36, "a8aeeec4eba1eecc83929c7e13f4445841c72cf2097b33a16bb139f49bce2780"),
    ]:
        position = f"qrdata.{number}"
        raw = (DEFAULT_SOURCE / QR / position / "tasks" / f"{position}.r1" / "record.json").read_bytes()
        assert digest(raw) == sha
        entries = json.loads(raw)["conversation"]["entries"]
        outcomes = tool_results(entries)
        for entry in (failure, retry):
            receipt = entries[entry - 1]["payload"]
            call, = [c for e in entries for c in e["payload"].get("tool_calls", [])
                     if c["tool_call_id"] == receipt["tool_call_id"]]
            historical = outcomes[call["tool_call_id"]]
            assert historical["entry"] == entry and historical["tool"] == "run_operation"
            original = copy.deepcopy(call)
            result = asyncio.run(registry.execute(call, session_id="offline"))
            assert call == original and result.ok == historical["result"]["ok"]
            if entry == failure:
                assert result.error == historical["result"]["error"] == "OperationValidationError"
                detail, = result.error_details
                assert detail["path"] == "arguments.changes.steps[2].spec.source" and result.output is None
                assert set(detail["retry_hint"]["arguments_patch"]) == {"operation_id", "step_operation_ids"}
                evidence = {"path": detail["path"], "error": result.error}
            else:
                assert historical["result"]["output"]["requires_confirmation"] is True
                declared = {s["step_id"]: s["source"] for s in call["arguments"]["changes"]["steps"] if "source" in s}
                assert result.output["source_bindings"] == declared and len(declared) == 3
                evidence = {"explicit_bindings_validated": len(declared), "historical_confirmation_required": True}
            rows.append({"position": number, "entry": entry, "call_sha256": receipt["tool_call_sha256"], **evidence})
    print(json.dumps(rows, indent=2))


if __name__ == "__main__":
    main()

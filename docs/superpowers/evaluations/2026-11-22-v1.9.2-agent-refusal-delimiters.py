"""Replay four A01 malformed calls without executing a workflow or contacting a provider."""
import asyncio
import json

from jsonschema import Draft202012Validator

from agent_eval_v192_sentinel import DEFAULT_SOURCE, MANIFEST, digest, tool_results
from workbench.agent.operations import OperationRegistry
from workbench.agent.toolsets import build_chain_tool_registry
from workbench.agent.workflow_contracts import OperationValidationError, validate_workflow_steps


def forbidden(*args):
    raise AssertionError("malformed request reached a tool handler")


def replay():
    registry = build_chain_tool_registry(context_tools=(),
        proposal_tool_schema=OperationRegistry().proposal_tool_schema, update_plan=forbidden,
        run_operation=forbidden, plan_analysis=forbidden, inspect_analysis_completion=forbidden)
    schema = next(tool["input_schema"] for tool in registry.descriptors() if tool["tool_id"] == "run_operation")
    receipts = []
    cases = {"qrdata.108.r1": (34, 40, 46), "qrdata.368.r1": (28,)}
    for pin in json.loads(MANIFEST.read_bytes())["positions"]:
        if pin["id"] not in cases:
            continue
        raw = (DEFAULT_SOURCE / pin["directory"] / "record.json").read_bytes()
        assert digest(raw) == pin["record_sha256"]
        entries = json.loads(raw)["conversation"]["entries"]
        results = tool_results(entries)
        for number in cases[pin["id"]]:
            payload = entries[number - 1]["payload"]
            record = results[payload["tool_call_id"]]
            assert record["entry"] == number and record["result"]["error"] == "invalid_tool_arguments"
            call, = [c for e in entries for c in e["payload"].get("tool_calls", [])
                     if c["tool_call_id"] == payload["tool_call_id"]]
            result = asyncio.run(registry.execute(call, session_id="offline"))
            assert not result.ok and result.error == "invalid_tool_arguments"
            detail, = [d for d in result.error_details if "insert_before_char_in_order" in d]
            assert result.error_details == [detail] and "text_before_break" not in detail
            text = call["arguments"]["changes"]
            edits = detail["insert_before_char_in_order"]
            for edit in edits:
                i = edit["char"]
                text = text[:i] + edit["insert"] + text[i:]
            corrected = {**call["arguments"], "changes": json.loads(text)}
            assert Draft202012Validator(schema).is_valid(corrected)
            if pin["id"] == "qrdata.368.r1":
                subsequent = entries[35 - 1]["payload"]
                later_call, = [c for e in entries for c in e["payload"].get("tool_calls", [])
                               if c["tool_call_id"] == subsequent["tool_call_id"]]
                assert corrected["changes"] == later_call["arguments"]["changes"]
                try:
                    validate_workflow_steps(corrected["changes"]["steps"])
                except OperationValidationError as exc:
                    assert str(exc) in subsequent["tool_result"]["error_details"][0]["message"]
                    spec_status = str(exc)
                else:
                    raise AssertionError("DID without declared panel roles passed validation")
            else:
                assert validate_workflow_steps(corrected["changes"]["steps"])
                spec_status = "valid"
            receipts.append({"position": pin["id"], "entry": number, "call_sha256": payload["tool_call_sha256"],
                             "insert_before_char_in_order": edits, "schema_valid": True, "workflow_spec": spec_status})
    assert len(receipts) == 4
    return receipts


if __name__ == "__main__":
    print(json.dumps(replay(), indent=2))

"""Check the four recorded A02 inputs at their original schema or preflight boundary."""
import argparse
import hashlib
import json
from pathlib import Path

from workbench.agent.context_tools import NodeOperationContextProvider
from workbench.agent.operation_handlers.proposal_arguments import _precheck_model_options
from workbench.agent.operations import OperationRegistry
from workbench.agent.tools import ToolVisibleError, validation_details
from workbench.analysis_loop.preflight import resolve_comparison_target
from workbench.analysis_loop.resolver import resolve_analysis_loop_source


def digest(value):
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    return hashlib.sha256(raw).hexdigest()


def check(round_root, case, schema):
    failure = case["failure"]
    cut = round_root / "replays" / failure / "pass-1" / "cutpoint.json"
    assert hashlib.sha256(cut.read_bytes()).hexdigest() == case["cutpoint_file_sha256"]
    task = round_root / "tasks" / case["position"]
    record = json.loads((task / "record.json").read_bytes())
    entries = record["conversation"]["entries"]
    receipt = entries[case["entry"] - 1]["payload"]
    assert receipt["role"] == "tool" and digest(json.loads(receipt["content"])) == case["receipt_sha256"]
    call, = [call for entry in entries for call in entry["payload"].get("tool_calls", [])
             if call["tool_call_id"] == receipt["tool_call_id"]]
    args = call["arguments"]
    assert call["tool_id"] == "run_operation" and digest(args) == case["arguments_sha256"]
    project = Path(record["project_root"]).resolve()
    assert project.is_relative_to(task.resolve())
    if failure == "tool_unexpected_field":
        details = validation_details(schema, args)
        detail = next(d for d in details if d["path"] == "changes")
        return {"unexpected_paths": detail.get("unexpected_paths"), "hint": detail.get("hint"),
                "model_ref_guess": detail.get("did_you_mean", {}).get("model_ref")}
    if failure == "tool_invalid_tool_arguments":
        return {"retry_hint": validation_details(schema, args)[0].get("retry_hint")}
    run_id = args["target"]["run_id"]
    if "time_effects" in case["option_fields"]:
        try:
            _precheck_model_options(owner_run_id=run_id, changes=args["changes"],
                                    context_provider=NodeOperationContextProvider(project))
        except ToolVisibleError as exc:
            return {"refusal": str(exc)}
        raise AssertionError("panel preflight admitted the original unsupported option")
    inputs, _ = resolve_analysis_loop_source(project, run_id=run_id, cluster_variable=args["changes"]["entity_col"])
    result = resolve_comparison_target(inputs.source, args["target"].get("result_id"))
    return {"refusal": result.code, "eligible_results": len(inputs.source.result_ids)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("round", type=Path)
    args = parser.parse_args()
    fixture = Path(__file__).with_name("2026-11-21-v1.9.2-agent-refusal-cases.json")
    cases = json.loads(fixture.read_text())["cases"]
    schema = OperationRegistry().proposal_tool_schema()
    print(json.dumps({case["failure"]: check(args.round.resolve(), case, schema) for case in cases},
                     indent=2, ensure_ascii=False))

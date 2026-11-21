"""Replay the first provider exchange of each pinned position against its historical branch and focus."""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import importlib.util
import json
from pathlib import Path
import shutil
from types import SimpleNamespace

import agent_eval_v192_sentinel as sentinel
from workbench.agent.context import ContextBuilder
from workbench.agent.context_tools import NodeOperationContextProvider
from workbench.agent.initial_plan_facts import initial_plan_message, prefetch_message
from workbench.agent.model import ModelRequest, OpenAICompatibleModelAdapter, provider_request_parts
from workbench.agent.operations import OperationRegistry
from workbench.agent.orchestration_permissions import OrchestrationPermissions
from workbench.agent.permission_config import project_permission_rules
from workbench.agent.request_details import request_messages
from workbench.agent.session import JsonlSessionRepository
from workbench.egress import egress_project, policy_path
from workbench.llm.config import LLMConfig


spec = importlib.util.spec_from_file_location("a16_replay", Path(__file__).with_name(
    "2026-11-20-v1.9.2-agent-request-replay.py"))
a16 = importlib.util.module_from_spec(spec)
spec.loader.exec_module(a16)


def opening_scope(record, root):
    entries = record["conversation"]["entries"]
    opening = next(e for e in entries if e["entry_type"] == "message" and e["payload"].get("role") == "user")
    checkpoint = next(e["payload"] for e in entries if e["entry_type"] == "analysis_checkpoint"
                      and e["payload"]["command_id"] == opening["payload"]["command_id"])
    session = record["conversation"]["session_id"]
    chain = checkpoint["lineage"]["chain_id"]
    head = checkpoint["lineage"]["active_head_run_id"]
    if (checkpoint["session_id"] != session or checkpoint["plan"] is not None or
            checkpoint["focus"]["run_id"] != head or head != record["seed_run_id"]):
        raise ValueError("first-turn checkpoint does not identify an unplanned, selected seed")
    repo = JsonlSessionRepository(root / "workbench", create=False)
    frozen_repo = SimpleNamespace(root=repo.root, get_metadata=repo.get_metadata,
        get_branch=lambda session_id, **kw: repo.get_branch(session_id, leaf_entry_id=opening["entry_id"], **kw))
    scope = SimpleNamespace(repository=frozen_repo, execution_mode=checkpoint["execution_mode"],
        context_provider=NodeOperationContextProvider(root), permission_rules=project_permission_rules(root),
        operation_registry=OperationRegistry(), _current_plan=lambda session_id: checkpoint["plan"],
        _resolve_chain_head=lambda chain_id, requested: head if chain_id == chain else None)
    scope.operation_denied = lambda operation: OrchestrationPermissions.operation_denied(scope, operation)
    return repo, scope, session, chain, opening


async def first_response(request, config):
    calls = []
    async for event in OpenAICompatibleModelAdapter(config).stream(request):
        if event.error:
            raise ValueError(f"recorded first response did not decode: {event.error}")
        if event.tool_call is not None:
            calls.append(event.tool_call["tool_id"])
    return calls


def replay(source, pin, out):
    directory = source / pin["directory"]
    record = json.loads((directory / "record.json").read_bytes())
    root = Path(record["project_root"])
    repo, scope, session, chain, opening = opening_scope(record, root)
    before_plan = None
    original_calls = []
    results = sentinel.tool_results(record["conversation"]["entries"])
    with sentinel.open_tape(sentinel.recording_path(directory)) as stream:
        for i, line in enumerate(stream):
            row = json.loads(line)
            calls = sentinel.response_calls(row["response_raw"])
            if i == 0:
                original = row["request"]
                original_calls = [name for _, name in calls]
            if any(name == "update_plan" and results[call]["result"]["ok"]
                   and (results[call]["result"]["output"] or {}).get("saved") for call, name in calls):
                before_plan = i
                break
    provider = next(e["payload"]["reasoning_source"] for e in record["conversation"]["entries"]
                    if e["payload"].get("reasoning_source"))
    config = LLMConfig(provider["base_url"], "offline", provider["model"], provider_id=provider["provider_id"],
                       reasoning_efforts=("high",), reasoning_effort=original.get("reasoning_effort"))
    forced = scope.execution_mode == "auto" and len(original["tools"]) == 1
    compose = initial_plan_message if forced else prefetch_message
    content = compose(scope, chain, session, opening["payload"]["content"], config=config)
    if content is None:
        raise ValueError(f"bound opening profile unavailable for {pin['id']}")
    note = {"role": "system", "name": "workbench_initial_plan" if forced else "workbench_data_prefetch",
            "content": content}
    catalog = a16.current_tools(root, repo, session)
    admitted = {"update_plan"} if forced else set(catalog)
    snapshot = ContextBuilder(repo).build(session, leaf_entry_id=opening["entry_id"], chronological_state=not forced)
    messages = snapshot.messages if forced else request_messages(snapshot, repo, session, admitted, set())
    controls = {k: original[k] for k in ("reasoning_effort", "tool_choice", "max_tokens", "thinking") if k in original}
    request = ModelRequest(messages=[*messages, note], tools=[catalog[name] for name in sorted(admitted)],
                           model_config=controls)
    policy = policy_path(root)
    if policy.is_file():
        dest = policy_path(out)
        dest.parent.mkdir(parents=True)
        dest.write_bytes(policy.read_bytes())
    with egress_project(out), sentinel.replay_position(source, pin["id"], request_log=out / "request.jsonl") as tape:
        messages, tools = provider_request_parts(request, reasoning_source=provider)
        body = a16.body(messages, tools, original, provider)
        replayed_calls = asyncio.run(first_response(request, config))
        if len(tape.queue) != pin["requests"] - 1 or replayed_calls != original_calls:
            raise ValueError("first historical response diverged")
    wire_note = next(m for m in body["messages"] if m.get("name") == note["name"])
    actual = json.loads((out / "request.jsonl").read_bytes())
    canon_note = json.dumps(wire_note, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    if actual["messages"][-1]["sha256"] != hashlib.sha256(canon_note).hexdigest():
        raise ValueError("prefetch bytes differ from the HTTP transport")
    facts = json.loads(wire_note["content"])["context"]["observations"]
    schema = next((v["result"]["output"].get("data_schema") for v in results.values()
                   if v["tool"] == "inspect_data_schema" and v["result"]["ok"]), None)
    advertised = {(c["name"], c.get("dtype")) for c in facts["dataset"]["columns"]}
    schema_match = None if schema is None else (
        schema.get("row_count") == facts["dataset"]["row_count"] and
        {(c["name"], c.get("dtype")) for c in schema["columns"]} <= advertised)
    return {"id": pin["id"], "mode": scope.execution_mode, "recorded_requests_before_first_saved_plan": before_plan,
            "first_recorded_response_calls": replayed_calls, "packet_utf8_bytes": len(wire_note["content"].encode()),
            "packet_message_sha256": actual["messages"][-1]["sha256"], "registered_source": facts["source"],
            "row_count": facts["dataset"]["row_count"], "columns": len(advertised), "first_schema_matches": schema_match,
            "candidate_families": [c["family"] for c in facts.get("design_advice", {}).get("candidates", [])],
            "needs_confirmation": facts.get("design_advice", {}).get("needs_confirmation")}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--source", type=Path, default=sentinel.DEFAULT_SOURCE)
    args = parser.parse_args()
    if args.output.resolve().is_relative_to(args.source.resolve()):
        parser.error("output must be outside the frozen source")
    args.output.mkdir(parents=True, exist_ok=False)
    rows = []
    for pin in json.loads(sentinel.MANIFEST.read_bytes())["positions"]:
        if shutil.disk_usage(args.output).free < 5_000_000_000:
            raise RuntimeError("disk floor reached")
        out = args.output / pin["id"]
        out.mkdir()
        rows.append(replay(args.source, pin, out))
    (args.output / "summary.json").write_text(json.dumps(rows, indent=2) + "\n")


if __name__ == "__main__":
    main()

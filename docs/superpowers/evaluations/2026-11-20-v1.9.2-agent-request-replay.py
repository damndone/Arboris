"""Replay request construction at each hash-pinned A01 boundary; never start a network client."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import shutil
from itertools import combinations
from statistics import median

import httpx

import agent_eval_v192_sentinel as a01
from workbench.agent.compaction import estimate_message_tokens, estimate_text_tokens
from workbench.agent.context import ContextBuilder, project_published_contracts
from workbench.agent.context_tools import NodeOperationContextProvider
from workbench.agent.model import ModelRequest, _to_openai_tool_descriptors, _to_openai_wire_messages, provider_request_parts
from workbench.agent.operations import OperationRegistry
from workbench.agent.toolsets import build_chain_tool_registry
from workbench.agent.request_details import DETAIL_TOOL, request_messages
from workbench.agent.session import JsonlSessionRepository
from workbench.egress import egress_project, guard_outgoing_messages, policy_path
from workbench.llm.client import _chat_request_payload
from workbench.llm.config import LLMConfig


def body(messages, tools, original, source, *, reviewer=False):
    config = LLMConfig(source["base_url"], "offline", source["model"], provider_id=source["provider_id"],
                       reasoning_efforts=("high",), reasoning_effort=original.get("reasoning_effort"))
    controls = {k: original[k] for k in ("reasoning_effort", "tool_choice", "max_tokens", "thinking") if k in original}
    if reviewer:
        # ResearchReviewPhase sets only its explicit max_tokens. The provider default
        # effort follows that field on the actual serialized HTTP body.
        controls = {"max_tokens": original["max_tokens"]}
    return _chat_request_payload(messages, config, tools, model_config=controls, stream=original["stream"])


def historical_body(messages, tools, original, source):
    payload = body(messages, tools, original, source)
    if any(m.get("name") == "workbench_initial_plan" for m in messages):
        # The pinned v1.9.1 client guarded the WAL note but did not derive
        # v1.9.2 design advice. Verify that original view against its wire hash.
        payload["messages"] = guard_outgoing_messages(messages, base_url=source["base_url"],
                                                       provider_id=source["provider_id"], model=source["model"])
    return payload


def current_tools(project, repo, session):
    def never_execute(*args, **kwargs):
        raise AssertionError("the request replay must never dispatch an operation")

    ops = OperationRegistry()
    definitions = NodeOperationContextProvider(project).tool_definitions(
        chain_id=repo.get_metadata(session)["chain_id"], session_id=session, operation_registry=ops)
    registry = build_chain_tool_registry(context_tools=definitions, proposal_tool_schema=ops.proposal_tool_schema,
        update_plan=never_execute, run_operation=never_execute, plan_analysis=never_execute,
        inspect_analysis_completion=never_execute)
    return {d["tool_id"]: d for d in registry.descriptors()}


def wire(payload):
    return httpx.Request("POST", "https://offline.invalid", json=payload).content


def stats(payload):
    messages, tools = payload["messages"], payload.get("tools", [])
    raw = wire(payload)
    sizes = [estimate_message_tokens(m) for m in messages]
    tool_estimate = estimate_text_tokens(a01.encoded(tools).decode()) if tools else 0
    return {"bytes": len(raw), "body_sha256": hashlib.sha256(raw).hexdigest(),
            "tools": len(a01.encoded(tools)) if tools else 0, "tools_sha256": a01.digest(a01.encoded(tools)),
            "messages": [a01.digest(a01.encoded(m)) for m in messages],
            "message_bytes": [len(a01.encoded(m)) for m in messages],
            "roles": [m["role"] for m in messages],
            "message_estimates": sizes, "tool_estimate": tool_estimate, "estimate": sum(sizes) + tool_estimate}


def shared_messages(old, new):
    return next((i for i, (a, b) in enumerate(zip(old, new)) if a != b), min(len(old), len(new)))


def prefix_metrics(rows):
    # Adjacent requests only, zero warm cache at task start. Reuse stops at
    # the first changed entire message; a tools change resets this proxy.
    cached = append_only = tool_changes = 0
    for previous, following in zip(rows, rows[1:]):
        shared = shared_messages(previous["messages"], following["messages"])
        append_only += int(shared == len(previous["messages"]))
        if previous["tools_sha256"] == following["tools_sha256"]:
            cached += following["tool_estimate"] + sum(following["message_estimates"][:shared])
        else:
            tool_changes += 1
    total = sum(row["estimate"] for row in rows)
    return {"uncached_proxy": total - cached, "cached_proxy": cached,
            "append_only": append_only, "tool_changes": tool_changes, "transitions": len(rows) - 1}


def run_position(source, pin, root):
    if shutil.disk_usage(root).free < 5_000_000_000:
        raise RuntimeError("disk floor reached")
    directory = source / pin["directory"]
    record_bytes = (directory / "record.json").read_bytes()
    tape = a01.recording_path(directory)
    if a01.digest(record_bytes) != pin["record_sha256"] or a01.tape_digest(tape) != pin["tape_sha256"]:
        raise ValueError("fixed recording digest changed: " + pin["id"])
    record = json.loads(record_bytes)
    project = Path(record["project_root"])
    repo = JsonlSessionRepository(project / "workbench", create=False)
    session = record["conversation"]["session_id"]
    entries = record["conversation"]["entries"]
    original_source = next(e["payload"]["reasoning_source"] for e in entries if e["payload"].get("reasoning_source"))
    builder = ContextBuilder(repo)
    current = current_tools(project, repo, session)
    position_root = root / pin["id"]
    position_root.mkdir()
    policy = policy_path(project)
    if policy.exists():
        new_policy = policy_path(position_root)
        new_policy.parent.mkdir(parents=True)
        new_policy.write_bytes(policy.read_bytes())
    next_entry = 0
    rows = []
    with a01.open_tape(tape) as stream, egress_project(position_root):
        for line in stream:
            row = json.loads(line)
            if row.get("status") != 200:
                continue
            usage = a01.measure_request(row)
            old = row["request"]
            tools = [{"tool_id": fn["name"], "input_schema": fn["parameters"],
                      **({"description": fn["description"]} if "description" in fn else {})}
                     for tool in old.get("tools", []) for fn in [tool["function"]]]
            if not tools:
                # The standalone reviewer does not use the main working context.
                new = body(old["messages"], [], old, original_source, reviewer=True)
                pre_a16 = new
                if a01.digest(wire(new)) != row["request_sha256"]:
                    raise ValueError("reviewer could not reproduce original request")
            else:
                for i in range(next_entry, len(entries)):
                    entry = entries[i]
                    if entry["entry_type"] not in {"message", "custom_message", "compaction"}:
                        continue
                    snapshot = builder.build(session, leaf_entry_id=entry["entry_id"])
                    if len(snapshot.messages) != len(old["messages"]):
                        continue
                    published = project_published_contracts(snapshot, tools)
                    source_messages = _to_openai_wire_messages(published.messages, reasoning_source=original_source)
                    baseline = historical_body(source_messages, old.get("tools"), old, original_source)
                    if a01.digest(wire(baseline)) == row["request_sha256"]:
                        next_entry = i + 1
                        break
                else:
                    raise ValueError(f"cannot reproduce recorded HTTP request {pin['id']} #{len(rows)+1}")
                admitted = {t["tool_id"] for t in tools}
                control_tools = [current[n] for n in sorted(admitted)]
                control_context = project_published_contracts(snapshot, control_tools)
                pre_a16 = body(_to_openai_wire_messages(control_context.messages, reasoning_source=original_source),
                               _to_openai_tool_descriptors(control_tools), old, original_source)
                if len(tools) == 1:
                    # Auto's already-authorized single planning tool is a separate phase.
                    messages = published.messages
                else:
                    if set(current) != admitted | {DETAIL_TOOL}:
                        raise ValueError("registered action set differs from the pinned position")
                    admitted.add(DETAIL_TOOL)
                    snapshot = builder.build(session, leaf_entry_id=entry["entry_id"], chronological_state=True)
                    messages = request_messages(snapshot, repo, session, admitted, set())
                specs = [current[n] for n in sorted(admitted)]
                msgs, specs = provider_request_parts(ModelRequest(messages=messages, tools=specs),
                                                    reasoning_source=original_source)
                new = body(msgs, specs, old, original_source)
            rows.append({"ordinal": len(rows) + 1, "original": stats(old), "before_a16": stats(pre_a16), "projected": stats(new),
                         "recorded_prompt": usage["prompt"], "recorded_cached": usage["cached"]})
    if len(rows) != pin["requests"]:
        raise ValueError("request count differs from fixed manifest")
    (position_root / "requests.json").write_text(json.dumps(rows, separators=(",", ":")) + "\n")
    summary = {"id": pin["id"], "n": len(rows), "old_bytes": sum(r["original"]["bytes"] for r in rows),
               "control_bytes": sum(r["before_a16"]["bytes"] for r in rows),
               "new_bytes": sum(r["projected"]["bytes"] for r in rows),
               "old_estimate": sum(r["original"]["estimate"] for r in rows),
               "new_estimate": sum(r["projected"]["estimate"] for r in rows),
               "old_prompt_usage": sum(r["recorded_prompt"] for r in rows),
               "old_uncached_usage": sum(r["recorded_prompt"] - r["recorded_cached"] for r in rows)}
    for name in ("original", "projected"):
        summary[name + "_prefix"] = prefix_metrics([r[name] for r in rows])
    summary["first_tool_bytes"] = rows[0]["projected"]["tools"]
    summary["first_protocol_bytes"] = rows[0]["projected"]["message_bytes"][0]
    print(json.dumps(summary), flush=True)
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="fresh evidence directory")
    parser.add_argument("--source", type=Path, default=a01.DEFAULT_SOURCE)
    args = parser.parse_args()
    if args.output.resolve().is_relative_to(args.source.resolve()):
        parser.error("output must be outside the original evidence")
    args.output.mkdir(parents=True, exist_ok=False)
    result = [run_position(args.source, p, args.output)
              for p in json.loads(a01.MANIFEST.read_bytes())["positions"]]
    (args.output / "summary.json").write_text(json.dumps(result, indent=2) + "\n")
    first = [json.loads((args.output / p["id"] / "requests.json").read_bytes())[0] for p in result]
    for view in ("original", "projected"):
        for_count = {}
        for a, b in combinations(first, 2):
            prefix = shared_messages(a[view]["messages"], b[view]["messages"])
            for_count[str(prefix)] = for_count.get(str(prefix), 0) + 1
        print("cross-position first messages shared", view, for_count)
    for subset in (result, result[:5]):
        print("median", len(subset), {k: median(r[k] for r in subset) for k in (
            "old_bytes", "new_bytes", "old_estimate", "new_estimate", "old_prompt_usage", "old_uncached_usage")})


if __name__ == "__main__":
    main()

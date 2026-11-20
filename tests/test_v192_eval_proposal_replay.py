"""Only the exact server-prepared proposal may change identity in an offline provider reply."""
import copy
import json
from types import SimpleNamespace

import pytest

from agent_eval.replay_proposals import ProposalReplay
from workbench.agent.plans import PlanProposalRef
from workbench.agent.proposals import ProposalInvocation, ProposalStore


CALL = "call-prepare-1"
HASH = "f" * 64


def messages(run_id, context, ref):
    node = {"active_head_run_id": run_id, "owner_run_id": run_id, "op_node_id": "stage:cleaned",
            "context_fingerprint": context, "context_version": "node-operation-context/v1"}
    request = {"messages": []}
    for call, tool, args, output in [
        ("call-inspect", "inspect_data_schema", {}, node),
        (CALL, "run_operation", {"operation_id": "operation.multi_step", "prepare_only": True},
         {"prepared": True, "operation_ids": ["data.subset"], "proposal_ref": ref}),
    ]:
        request["messages"].extend([
            {"role": "assistant", "tool_calls": [{"id": call, "type": "function",
             "function": {"name": tool, "arguments": json.dumps(args)}}]},
            {"role": "tool", "tool_call_id": call, "content": json.dumps({"ok": True, "output": output})}])
    return request


def prepare(base, digit, *, changes=None, source=HASH, provider_step=2):
    path = base / "example.r1"
    root = path / "project/workbench"
    sessions = root / "agent-sessions"
    sessions.mkdir(parents=True)
    run_id = f"20261120_134835_707869_{digit * 8}"
    context = f"nocv1:{digit * 8}"
    session = f"agent_chain_{digit * 32}"
    meta = sessions / (session + ".meta.json")
    meta.write_text(json.dumps({"session_id": session, "chain_id": "run:" + run_id, "role": "chain"}))
    revision = ProposalStore(root).create_prepared(
        invocation=ProposalInvocation("invocation_" + digit * 64, provider_step, CALL),
        session_id=session, chain_id="run:" + run_id, command_id=digit * 32,
        operation_id="operation.multi_step", operation_version="v1",
        target={"run_id": run_id, "node_ref": "stage:cleaned", "artifact_id": "cleaned_dataset"},
        preconditions={"active_head_run_id": run_id, "context_fingerprint": context,
                       "context_version": "node-operation-context/v1", "source_artifact_fingerprint": source},
        changes={"steps": [{"step_id": "S", "operation_id": "data.subset", "spec": changes or {"column": "age"}}]},
        evidence_refs=["schema"], expected_effect=["table"], risks=[], plan_only=True)
    ref = PlanProposalRef.of(revision).to_dict()
    return SimpleNamespace(path=path, root=root, ref=ref, request=messages(run_id, context, ref), meta=meta)


def response(ref, name="run_operation"):
    args = {"proposal_ref": ref, "note": ref["fingerprint"]}
    if name == "update_plan":
        args = {"steps": [{"step_id": "S", "proposal_ref": ref}]}
    text = json.dumps(args)
    parts = []
    for n, chunk in enumerate([text[:31], text[31:66], text[66:]]):
        delta = {"tool_calls": [{"index": 0, "function": {"name": name if n == 0 else "", "arguments": chunk}}]}
        parts.append("data: " + json.dumps({"choices": [{"index": 0, "delta": delta}]}))
    return "\n\n".join(parts + ["data: [DONE]"]) + "\n"


def emitted_args(raw):
    chunks = [json.loads(line[5:]) for line in raw.split("\n") if line.startswith("data:") and "[DONE]" not in line]
    return json.loads("".join(x["choices"][0]["delta"]["tool_calls"][0]["function"]["arguments"] for x in chunks))


@pytest.mark.parametrize("name", ["run_operation", "update_plan"])
def test_only_complete_typed_arguments_use_the_new_server_admission(tmp_path, name):
    old = prepare(tmp_path / "old", "a")
    new = prepare(tmp_path / "new", "b")
    remap = ProposalReplay(old.path, new.path)
    raw = response(old.ref, name)
    changed = emitted_args(remap.rewrite(raw, old.request, new.request))
    if name == "run_operation":
        assert changed == {"proposal_ref": new.ref, "note": old.ref["fingerprint"]}
    else:
        assert changed == {"steps": [{"step_id": "S", "proposal_ref": new.ref}]}
    assert remap.evidence[-1]["status"] == "mapped"
    assert remap.evidence[-1]["prepare_call"] == CALL


@pytest.mark.parametrize("problem", ["fingerprint", "revision", "type", "session", "ambiguity", "input",
                                     "source", "context", "failed", "call_id", "extra_field", "wrong_tool", "provider_step"])
def test_mismatch_is_retained_verbatim(tmp_path, problem):
    old = prepare(tmp_path / "old", "a")
    new = prepare(tmp_path / "new", "b", changes={"column": "other"} if problem == "input" else None,
                  source="d" * 64 if problem == "source" else HASH, provider_step=7 if problem == "provider_step" else 2)
    ref = old.ref.copy()
    if problem == "fingerprint":
        ref["fingerprint"] = "0" * 64
    if problem == "revision":
        ref["revision"] = 9
    if problem == "type":
        ref["revision"] = True
    if problem == "extra_field":
        ref["extra"] = "old"
    if problem == "session":
        meta = json.loads(new.meta.read_bytes())
        new.meta.write_text(json.dumps({**meta, "session_id": "agent_chain_" + "c" * 32}))
    if problem == "ambiguity":
        new.request["messages"].append(copy.deepcopy(new.request["messages"][-1]))
    if problem in ("failed", "context"):
        index = -1 if problem == "failed" else 1
        msg = new.request["messages"][index]
        d = json.loads(msg["content"])
        d["ok"] = False
        msg["content"] = json.dumps(d)
    if problem == "call_id":
        new.request["messages"][-1]["tool_call_id"] = "call-other"
    raw = response(ref, "inspect_data_schema" if problem == "wrong_tool" else "run_operation")
    remap = ProposalReplay(old.path, new.path)
    assert remap.rewrite(raw, old.request, new.request) == raw
    assert not any(item["status"] == "mapped" for item in remap.evidence)


def test_corrupt_durable_admission_stops_subsequent_translation(tmp_path):
    old = prepare(tmp_path / "old", "a")
    new = prepare(tmp_path / "new", "b")
    replay = ProposalReplay(old.path, new.path)
    raw = response(old.ref)
    assert emitted_args(replay.rewrite(raw, old.request, new.request))["proposal_ref"] == new.ref
    [admission] = (new.root / "proposals/prepared").glob("*.jsonl")
    row = json.loads(admission.read_bytes())
    row["revision_sha256"] = HASH
    admission.write_text(json.dumps(row) + "\n")
    assert replay.rewrite(raw, old.request, new.request) == raw
    assert replay.evidence[-1]["status"] == "unmapped"


def test_null_plan_step_is_an_absent_reference(tmp_path):
    old = prepare(tmp_path / "old", "a")
    new = prepare(tmp_path / "new", "b")
    replay = ProposalReplay(old.path, new.path)
    data = json.dumps({"steps": [{"step_id": "unused", "proposal_ref": None}]})
    line = {"choices": [{"index": 0, "delta": {"tool_calls": [{"index": 0,
            "function": {"name": "update_plan", "arguments": data}}]}}]}
    raw = "data: " + json.dumps(line) + "\n\ndata: [DONE]\n"
    assert replay.rewrite(raw, old.request, new.request) == raw
    assert replay.evidence == []

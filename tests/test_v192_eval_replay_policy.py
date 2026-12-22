"""Only the exact server-prepared proposal may change identity in an offline provider reply."""
import json
import pytest
from agent_eval_v192_replay_policy import check_replay_policy
import copy
from types import SimpleNamespace
from agent_eval.replay_proposals import ProposalReplay
from workbench.agent.plans import PlanProposalRef
from workbench.agent.proposals import ProposalInvocation, ProposalStore
from agent_eval.replay_round import compare
from test_v192_eval_round_comparison import write_record


def project(path):
    (path / "workbench").mkdir(parents=True)
    (path / "project.yaml").write_text("name: fixture")
    return path


def test_matching_data_with_dropped_project_policy_cannot_count(tmp_path):
    source, replay = (project(tmp_path / name) for name in ("source", "replay"))
    for root in (source, replay):
        (root / "iv.csv").write_bytes(b"education,log_wage\n12,3\n")
    rules = {"deny": [{"class": "external"}, {"class": "high"}]}
    (source / "workbench/agent-permissions.json").write_text(json.dumps(rules))
    with pytest.raises(ValueError, match="permissions"):
        check_replay_policy(source, replay)
    assert not check_replay_policy(source, replay, purpose="default-demo")["counts_as_same_policy"]
    (replay / "workbench/agent-permissions.json").write_text(json.dumps(rules, indent=4))
    assert check_replay_policy(source, replay)["counts_as_same_policy"]
    with pytest.raises(ValueError, match="default"):
        check_replay_policy(source, replay, purpose="default-demo")


def test_changed_egress_or_missing_project_fails_closed(tmp_path):
    source, replay = (project(tmp_path / name) for name in ("source", "replay"))
    assert check_replay_policy(source, replay)["counts_as_same_policy"]
    rules = replay / "workbench/egress/policy.json"
    rules.parent.mkdir()
    rules.write_text(json.dumps({"version":1,"columns":{"education":"restricted"}}))
    with pytest.raises(ValueError, match="egress"):
        check_replay_policy(source, replay)
    with pytest.raises(ValueError, match="project"):
        check_replay_policy(source, tmp_path / "missing")


def test_public_replay_checks_policy_before_seed_or_provider(tmp_path, monkeypatch):
    from agent_eval.tasks import dev_tasks
    import agent_eval_run
    from agent_eval_v192_ask_drill import DENY, replay

    task = dev_tasks()[0]
    source = tmp_path / "source"
    prior = project(source / "original" / "project")
    (prior / "workbench/agent-permissions.json").write_text(json.dumps(DENY))
    egress = prior / "workbench/egress/policy.json"
    egress.parent.mkdir()
    egress.write_text(json.dumps({"columns": {"education": "restricted"}}))
    name = task.id + ".r1"
    record = dict(name=name, task_id=task.id, repeat=1, suite="dev", scenario=task.scenario.id,
                  variant=task.variant, language=task.language, mode="ask", prompt=task.prompt, seed=task.seed,
                  seed_model=task.seed_model, transport="headless")
    (prior.parent / "record.json").write_text(json.dumps(record))
    plan = {"source_root": str(source), "positions": [{"name": name, "task_id": task.id, "seed": task.seed,
                                                     "record_directory": "original", "csv": "unused.csv"}]}
    out = tmp_path / "out"
    out.mkdir()
    monkeypatch.setattr(agent_eval_run, "_seed", lambda *args: pytest.fail("must stop before seed"))
    with pytest.raises(ValueError, match="egress"):
        replay(plan, out, tmp_path)


def test_refusal_loops_count_refusals_repeated_before_an_accepted_call(tmp_path):
    import gzip
    import json
    from scripts.agent_eval import refusal_loops

    def call(index, name):
        return {"role": "assistant", "tool_calls": [{"id": f"c{index}", "function": {"name": name, "arguments": "{}"}}]}

    def result(index, payload):
        return {"role": "tool", "tool_call_id": f"c{index}", "content": json.dumps(payload)}

    refused = {"ok": True, "output": {"error": "step a has history", "saved": False}}
    copy = {"ok": False, "error": "invalid_tool_arguments",
            "error_details": [{"message": "broken", "corrected_changes": {"steps": []}}]}
    messages = [call(1, "update_plan"), result(1, refused), call(2, "update_plan"), result(2, refused),
                call(3, "run_operation"), result(3, copy), call(4, "update_plan"), result(4, {"ok": True, "output": {}}),
                call(5, "update_plan"), result(5, refused)]
    tape = tmp_path / "round" / "task.r1" / "provider_tape.jsonl.gz"
    tape.parent.mkdir(parents=True)
    with gzip.open(tape, "wt") as handle:
        handle.write(json.dumps({"status": 429}) + "\n")
        handle.write(json.dumps({"status": 200, "request": {"messages": messages}}) + "\n")
    totals, stats = refusal_loops.scan([tmp_path])
    assert (totals["tapes"], totals["calls"], totals["refusals"], totals["repeated"]) == (1, 5, 4, 1)
    plan = stats["update_plan | # has history"]
    assert (plan["total"], plan["repeated"], plan["copyable"]) == (3, 1, 0)
    assert stats["run_operation | broken"]["copyable"] == 1


def test_replay_check_lists_calls_a_change_turned_into_refusals():
    from scripts.agent_eval import replay_check

    def change(index, ok, message="tool outcome changed"):
        return {"index": index, "reason": "tool_outcome_changed", "recorded": [True, None],
                "replayed": [ok, None if ok else "invalid_tool_arguments"], "message": message}

    baseline = {"panels": {"qr": {"first_changes": {
        "same": change(2, False, "run 20261216_070200 refused"), "fixed": change(1, False), "new": None,
        "earlier": change(5, False), "moved": change(3, True)}}}}
    current = {"panels": {"qr": {"not_run": ["lost"], "first_changes": {
        "same": change(2, False, "run 20261217_080000 refused"), "fixed": None, "new": change(4, False),
        "earlier": change(2, False), "moved": change(6, True), "unseen": change(1, False)}}}}
    report = replay_check.diff(current, baseline)
    assert [entry["key"] for entry in report["newly_refused"]] == ["qr:new:4", "qr:earlier:2"]
    assert [entry["key"] for entry in report["newly_accepted"]] == ["qr:fixed:none"]
    assert [entry["key"] for entry in report["moved"]] == ["qr:moved:6"]
    assert report["not_run"] == ["qr:lost"]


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


def report_row(tmp_path, recorded, replayed):
    for side, outputs in (("recorded", recorded), ("replayed", replayed)):
        write_record(tmp_path / side, [{"tool": "export_script", "ok": True, "output": o} for o in outputs])
    row, = compare(tmp_path / "recorded", tmp_path / "replayed")["tasks"]
    return row


@pytest.mark.parametrize("reverse", [False, True])
def test_report_distinguishes_export_and_confirmation_in_both_directions(tmp_path, reverse):
    done = {"artifact_id": "file-A", "run_id": "old-run"}
    pending = {"requires_confirmation": True, "proposal": {"id": "proposal-1"}}
    old, new = (pending, done) if reverse else (done, pending)
    row = report_row(tmp_path, [{"run_id": "old"}, old], [{"run_id": "new"}, new])
    assert row["aligned_results"] == 1
    change = row["first_change"]
    assert change["index"] == 1 and change["reason"] == "tool_effect_changed"
    assert change["recorded_effect"] != change["replayed_effect"]
    assert row["recorded_refusals"] == row["replayed_refusals"] == 0


def test_report_ignores_ephemeral_ids_and_read_only_summary_changes(tmp_path):
    row = report_row(tmp_path, [
        {"artifact_id": "file-A", "run_id": "alpha"},
        {"requires_confirmation": True, "proposal": {"id": "p1"}},
        {"result_summary": {"run_id": "alpha", "artifact_id": "a1"}},
    ], [
        {"artifact_id": "file-B", "run_id": "beta"},
        {"requires_confirmation": True, "proposal": {"id": "p2"}},
        {"result_summary": {"run_id": "beta", "artifact_id": "a2"}},
    ])
    assert row["aligned_results"] == 3 and row["first_change"] is None


def test_executed_receipts_compare_operation_status_without_record_id(tmp_path):
    old = {"executed": True, "operation": {"record_id": "old", "status": "completed"}}
    same = {"executed": True, "operation": {"record_id": "new", "status": "completed"}}
    failed = {"executed": True, "operation": {"record_id": "newer", "status": "failed"}}
    row = report_row(tmp_path, [old, old], [same, failed])
    assert row["aligned_results"] == 1
    change = row["first_change"]
    assert change["recorded_effect"]["operation_status"] == "completed"
    assert change["replayed_effect"]["operation_status"] == "failed"

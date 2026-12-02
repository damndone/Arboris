"""Run the five pinned development inputs through the current clean product with an offline mock."""
from __future__ import annotations

import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import time
from unittest.mock import patch

SELF = Path(__file__).resolve()
ROOT = SELF.parents[1]
FROZEN = ROOT.parent / "eval-v191-frozen"


def parse_deliveries(raw):
    from workbench.jsonl_store import jsonl_lines
    return [json.loads(line) for line in jsonl_lines(raw)]


def check_deliveries(state, rows):
    expected = Counter((name, a["body_sha256"]) for name, p in state["positions"].items()
                       for a in p["attempts"] if "sent_at" in a)
    actual = Counter((row["position"], row["sha256"]) for row in rows)
    if actual != expected or any(n != 1 for n in actual.values()):
        raise ValueError("mock delivery differs from unique checkpoint sends")
    return actual


def classify_terminal(name, record, score):
    status = record.get("status")
    if (record.get("name") != name or not score or score.get("task") != name or score.get("status") != status
            or status not in {"ran", "harness_error"}):
        raise ValueError("product and frozen scorer disagree on position or terminal status")
    if status == "ran" and score.get("grader") != "v2":
        raise ValueError("frozen scorer did not return a v2 grade for the completed product record")
    return status, status == "ran"


def run_position(journal, name, cut):
    import httpx
    from agent_eval.five_ask_recovery import _FiveAskFixtureGuard
    from agent_eval.recorder import provider_tape
    from agent_eval.recovery_drill import mailbox_receiver
    from agent_eval.tasks import dev_tasks
    from agent_eval_v192_ask_drill import imports, save
    from agent_eval_v192_ask_pair_plan import checked_json
    from agent_eval_v192_recover import seeded_conversation
    from workbench.llm.config import load_llm_config

    plan = journal.state["scope"]
    slot = next(s for s in plan["positions"] if s["name"] == name)
    source = Path(plan["source_root"])
    original = checked_json((source / slot["record_directory"] / "record.json").read_bytes(), slot["record_sha256"], name)
    task = next(t for t in dev_tasks() if t.id == slot["task_id"])
    if (task.prompt, task.seed, task.language, task.seed_model) != (
            original["prompt"], slot["seed"], original["language"], original["seed_model"]):
        raise ValueError("candidate task input changed")
    directory = journal.directory(name)
    dataset = source / slot["csv"]
    with dataset.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != slot["data_sha256"]:
            raise ValueError("registered dataset changed")
    guard = _FiveAskFixtureGuard(journal, name, load_llm_config())
    prefix_length = guard.remaining
    settle = guard.settle

    def after_receipt(key, usage):
        if cut and len(journal.state["positions"][name]["attempts"]) == 2:
            (journal.root / "cut-ready").write_text(key)
            while True:
                time.sleep(1)
        settle(key, usage)

    with journal._change() as state:
        state["campaign_generation"] += 1
        generation = state["campaign_generation"]
    run = directory / f"generation-{generation}"
    run.mkdir()
    receiver = mailbox_receiver(journal.root, name)
    with patch.object(httpx, "AsyncHTTPTransport", lambda **kw: httpx.MockTransport(receiver)), patch.object(
            guard, "settle", after_receipt), provider_tape(directory / "provider_tape.jsonl", budget=guard):
        record = seeded_conversation(task, dataset, {"mode": "ask", "repeat": slot["repeat"], "name": name},
                                     run, directory / "seed", source_project=source / slot["record_directory"] / "project")
    save(run / "prefix.json", {"receipts_at_start": prefix_length,
                               "exact_replies_restored": prefix_length - guard.remaining})
    save(run / "product-imports.json", imports(ROOT))
    if guard.remaining and not journal.state["blocked"]:
        journal.block("checkpoint_reply_prefix_unused", name)
    if journal.state["blocked"]:
        save(run / "interrupted-record.json", record)
        return 86
    save(directory / "record.json", record)
    return 0


def child(role, root, name, cut):
    # Import no product, evaluator or grader module until the selected checkout is on sys.path.
    from agent_eval_v192_ask_drill import check_checkout, deny_network, imports, save, worker_env
    from agent_eval_v192_ask_pair_plan import BASELINE
    sys.addaudithook(deny_network)
    env = worker_env(root)
    os.environ.clear()
    os.environ.update(env)
    checkpoint = json.loads((root / "checkpoint.json").read_bytes())
    checkout, expected = (FROZEN, BASELINE) if role == "grade" else (ROOT, checkpoint["scope"]["proposed_product_commit"])
    check_checkout(checkout, expected)
    sys.path[:0] = [str(checkout / "backend"), str(checkout / "scripts")]
    if role == "grade":
        from agent_eval_grade import grade_task
        directory = root / "tasks" / name
        score = grade_task(directory, grader="v2")
        classify_terminal(name, json.loads((directory / "record.json").read_bytes()), score)
        save(directory / "grade-imports.json", imports(FROZEN))
        save(directory / "score.json", score)
        check_checkout(checkout, expected)
        return 0
    from agent_eval.five_ask_recovery import FiveAskMockJournal
    from agent_eval.recovery_drill import serve
    journal = FiveAskMockJournal(root)
    if role == "server":
        serve(root, FiveAskMockJournal)
        return 0
    with journal.owner():
        if not journal.reconcile():
            return 86
        if journal.completed(name):
            return 0
        code = run_position(journal, name, cut)
    check_checkout(checkout, expected)
    return code


def main():
    from agent_eval.five_ask_recovery import FiveAskMockJournal
    from agent_eval_v192_ask_drill import check_checkout, save
    from agent_eval_v192_ask_pair_plan import BASELINE, build_plan
    from agent_eval_v192_sentinel import DEFAULT_SOURCE
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate", required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    root = args.out.resolve()
    if root.parent != ROOT / "local":
        parser.error("use a fresh directory directly under this driver's local/")
    plan = build_plan(args.candidate, DEFAULT_SOURCE)
    check_checkout(ROOT, plan["proposed_product_commit"])
    check_checkout(FROZEN, BASELINE)
    free_start = shutil.disk_usage(ROOT).free
    if free_start < plan["minimum_free_bytes_after_estimate"] + plan["provisional_disk_estimate_bytes"]:
        raise ValueError("projected drill growth would cross the floor")
    journal = FiveAskMockJournal.create(root, plan, source_kind="independent_mock")
    save(root / "storage-start.json", {"volume_path": str(root), "device": root.stat().st_dev,
                                      "observed_at": time.time(), "free_bytes": free_start})
    try:
        result = run_campaign(journal, plan)
    finally:
        from agent_eval_v192_recover import storage
        usage = {"free_bytes_at_start": free_start, "free_bytes_at_end": shutil.disk_usage(root).free,
                 "observed_at": time.time(), "before_summary_files": storage(root),
                 "positions": {n: storage(journal.directory(n)) for n in journal.position_limits},
                 "allocation_basis": "file st_blocks times 512; APFS clones may share blocks"}
        save(root / "storage.json", usage)
    result["storage"] = usage
    save(root / "result.json", result)
    print(json.dumps(result, indent=1))
    if result["blocked"]:
        return 86
    return 0 if result["scored_positions"] == len(journal.position_limits) else 1


def run_campaign(journal, plan):
    from agent_eval_v192_ask_drill import save, worker_env
    from agent_eval_v192_ask_pair_plan import BASELINE
    root = journal.root
    save(root / "offline-provider.json", {"version": 1, "active_provider_id": "nvidia-nemotron-free",
         "providers": [{"id": "nvidia-nemotron-free", "name": "local fixture", "model": plan["model"],
                        "base_url": plan["provider_route"], "api_key": "fake",
                        "models": [{"display_name": plan["model"], "request_model": plan["model"],
                                    "reasoning_efforts": ["none", "high"], "reasoning_effort": "high"}]}]})
    (root / "mailbox").mkdir()

    def launch(role, name="-", cut=False):
        label = f"{role}-{name}-{'cut' if cut else 'run'}"
        with (root / f"{label}.log").open("ab") as log:
            return subprocess.Popen([sys.executable, "-I", "-B", str(SELF), "_child", role, str(root), name,
                                     str(int(cut))], cwd=ROOT, env=worker_env(root), stdout=log, stderr=subprocess.STDOUT)

    def finish(proc):
        try:
            return proc.wait(timeout=240)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()

    server = launch("server")
    names = list(journal.position_limits)
    target = names[-1]
    try:
        for name in names:
            if name == target:
                proc = launch("product", name, True)
                try:
                    deadline = time.monotonic() + 240
                    while not (root / "cut-ready").exists():
                        if proc.poll() is not None or time.monotonic() > deadline:
                            raise RuntimeError("product did not reach the second recorded response")
                        time.sleep(.05)
                finally:
                    if proc.poll() is None:
                        proc.kill()
                    proc.wait()
                if proc.returncode != -signal.SIGKILL:
                    raise RuntimeError("product worker was not killed")
                prefix = journal.state["positions"][name]["attempts"]
                if [a["phase"] for a in prefix] != ["settled", "receipt"]:
                    raise ValueError("expected two durable prefix responses at cutoff")
                save(root / "cut.json", {"position": name, "worker_exit": proc.returncode, "prefix": prefix})
            code = finish(launch("product", name))
            if code == 86 and name == target and journal.state["blocked"]:
                break
            if code or finish(launch("grade", name)):
                raise RuntimeError(f"product or frozen scorer failed for {name}; inspect worker logs")
            directory = journal.directory(name)
            status, scored = classify_terminal(name, json.loads((directory / "record.json").read_bytes()),
                                               json.loads((directory / "score.json").read_bytes()))
            journal.terminal(name, status, scored=scored)
        with journal.owner():
            journal.reconcile()
        ledger = root / "mailbox/deliveries.jsonl"
        rows = parse_deliveries(ledger.read_bytes())
        counts = check_deliveries(journal.state, rows)
        for name in names:
            if finish(launch("product", name)) != (86 if journal.state["blocked"] else 0):
                raise RuntimeError("terminal or blocked product restarted unexpectedly")
        final_rows = ledger.read_bytes()
        if rows != parse_deliveries(final_rows):
            raise ValueError("post-terminal or blocked retry changed the receiver ledger")
        result = {"candidate": plan["proposed_product_commit"], "frozen_grader": BASELINE, **journal.summary(),
                  "cut": target, "distinct_deliveries": len(counts), "receiver_sha256": hashlib.sha256(final_rows).hexdigest(),
                  "failures": journal.failures(), "estimated_bytes": plan["provisional_disk_estimate_bytes"]}
        if not result["blocked"]:
            restored = [json.loads(p.read_bytes()) for p in journal.directory(target).glob("generation-*/prefix.json")]
            if restored != [{"receipts_at_start": 2, "exact_replies_restored": 2}]:
                raise ValueError("restarted product did not consume both durable responses")
            result["restored_prefix"] = restored[0]
        return result
    finally:
        (root / "mailbox/shutdown").touch()
        finish(server)


if __name__ == "__main__":
    sys.path.insert(0, str(SELF.parent))
    if len(sys.argv) == 6 and sys.argv[1] == "_child":
        sys.exit(child(sys.argv[2], Path(sys.argv[3]), sys.argv[4], bool(int(sys.argv[5]))))
    sys.path.insert(0, str(ROOT / "backend"))
    sys.exit(main())

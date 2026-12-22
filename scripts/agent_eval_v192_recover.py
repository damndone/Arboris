"""One-shot, host-owned recovery and offline first-divergence replay for the four-position pilot."""
from __future__ import annotations

import argparse
from contextlib import ExitStack, contextmanager
import hmac
import json
import os
from pathlib import Path
import plistlib
import secrets
import shutil
import socket
import subprocess
import sys
import time
from unittest.mock import patch
from uuid import uuid4

PUBLIC_QR = "--public-qr" in sys.argv
if __name__ == "__main__" and PUBLIC_QR:
    product = Path(__file__).resolve().parents[1]
    sys.path[:0] = [str(product / "backend"), str(product / "scripts")]
if __name__ == "__main__" and not PUBLIC_QR:
    frozen = Path(__file__).resolve().parents[2] / "eval-v191-frozen"
    sys.path[:0] = [str(frozen / "backend"), str(frozen / "scripts")]
import agent_eval_v192_pilot as pilot

if __name__ == "__main__" and not PUBLIC_QR:
    pilot.bind_frozen_product()
    import importlib
    pilot = importlib.reload(pilot)

from filelock import FileLock
from agent_eval.budget import BudgetStop, NVIDIA_MODEL, TaskStop
from agent_eval.pilot import POSITIONS
from agent_eval.recovery import RecoveryGuard, RecoveryJournal, canonical, file_sha, sha, tape_rows

ROOT = Path(__file__).resolve().parents[1]
SELF = Path(__file__).resolve()
CLI = "scripts/agent_eval_v192_recover.py"


def launch_agent(root, candidate, action, *, public_qr=False):
    token = uuid4().hex
    job = {"Label": "local.arboris.a02." + token, "RunAtLoad": True, "KeepAlive": False,
            "ProcessType": "Background", "WorkingDirectory": str(ROOT),
            "ProgramArguments": [sys.executable, str(SELF), "_own", "--out", str(root), "--action", action,
                                 "--candidate", candidate, *(["--public-qr"] if public_qr else [])],
            "StandardOutPath": str(root / ("owner-" + token + ".log")),
            "StandardErrorPath": str(root / ("owner-" + token + ".log"))}
    if public_qr:
        job["EnvironmentVariables"] = {"WORKBENCH_AGENT_MODEL": NVIDIA_MODEL}
    return job


def scope(plan, account, salt, repair_state_digest=None):
    return {"candidate": plan["git_head"], "driver_sha256": file_sha(SELF),
            "recovery_sha256": file_sha(ROOT / "scripts/agent_eval/recovery.py"),
            "failure_replay_sha256": file_sha(ROOT / "scripts/agent_eval/failure_cases.py"),
            "pilot_driver_sha256": plan["driver_sha256"], "runtime_sha256": sha(canonical(plan["frozen_runtime"])),
            "registered_inputs_sha256": sha(canonical(plan["baseline"])),
            "profile_sha256": plan["provider_profile"]["sha256"], "permissions_sha256": sha(canonical(plan["permissions"])),
            "frozen_scorer_sha256": file_sha(pilot.FROZEN / "scripts/agent_eval_grade.py"),
            "repair_state_digest": repair_state_digest, "account_salt": salt,
            "account_binding": hmac.new(account.encode(), salt.encode(), "sha256").hexdigest()}


def host_preflight(root, candidate):
    from workbench.llm.config import load_llm_config
    if (root.parent != pilot.ROUND_PARENT.resolve() or not root.name.startswith("v192-a02-")
            or pilot.git("status", "--porcelain", "--untracked-files=all")
            or not candidate or candidate != pilot.git("rev-parse", "HEAD")):
        raise ValueError("a clean exact candidate and a registered four-position root are required")
    configured_pace = os.environ.get("WORKBENCH_EVAL_SHARED_PACE")
    if configured_pace and Path(configured_pace).resolve() != root / "pace":
        raise ValueError("another campaign's account-wide pace is active")
    if float(os.environ.get("WORKBENCH_EVAL_MIN_START_INTERVAL_S", 2)) != 2:
        raise ValueError("this campaign requires the two-second minimum interval")
    plan = pilot.preflight(pilot.DEFAULT_SOURCE)
    plan["recovery_estimated_bytes"] = plan["estimated_bytes"] * 3
    if plan["free_bytes"] < plan["floor_bytes"] + plan["recovery_estimated_bytes"]:
        raise ValueError("insufficient space for the pilot, seed clones and offline failure replays")
    return plan, load_llm_config()


def preflight_existing(journal, candidate):
    if PUBLIC_QR:
        from agent_eval import public_qr as qr
        from workbench.llm.config import load_llm_config
        from agent_eval.budget import PinnedNvidiaEvaluationGuard
        bound = qr.plan(journal.root, candidate)
        config = load_llm_config()
        PinnedNvidiaEvaluationGuard.verify_config(config)
        stored = journal.state["scope"]
        if qr.approval(bound, Path(stored["approval_path"]), config.api_key) != stored:
            raise ValueError("public QR approval or candidate binding changed")
        return bound, config
    plan, config = host_preflight(journal.root, candidate)
    stored = journal.state
    expected = scope(plan, config.api_key, stored["scope"]["account_salt"], stored["scope"].get("repair_state_digest"))
    if stored["source_kind"] != "nvidia_free" or stored["scope"] != expected or stored["scope_sha256"] != sha(canonical(expected)):
        raise ValueError("candidate, registered inputs, provider account or launch scope changed")
    return plan, config


@contextmanager
def vacant_workers(journal):
    with ExitStack() as stack:
        for name in journal.position_limits:
            stack.enter_context(FileLock(str(journal.directory(name) / "worker.lock"), timeout=0))
        yield


def schedule(root, candidate, action, repair_source=None, failure=None, *, approval=None):
    if sys.platform != "darwin" or not shutil.which("launchctl"):
        raise ValueError("the standalone pilot requires the user launchd domain")
    if PUBLIC_QR:
        from agent_eval import public_qr as qr
        from agent_eval.budget import PinnedNvidiaEvaluationGuard
        from workbench.llm.config import load_llm_config
        if repair_source or failure:
            raise ValueError("a public QR slot cannot use a dev pilot repair scope")
        plan = qr.plan(root, candidate)
        if action == "start":
            if approval is None:
                raise ValueError("public QR start requires its explicit authorization")
            config = load_llm_config()
            PinnedNvidiaEvaluationGuard.verify_config(config)
            registered_scope = qr.approval(plan, approval, config.api_key)
    else:
        plan, config = host_preflight(root, candidate)
    repair_digest = None
    if repair_source or failure:
        if action != "start" or not repair_source or not failure:
            raise ValueError("a new repair trial requires both the source round and failure")
        packet = RecoveryJournal(repair_source).state["failures"][failure]
        if sha(canonical(packet["state"])) != packet["state_digest"]:
            raise ValueError("repair source checkpoint changed")
        repair_digest = packet["state_digest"]
    if action == "start":
        if PUBLIC_QR:
            journal = qr.QRJournal.create(root, registered_scope, source_kind="nvidia_free")
        else:
            journal = RecoveryJournal.create(root, scope(plan, config.api_key, secrets.token_hex(32), repair_digest),
                                             source_kind="nvidia_free")
        pilot.dump(root / "preflight.json", plan)
    else:
        journal = open_journal(root)
        preflight_existing(journal, candidate)
    with journal.owner(), vacant_workers(journal):
        if not journal.reconcile() or all(journal.completed(n) for n in journal.position_limits):
            publish(journal, plan)
            print(json.dumps(journal.summary()))
            return 86 if journal.state["blocked"] else 0
        job = launch_agent(root, candidate, action, public_qr=PUBLIC_QR)
        plist = root / (job["Label"] + ".plist")
        with plist.open("xb") as stream:
            plistlib.dump(job, stream)
        with journal._change() as state:
            state["scheduled_job"] = job["Label"]
        subprocess.run(["launchctl", "bootstrap", f"gui/{os.getuid()}", str(plist)], check=True)
    print(json.dumps({"label": job["Label"], "out": str(root), "source_kind": journal.state["source_kind"]}))
    return 0


def run_position(journal, name, config, generation):
    """Score an existing terminal product record locally, or replay the known prefix then continue."""
    from agent_eval.recorder import provider_tape
    from agent_eval.failure_cases import ToolMonitor, capture_tools
    from agent_eval_grade import grade_task
    directory = journal.directory(name)
    if journal.completed(name):
        return
    record_file = directory / "record.json"
    if not record_file.exists():
        guard = RecoveryGuard(journal, name, config)
        run = directory / ("generation-" + str(generation))
        run.mkdir(mode=0o700)
        guard.tool_monitor = ToolMonitor(journal, name, run)
        with provider_tape(directory / "provider_tape.jsonl", budget=guard) as tape:
            tape.context = {"task": name}
            record = conversation(name, run, seed=directory / "seed", ready=lambda: journal.ready(name))
        if guard.remaining:
            journal.block("checkpoint_reply_prefix_unused", name)
            raise BudgetStop("product stopped before consuming the complete known prefix")
        pilot.dump(record_file, record)
    else:
        journal.ready(name)
    record = json.loads(record_file.read_bytes())
    score = grade_task(directory, grader="v2")
    if not score:
        raise ValueError("frozen scorer returned no result for this record")
    pilot.dump(directory / "score.json", score)
    journal.terminal(name, record["status"], scored=record["status"] == "ran" and score.get("grader") == "v2")
    capture_tools(journal, name, record)


def conversation(name, run, *, seed, ready=None):
    task, dataset, spec = pilot.position_input(pilot.DEFAULT_SOURCE, name, pilot.pins()[name])
    return seeded_conversation(task, dataset, spec, run, seed, ready)


def seeded_conversation(task, dataset, spec, run, seed, ready=None, *, source_project=None):
    from agent_eval_v192_state import worker_state_dirs
    os.environ.update(worker_state_dirs(run))
    from agent_eval.runner import run_conversation
    from agent_eval_run import TestClient, _seed, app, create_project
    seed_receipt = seed / "seed.json"
    if not seed_receipt.exists():
        seed.mkdir(parents=True, exist_ok=True)
        new = seed / uuid4().hex
        project = create_project(new, "project")
        pilot.dump(project.root / "workbench/agent-permissions.json", pilot.DENY)
        run_id = _seed(project.root, dataset, task.seed_model)
        pilot.dump(seed_receipt, {"directory": new.name, "run_id": run_id, "dataset_sha256": file_sha(dataset)})
    seed_record = json.loads(seed_receipt.read_bytes())
    if (seed_record["dataset_sha256"] != file_sha(dataset) or Path(seed_record["directory"]).name != seed_record["directory"]
            or json.loads((seed / seed_record["directory"] / "project/workbench/agent-permissions.json").read_bytes()) != pilot.DENY):
        raise ValueError("saved seed does not match the registered position")
    project = run / "project"
    subprocess.run(["/bin/cp", "-cR", str(seed / seed_record["directory"] / "project"), str(project)], check=True)
    if source_project is not None:
        from agent_eval_v192_replay_policy import check_replay_policy
        pilot.dump(run / "replay-policy.json", check_replay_policy(source_project, project))
    policy = pilot.position_policy(spec["mode"], task.language)
    start = time.monotonic()
    with TestClient(app, base_url="http://127.0.0.1", raise_server_exceptions=False) as client:
        if ready:
            ready()
        results = run_conversation(client, project, seed_record["run_id"], task.prompt, policy,
                                   progress_path=run / "conversation-progress.json")
    return {"task_id": task.id, "repeat": 1, "scenario": task.scenario.id, "variant": task.variant,
            "language": task.language, "transport": "headless", "suite": "dev", "prompt": task.prompt,
            "seed_model": task.seed_model, **spec, "project_root": str(project), "seed_run_id": seed_record["run_id"],
            "conversation": results, "elapsed_s": time.monotonic() - start,
            "status": "harness_error" if any(t["status"] == "transport_error" for t in results["turns"]) else "ran"}


def open_journal(root):
    if PUBLIC_QR:
        from agent_eval.public_qr import QRJournal
        return QRJournal(root)
    return RecoveryJournal(root)


def worker(root, candidate, name, generation):
    journal = open_journal(root)
    with FileLock(str(journal.directory(name) / "worker.lock"), timeout=0):
        state = journal.state
        if (state["campaign_generation"] != generation or state["owner_pid"] != os.getppid()
                or state["blocked"] or journal.completed(name)):
            return 86
        _, config = preflight_existing(journal, candidate)
        if PUBLIC_QR:
            from agent_eval.public_qr_turns import run_position as run_qr
            try:
                run_qr(journal, config)
            except BudgetStop:
                return 86
            return 0
        try:
            run_position(journal, name, config, generation)
        except TaskStop:
            if journal.completed(name):
                return 0
            directory = journal.directory(name)
            from agent_eval_grade import grade_task
            task, _, spec = pilot.position_input(pilot.DEFAULT_SOURCE, name, pilot.pins()[name])
            record = {"status": "position_limit", "task_id": task.id, "scenario": task.scenario.id,
                      "variant": task.variant, "suite": "dev", "error": "per-position admission cap reached", **spec}
            progress = directory / f"generation-{generation}" / "conversation-progress.json"
            if progress.exists():
                record["conversation"] = json.loads(progress.read_bytes())
                record["project_root"] = str(progress.parent / "project")
                record["seed_run_id"] = json.loads((directory / "seed/seed.json").read_bytes())["run_id"]
            pilot.dump(directory / "record.json", record)
            pilot.dump(directory / "score.json", grade_task(directory, grader="v2"))
            journal.terminal(name, "position_limit", scored=False)
        except BudgetStop:
            return 86
        return 0


def supervise(root, candidate, action):
    journal = open_journal(root)
    if os.getppid() != 1 or os.environ.get("XPC_SERVICE_NAME") != journal.state.get("scheduled_job"):
        raise ValueError("only the scheduled one-shot launchd job may own this live round")
    with FileLock(str(root.parent / ".v192-a02-provider-owner.lock"), timeout=0), FileLock(str(root / "owner.lock"), timeout=10):
        plan, _ = preflight_existing(journal, candidate)
        with vacant_workers(journal):
            if not journal.reconcile():
                publish(journal, plan)
                return 86
            with journal._change() as state:
                state["campaign_generation"] += 1
                state["owner_pid"] = os.getpid()
                generation = state["campaign_generation"]
                names = [n for n, pos in state["positions"].items() if not pos["terminal"]]
                state.update(cohort=names, ready={})
        from agent_eval_run import _hold_machine_awake
        _hold_machine_awake()
        child = {}
        try:
            for name in names:
                with (journal.directory(name) / f"worker-{generation}.log").open("x") as log:
                    child[name] = subprocess.Popen([sys.executable, str(SELF), "_worker", "--out", str(root),
                        "--position", name, "--generation", str(generation), "--candidate", candidate,
                        *(["--public-qr"] if PUBLIC_QR else [])],
                        cwd=ROOT, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
            def record(name, pid, code):
                with journal._change() as state:
                    state.setdefault("exits", []).append({"generation": generation, "position": name,
                                                          "pid": pid, "returncode": code, "at": time.time()})
                    if code:
                        state["paused_generation"] = generation
            pilot.collect_worker_exits(child, record)
        finally:
            if child:
                with journal._change() as state:
                    state["paused_generation"] = generation
                for proc in child.values():
                    proc.wait()
            with vacant_workers(journal):
                journal.reconcile()
            publish(journal, plan)
    return 86 if journal.state["blocked"] or not all(journal.completed(n) for n in journal.position_limits) else 0


@contextmanager
def offline():
    def reject(*args, **kwargs):
        raise RuntimeError("offline replay forbids any socket connection")
    with patch.object(socket, "getaddrinfo", reject), patch.object(socket.socket, "connect", reject), patch.object(
            socket.socket, "connect_ex", reject):
        yield


def replay_failure(root, failure, output, fix_round=None):
    from agent_eval.failure_cases import replay
    journal = open_journal(root)
    if not output.resolve().is_relative_to(root.resolve()) or output.resolve().is_relative_to(root.resolve() / "replays"):
        if shutil.disk_usage(next(p for p in (output, *output.parents) if p.exists())).free < pilot.FLOOR_BYTES + 32_000_000:
            raise ValueError("not enough storage above the floor for the failure replay")
        with offline():
            return replay(journal, failure, output, conversation, RecoveryJournal(fix_round) if fix_round else None)
    raise ValueError("a replay must not overwrite its source round")


def storage(path):
    stats = [p.stat() for p in path.rglob("*") if p.is_file() and not p.is_symlink()]
    return {"files": len(stats), "logical_bytes": sum(s.st_size for s in stats),
            "allocated_bytes": sum(s.st_blocks * 512 for s in stats)}


def _timed_receipts(directory, remaining, entered, intervals):
    for row in tape_rows(directory):
        remaining.discard(row["budget_reservation"])
        entered.append(row["transport_entered_at"])
        if row["status"] > 0:
            intervals.append((row["transport_entered_at"], row["transport_ended_at"]))
        yield row


def publish(journal, plan):
    if "receipt_mismatch" in journal.state["failures"]:
        report = journal.summary()
        report.update(candidate=plan["git_head"], metrics=None, comparison=None, storage=storage(journal.root))
        pilot.dump(journal.root / "result.json", report)
        return
    if PUBLIC_QR:
        from agent_eval.failure_cases import ToolMonitor
        ToolMonitor(journal, plan["position"], journal.directory(plan["position"])).poll()
        result = journal.summary()
        result.update(candidate=plan["git_head"], position=plan["position"], storage=storage(journal.root))
        pilot.dump(journal.root / "result.json", result)
        return
    from agent_eval.failure_cases import ToolMonitor, publish_bundles
    for name in POSITIONS:
        if not journal.completed(name):
            for run in sorted(journal.directory(name).glob("generation-*")):
                ToolMonitor(journal, name, run).poll()
    report = journal.summary()
    metrics, entered, intervals, missing = {}, [], [], []
    for name, pos in journal.state["positions"].items():
        starts = {a["key"]: {"admitted_at": a.get("sent_at", a["admitted_at"]), "request_sha256": a["body_sha256"]}
                  for a in pos["attempts"] if a["phase"] != "proved_unsent"}
        remaining = set(starts)
        measured = pilot.summarize_rows(_timed_receipts(journal.directory(name), remaining, entered, intervals), starts)
        missing.extend(sorted(remaining))
        metrics[name] = {"metrics": measured, "status": (pos["terminal"] or {}).get("status", "no_terminal_record")}
    arm = {"positions": metrics, "pooled": pilot.pool([v["metrics"] for v in metrics.values()]),
           "stopped": bool(report["blocked"] or report["terminal_positions"] < len(POSITIONS)),
           "admitted_without_tape": missing, "accounting": {"unknown_usage": report["unknown_requests"],
               "ledger_mismatches": [report["blocked"]] if report["blocked"] == "receipt_mismatch" else []},
           "max_recorded_http_overlap": max((sum(x <= t < y for x, y in intervals) for t, _ in intervals), default=0),
           "max_transport_dispatches_per_60s": pilot.per_minute(entered),
           "still_unsettled": [a["key"] for p in journal.state["positions"].values() for a in p["attempts"]
                               if a["phase"] in {"sent", "receipt"}]}
    report.update(metrics=metrics, comparison=pilot.comparison(plan["baseline"], arm),
                  max_recorded_http_overlap=arm["max_recorded_http_overlap"],
                  max_transport_dispatches_per_60s=arm["max_transport_dispatches_per_60s"])
    if report["source_kind"] == "independent_mock":
        report["comparison"]["assessment"] = "offline_fixture"
    report["failures"] = publish_bundles(journal, replay_failure)
    report["growth_before_result"] = {"round": storage(journal.root),
                                      "positions": {n: storage(journal.directory(n)) for n in POSITIONS}}
    report["observed_at"] = time.time()
    report["elapsed_from_round_start_s"] = report["observed_at"] - journal.state["created_at"]
    report["change_at"] = int(pilot.git("show", "-s", "--format=%ct", plan["git_head"]))
    report["elapsed_from_candidate_change_s"] = report["observed_at"] - report["change_at"]
    pilot.dump(journal.root / "result.json", report)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("start", "resume", "status", "replay", "diagnose", "probe-product", "prepare-qr", "inspect-qr-failure",
                                            "_own", "_worker", "_probe_server", "_probe_worker"))
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--candidate")
    parser.add_argument("--action", choices=("start", "resume"))
    parser.add_argument("--public-qr", action="store_true", help="select the registered QR368 Ask on the current product")
    parser.add_argument("--approval", type=Path, help="explicit public QR authorization for a new live root")
    parser.add_argument("--position", choices=["qrdata.368.r1"] if PUBLIC_QR else POSITIONS)
    parser.add_argument("--generation", type=int)
    parser.add_argument("--failure")
    parser.add_argument("--evidence-out", type=Path)
    parser.add_argument("--repair-source", type=Path)
    parser.add_argument("--fix-round", type=Path)
    parser.add_argument("--cut", action="store_true", help=argparse.SUPPRESS)
    with pilot.current_round_registry_path():
        import round_registry
    round_registry.add_registry_arguments(parser)
    args = parser.parse_args()
    if PUBLIC_QR and args.command in {"start", "resume", "_own", "_worker"}:
        os.environ["WORKBENCH_AGENT_MODEL"] = NVIDIA_MODEL
    root = args.out.resolve()
    if PUBLIC_QR and args.command not in {"prepare-qr","inspect-qr-failure","start","resume","_own","_worker","status","diagnose"}:
        parser.error("this command is outside the registered public QR profile")
    if args.command == "inspect-qr-failure":
        if not PUBLIC_QR:
            parser.error("select --public-qr for a read-only QR failure inspection")
        from agent_eval.public_qr_failure import inspect_first
        with offline():
            print(json.dumps(inspect_first(root, args.failure), indent=2))
        return 0
    if args.command == "prepare-qr":
        from agent_eval import public_qr as qr
        if not PUBLIC_QR:
            parser.error("select --public-qr for a QR preflight")
        with offline():
            bound = qr.plan(root,args.candidate)
        print(json.dumps({"plan":bound,"scope_sha256":sha(canonical(bound)),"authorized_requests":0},indent=2))
        return 0
    if args.command in {"probe-product", "_probe_worker", "_probe_server"}:
        from agent_eval import recovery_drill
        if args.command == "_probe_server":
            recovery_drill.serve(root)
            return 0
        api = sys.modules[__name__]
        if args.command == "_probe_worker":
            return recovery_drill.mock_worker(root, args.position, args.cut, api)
        result = recovery_drill.product_drill(root, api)
        print(json.dumps(result, indent=2))
        return 0 if result["scored_positions"] == len(POSITIONS) and result["duplicate_completed_requests"] == 0 else 86
    if args.command == "start":
        if PUBLIC_QR:
            pilot.register_live_round(round_registry, args, out=root, tasks=["qrdata.368"], mode="ask", suite="external")
        else:
            pilot.register_live_round(round_registry, args, out=root,
                                      tasks=[name.removesuffix(".r1") for name in POSITIONS],
                                      mode=pilot.pilot_mode(), suite="dev")
    if args.command in {"start", "resume"}:
        return schedule(root, args.candidate, args.command, args.repair_source, args.failure, approval=args.approval)
    if args.command == "_own":
        return supervise(root, args.candidate, args.action)
    if args.command == "_worker":
        return worker(root, args.candidate, args.position, args.generation)
    if args.command == "replay":
        if not args.failure or not args.evidence_out:
            parser.error("--failure and a new --evidence-out directory are required")
        print(json.dumps(replay_failure(root, args.failure, args.evidence_out.resolve(), args.fix_round), indent=2))
        return 0
    journal = open_journal(root)
    if args.command == "diagnose":
        with journal.owner(), vacant_workers(journal), offline():
            journal.reconcile()
            publish(journal, json.loads((root / "preflight.json").read_bytes()))
    print(json.dumps(journal.summary(), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

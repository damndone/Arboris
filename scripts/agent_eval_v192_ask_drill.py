"""Replay five recorded Ask positions in a clean candidate, then grade from the v1.9.1 freeze.

Run with --candidate SHA --checkout PATH --out NEW_DIRECTORY (under this driver's local/).
The recorded arm is regraded in place, read-only. Candidate scores describe fixed replies.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from itertools import zip_longest
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import time

SELF = Path(__file__).resolve()
ROOT = SELF.parents[1]
sys.path.insert(0, str(SELF.parent))
from agent_eval_v192_ask_pair_plan import BASELINE, DENY, build_plan
from agent_eval_v192_state import worker_state_dirs
from agent_eval_v192_sentinel import DEFAULT_SOURCE, replay_position


def check_checkout(root, expected):
    def git(*args):
        return subprocess.check_output(["git", "--no-optional-locks", "-C", str(root), *args], text=True).strip()
    head = git("rev-parse", "HEAD")
    if (Path(git("rev-parse", "--show-toplevel")).resolve() != root.resolve() or head != expected
            or git("status", "--porcelain", "--untracked-files=all")):
        raise ValueError(f"expected clean exact checkout {expected} at {root}")
    return head


def deny_network(event, args):
    if ((event == "socket.__new__" and args[1] in (socket.AF_INET, socket.AF_INET6))
            or event in {"socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyaddr"}):
        raise PermissionError("offline Ask replay prohibits Internet sockets and name resolution")


def worker_env(root):
    return {"PATH": os.defpath, "LC_ALL": "en_US.UTF-8", "LANG": "en_US.UTF-8",
            "WORKBENCH_LLM_CONFIG_PATH": str(root / "offline-provider.json"),
            **worker_state_dirs(root), "WORKBENCH_EVAL_RETRY_DELAYS_S": "0"}


def save(path, obj):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(obj, stream, ensure_ascii=False, indent=1)


def imports(root):
    bound = {}
    for name, module in tuple(sys.modules.items()):
        if (name.split(".")[0] in {"workbench", "agent_eval", "agent_eval_run", "agent_eval_grade"}
                and getattr(module, "__file__", None)):
            path = Path(module.__file__).resolve()
            if not path.is_relative_to(root):
                raise ValueError(f"{name} loaded outside the selected checkout: {path}")
            bound[name] = str(path.relative_to(root))
    return bound


def replay(plan, root, product):
    from agent_eval.runner import Policy, run_conversation
    from agent_eval.tasks import dev_tasks
    from agent_eval_v192_replay_policy import check_replay_policy
    from agent_eval_run import TestClient, _seed, app, create_project
    tasks = {task.id: task for task in dev_tasks()}
    source = Path(plan["source_root"])
    for slot in plan["positions"]:
        name = slot["name"]
        directory = root / name
        directory.mkdir()
        task = tasks[slot["task_id"]]
        recorded = json.loads((source / slot["record_directory"] / "record.json").read_bytes())
        if (task.prompt != recorded["prompt"] or task.seed_model != recorded["seed_model"]
                or task.seed != slot["seed"] or task.language != recorded["language"]):
            raise ValueError(f"candidate task differs from frozen input: {name}")
        record = {key: recorded[key] for key in ("name", "task_id", "repeat", "suite", "scenario", "variant",
                                                 "language", "mode", "prompt", "seed", "seed_model", "transport")}
        started = time.monotonic()
        project = create_project(directory, "project")
        permission = project.root / "workbench/agent-permissions.json"
        permission.parent.mkdir(exist_ok=True, parents=True)
        save(permission, DENY)
        record["replay_policy"] = check_replay_policy(source / slot["record_directory"] / "project", project.root)
        seed = _seed(project.root, source / slot["csv"], task.seed_model)
        record.update(project_root=str(project.root), seed_run_id=seed)
        with TestClient(app, base_url="http://127.0.0.1", raise_server_exceptions=False) as client:
            with replay_position(source, name, request_log=directory / "replayed_requests.jsonl") as tape:
                record["conversation"] = run_conversation(client, project.root, seed, task.prompt,
                    Policy(mode="ask", language=task.language), progress_path=directory / "conversation-progress.json")
                record["tape"] = {"consumed": slot["historical_requests"] - len(tape.queue),
                                  "remaining": len(tape.queue), "request_mismatches": tape.mismatches}
        turns = record["conversation"]["turns"]
        record["status"] = "harness_error" if any(t["status"] == "transport_error" for t in turns) else "ran"
        record["elapsed_s"] = round(time.monotonic() - started, 2)
        save(directory / "record.json", record)
        print(name, record["status"], record["tape"], flush=True)
    save(root / "product-imports.json", imports(product))


def grade(plan, root, frozen):
    from agent_eval_grade import grade_task
    rows = []
    for slot in plan["positions"]:
        directory = root / slot["name"]
        original = Path(plan["source_root"]) / slot["record_directory"]
        prior = json.loads((original / "grade-v2.json").read_bytes())
        historical = grade_task(original, grader="v2")
        historical_differences = [k for k in sorted(set(prior) | set(historical)) if prior.get(k) != historical.get(k)]
        current = grade_task(directory, grader="v2")
        record = json.loads((directory / "record.json").read_bytes())
        rows.append({"name": slot["name"], "tape": record["tape"], "candidate_status": record["status"],
                     "original_grade_sha256": hashlib.sha256((original / "grade-v2.json").read_bytes()).hexdigest(),
                     "baseline_stop_reason": historical.get("stop_reason"), "candidate_stop_reason": current.get("stop_reason"),
                     "original_grade_changed_fields": historical_differences})
        save(directory / "grade-v2.json", current)
    save(root / "grade-imports.json", imports(frozen))
    return rows


def child(role, root, checkout):
    sys.addaudithook(deny_network)
    # Direct invocation of an internal worker must inherit the same sealed profile.
    clean_env = worker_env(root)
    os.environ.clear()
    os.environ.update(clean_env)
    plan = json.loads((root / "plan.json").read_bytes())
    expected = plan["proposed_product_commit"] if role == "replay" else BASELINE
    check_checkout(checkout, expected)
    sys.path[:0] = [str(checkout / "scripts"), str(checkout / "backend")]
    if role == "replay":
        replay(plan, root, checkout)
    else:
        rows = grade(plan, root, checkout)
        save(root / "paired-grades.json", rows)
    check_checkout(checkout, expected)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate", required=True)
    parser.add_argument("--checkout", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    product, root = args.checkout.resolve(), args.out.resolve()
    frozen = (ROOT.parent / "eval-v191-frozen").resolve()
    if product in (ROOT, frozen) or root.parent != ROOT / "local" or root.is_relative_to(product):
        parser.error("select an independent candidate checkout and a new local output directory")
    plan = build_plan(args.candidate, DEFAULT_SOURCE)
    check_checkout(product, plan["proposed_product_commit"])
    check_checkout(frozen, BASELINE)
    if shutil.disk_usage(ROOT).free < plan["minimum_free_bytes_after_estimate"] + plan["provisional_disk_estimate_bytes"]:
        raise ValueError("insufficient replay staging space above the disk floor")
    root.mkdir()
    plan["drill_driver_sha256"] = hashlib.sha256(SELF.read_bytes()).hexdigest()
    save(root / "plan.json", plan)
    save(root / "offline-provider.json", {"version": 1, "active_provider_id": "nvidia-nemotron-free",
         "providers": [{"id": "nvidia-nemotron-free", "name": "offline recorded replies",
                        "model": plan["model"], "base_url": "https://offline.invalid/v1", "api_key": "offline-placeholder",
                        "models": [{"display_name": plan["model"], "request_model": plan["model"],
                                    "reasoning_efforts": ["high"], "reasoning_effort": "high"}]}]})
    for role, checkout in (("replay", product), ("grade", frozen)):
        subprocess.run([sys.executable, "-I", "-B", str(SELF), "_offline", role, str(root), str(checkout)],
                       cwd=checkout, env=worker_env(root), check=True)

    from agent_eval.replay_round import _change, _tool_results
    rows = json.loads((root / "paired-grades.json").read_bytes())
    for row, slot in zip(rows, plan["positions"], strict=True):
        old = json.loads((DEFAULT_SOURCE / slot["record_directory"] / "record.json").read_bytes())
        new = json.loads((root / slot["name"] / "record.json").read_bytes())
        pairs = zip_longest(_tool_results(old), _tool_results(new))
        row["first_tool_change"] = next((change for i, (a, b) in enumerate(pairs)
                                         if (change := _change(a, b, i)) is not None), None)
    save(root / "result.json", {"candidate": plan["proposed_product_commit"], "frozen_grader": BASELINE,
         "live_requests": 0, "positions": rows, "adaptive_quality_measured": False,
         "interpretation": "Grades describe execution of fixed replies. Raw request hashes include run IDs. "
                           "The recorded model cannot respond to a changed prompt or tool outcome."})
    if any(row["candidate_status"] != "ran" or row["original_grade_changed_fields"] for row in rows):
        raise RuntimeError("incomplete candidate execution or changed historical grading; inspect result.json")


if __name__ == "__main__":
    if len(sys.argv) == 5 and sys.argv[1] == "_offline" and sys.argv[2] in {"replay", "grade"}:
        child(sys.argv[2], Path(sys.argv[3]), Path(sys.argv[4]))
    else:
        main()

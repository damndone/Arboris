"""Select failures and slow decisions from one complete QR panel for exploratory diagnosis only."""

from __future__ import annotations

import argparse
from collections import Counter
import json
import os
from pathlib import Path
import subprocess
import sys

from .dispatch_timing import summarize_dispatch
from .prefix_stability import _tapes, provider_usage
from .retest_panels import QR55, tuned_tasks
from .round_registry import MIN_REASON
from .tape_rows import rows


ROOT = Path(__file__).resolve().parents[2]
INTERVAL_S = 12
EXPLORATORY = "Inspect prior failures and expensive decisions only. This selection cannot measure improvement."


def select_tasks(results, slowest=5):
    """Use service-adjusted time for diagnosis, preserving the raw list and unmodified grades."""
    if not 1 <= slowest <= len(results):
        raise ValueError("Choose a valid number of slow tasks.")
    if any(type(row["correct"]) is not bool for row in results.values()):
        raise ValueError("Resolve missing grades separately from wrong answers.")
    wrong = sorted(name for name, row in results.items() if not row["correct"])
    adjusted = sorted(results, key=lambda name: (-results[name]["adjusted_s"], name))[:slowest]
    raw = sorted(results, key=lambda name: (-results[name]["wall_s"], name))[:slowest]
    return {"wrong": wrong, "slow_adjusted": adjusted, "slow_wall": raw,
            "selected": sorted(set(wrong) | set(adjusted)), "exploratory": True}


def previously_explored(selection, explored, limit, only=None):
    """Bound live probes without exposing previously unexplored questions."""
    if limit is not None and limit < 1:
        raise ValueError("Choose at least one task.")
    eligible = set(selection["selected"]).intersection(explored)
    if only is not None:
        if len(set(only)) != len(only) or not set(only) <= eligible or not only or limit is not None:
            raise ValueError("Use --only with unique eligible explored tasks and no --limit.")
        eligible = set(only)
    ranked = sorted(eligible, key=lambda name: (-selection["timings"][name]["adjusted_s"], name))
    if not ranked:
        raise ValueError("No prior exploratory task matches the diagnostic selection.")
    return dict(selection, candidates=selection["selected"], selected=ranked[:limit], explored_only=True)


def from_panel(panel, slowest=5):
    """Load final runs only. Dispatch alignment still uses every generation's serial ledgers."""
    final = panel / "qrdata40" / "ask"
    grades, tapes, times = {}, [], {}
    identity = set()
    for name in QR55:
        directory = final / name
        meta = json.loads((directory / "run_meta.json").read_bytes())
        grade = json.loads((directory / "grades-v2.json").read_bytes())
        item, = grade["tasks"]
        task = directory / "tasks" / f"{name}.r1"
        tape, = [path for path, archived in _tapes(directory) if not archived and path.parent == task]
        if (meta["product_dirty"] or meta["tasks"] != [name] or meta["policy"]["mode"] != "ask"
                or item["task"] != task.name or item["status"] != "ran" or grade["summary"]["grader"] != "v2"):
            raise ValueError(f"Use a completed, clean Ask panel with frozen grades for {name}.")
        identity.add((meta["product_tree"]["backend"], meta["product_tree"]["frontend"], meta["model"]))
        tapes.append(tape)
        grades[name] = item["correct"]
    if len(identity) != 1:
        raise ValueError("Do not combine different product trees or models.")
    summarize_dispatch(panel, tapes, rows, task_times=times)
    results = {task.parent.parent.name: {**timing, "correct": grades[task.parent.parent.name]}
               for task, timing in times.items()}
    if results.keys() != grades.keys():
        raise ValueError("Align each task with its own dispatch history.")
    return {**select_tasks(results, slowest), "source": str(panel), "timings": results}


def launch(selection, out, *, live, reason, estimate_gb, request_cap=None):
    from .budget import NVIDIA_MODEL
    from agent_eval_v192_state import worker_state_dirs

    names = selection["selected"]
    if not names or len(set(names)) != len(names) or not set(names) <= set(QR55):
        raise ValueError("Select a nonempty, unique subset of the registered panel.")
    common = ["--tasks", ",".join(names), "--reason", reason, "--compare-round", selection["source"],
              "--estimate-gb", str(estimate_gb)]
    env = dict(os.environ, WORKBENCH_AGENT_PROGRESSIVE="1", WORKBENCH_AGENT_MODEL=NVIDIA_MODEL,
               WORKBENCH_REASONING_EFFORT="high", PYTHONDONTWRITEBYTECODE="1",
               LC_ALL="en_US.UTF-8", LANG="en_US.UTF-8")
    limit = min(1200, 20 * len(names))
    if request_cap is not None:
        if not live or type(request_cap) is not int or not 1 <= request_cap <= limit:
            raise ValueError(f"Choose a live request cap between 1 and {limit}.")
        limit = request_cap
    if not live:
        return [sys.executable, "scripts/agent_eval/replay_round.py", selection["source"], str(out),
                "--workers", "1", *common], env
    env.update(worker_state_dirs(out), WORKBENCH_EVAL_SHARED_PACE=str(out / "pace"), WORKBENCH_EVAL_ACCEPT_UNKNOWN_USAGE="0",
               WORKBENCH_EVAL_MIN_START_INTERVAL_S=str(max(INTERVAL_S, float(env.get("WORKBENCH_EVAL_MIN_START_INTERVAL_S", 0)))))
    return [sys.executable, "scripts/agent_eval_run.py", "--out", str(out), "--label", out.name,
            "--suite", "external", "--mode", "ask", "--transport", "headless", "--repeat", "1",
            "--max-nudges", "8", "--max-wall-s", "1800", "--exploratory-reason", EXPLORATORY,
            "--nvidia-free-ledger", str(out / "guard.json"), "--nvidia-free-round", "qrdata40",
            "--nvidia-free-request-limit", str(limit),
            "--nvidia-shared-serial-ledger", str(out / "shared-serial.json"), *common], env


def live_receipts(out):
    """Count stopped attempts and unsaved plans separately from the frozen answer grade."""
    from .replay_round import _tool_results

    receipts = Counter()
    for path in out.glob("tasks/*/record.json"):
        record = json.loads(path.read_bytes())
        receipts["records"] += 1
        seen = set()
        for result in _tool_results(record):
            name = result["tool"]
            if name not in {"run_operation", "update_plan"}:
                continue
            output = result.get("output")
            saved = output.get("saved") if name == "update_plan" and isinstance(output, dict) else None
            receipts[name] += 1
            if saved is False:
                receipts["plans_not_saved"] += 1
            if name not in seen:
                receipts["first_" + name] += 1
                accepted = result.get("ok") is True and (name != "update_plan" or saved is True)
                receipts["first_" + name + "_ok"] += int(accepted)
                seen.add(name)
    usage = provider_usage(out)["all"]
    budget = out / "guard.json"
    guard = json.loads(budget.read_bytes()) if budget.exists() else {}
    return {"exploratory": True, "tape": usage, "receipts": receipts,
            "registered_attempts": guard.get("requests"), "known_prompt_tokens": guard.get("prompt_tokens"),
            "known_completion_tokens": guard.get("completion_tokens"), "stopped": guard.get("stopped"),
            "unresolved_reservations": len(guard.get("reservations", {})) if guard else None}


def main():
    from storage_guard import add_round_estimate, require_round

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("panel", type=Path, help="Completed qr55 directory containing qrdata40/ask and serial ledgers")
    parser.add_argument("--slowest", type=int, default=5)
    parser.add_argument("--explored-registry", type=Path, action="append", default=[],
                        help="Restrict to prior exploratory tasks in these registries")
    parser.add_argument("--limit", type=int, help="Take the most expensive eligible tasks from --explored-registry")
    parser.add_argument("--only", action="append", help="One already explored eligible task ID. Repeat to select more.")
    parser.add_argument("--run", choices=("replay", "nvidia"))
    parser.add_argument("--request-cap", type=int, help="Lower the free request ceiling to the remaining allowance.")
    parser.add_argument("--label")
    parser.add_argument("--reason", default="")
    add_round_estimate(parser)
    args = parser.parse_args()
    if (args.limit is not None or args.only) and not args.explored_registry:
        parser.error("Use --explored-registry to limit diagnostic probes.")
    if args.run:
        if not args.label or args.label in {".", ".."} or Path(args.label).name != args.label:
            parser.error("Use a new round name under local/agent-eval.")
        if len(args.reason.strip()) < MIN_REASON:
            parser.error("Describe the change and the diagnostic it can affect.")
        require_round(parser, ROOT, args.estimate_gb)
    selection = from_panel(args.panel.resolve(), args.slowest)
    if args.explored_registry:
        explored = {name for registry in args.explored_registry for name in tuned_tasks(registry)}
        selection = previously_explored(selection, explored, args.limit, args.only)
        selection["registries"] = [str(path.resolve()) for path in args.explored_registry]
    print(json.dumps(selection, indent=2), flush=True)
    if not args.run:
        return 0
    out = ROOT / "local" / "agent-eval" / args.label
    live = args.run == "nvidia"
    command, env = launch(selection, out, live=live, reason=args.reason, estimate_gb=args.estimate_gb,
                          request_cap=args.request_cap)
    os.umask(0o077)
    out.mkdir(parents=True, exist_ok=False)
    manifest = dict(selection, route=args.run, workers=1, request_cap=args.request_cap,
                    minimum_seconds=env.get("WORKBENCH_EVAL_MIN_START_INTERVAL_S") if live else None)
    (out / "selection.json").write_text(json.dumps(manifest, indent=2))
    code = subprocess.run(command, cwd=ROOT, env=env).returncode
    if live and any(out.glob("tasks/*/record.json")):
        grade = subprocess.run([sys.executable, "scripts/agent_eval_grade.py", str(out), "--grader", "v2"],
                               cwd=ROOT, env=env)
        if grade.returncode == 0:
            from .compact_rounds import compact

            compact(out, set())
        code = code or grade.returncode
    if live:
        receipts = live_receipts(out)
        (out / "diagnostic.json").write_text(json.dumps(receipts, indent=2))
        print(json.dumps(receipts), flush=True)
    return code


if __name__ == "__main__":
    sys.exit(main())

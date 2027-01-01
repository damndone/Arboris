"""Replay a recorded QRData round on the current code, with no model or network request.

Each task's answered model replies are served in recorded order (scripts/agent_eval/recorder.py,
answered_only) and the current code judges the same tool calls. Identifiers the new run mints
afresh are mapped to the recorded ones by lining up the requests. The output folder has the
same layout as a live round, so refusal-audit-20261102/round_tools.py reads it unchanged.

What a replay measures: how the current code treats the calls the model actually made --
refusals that disappear, and refusals the change adds. What it cannot measure: what the model
would do differently after a different reply (a better refusal message, a new step it never
saw). Once the replies diverge from the recording the rest of that task is not evidence, so the
report counts calls up to each task's first divergent tool result separately.

Run: .venv/bin/python scripts/agent_eval/replay_round.py <recorded round>/qr55 <out folder> [--workers N]
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from itertools import zip_longest
from pathlib import Path

if __package__:
    from . import compact_rounds, replay_retention
else:
    import compact_rounds
    import replay_retention

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

from agent_eval.round_registry import admitted, require_certified  # noqa: E402
from agent_eval_v192_state import worker_state_dirs  # noqa: E402

sys.path.insert(0, str(ROOT / "backend"))
from workbench.refusals import refusal_action  # noqa: E402


def recording_paths(round_folder: Path) -> dict[str, Path]:
    """Index one final record per task in a panel or a focused runner directory."""
    found = {}
    for pattern in ("qrdata40/ask/*/tasks/*/record.json", "tasks/*/record.json"):
        for path in round_folder.glob(pattern):
            if "attempt0" in str(path):
                continue
            if path.parents[2] == round_folder:
                name, suffix, repeat = path.parent.name.rpartition(".r")
                if not suffix or not repeat.isdigit():
                    name = path.parent.name
            else:
                name = path.parts[-4]
            if name in found:
                raise ValueError(f"Select one recording per task before comparing {name}")
            found[name] = path
    return found


def eligible_recordings(round_folder: Path) -> dict[str, Path]:
    """Include per-task subdirectories used by older panel runners."""
    paths = recording_paths(round_folder)
    if not paths and round_folder.is_dir():
        for child in sorted(round_folder.iterdir()):
            if child.is_dir() and not child.is_symlink() and child.name != "interrupted":
                for task, path in recording_paths(child).items():
                    if task in paths:
                        raise ValueError(f"Multiple recordings for {task}")
                    paths[task] = path
    return {name: path for name, path in paths.items() if admitted(name)}


def _recorded_tasks(round_folder: Path) -> list[str]:
    return sorted(eligible_recordings(round_folder))


def _replay_one(task: str, round_folder: Path, out: Path, registration: list[str],
                estimate_gb: float = 0.05, inputs: replay_retention.ReplayInputs | None = None,
                suite: str = "external") -> tuple[str, int]:
    folder = out / "qrdata40" / "ask" / task
    if not task or Path(task).name != task or folder.resolve() != folder:
        raise ValueError(f"unsafe replay task folder: {folder}")
    folder.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, **worker_state_dirs(folder),
           "PYTHONPATH": str(ROOT / "backend"), "LC_ALL": "en_US.UTF-8", "LANG": "en_US.UTF-8",
           "WORKBENCH_AGENT_MODEL": "nvidia/nemotron-3-ultra-550b-a55b", "WORKBENCH_REASONING_EFFORT": "high",
           "WORKBENCH_EVAL_RETRY_DELAYS_S": "0"}
    command = [sys.executable, str(ROOT / "scripts/agent_eval_run.py"), "--out", str(folder), "--suite", suite,
               "--tasks", task, "--repeat", "1", "--mode", "ask", "--transport", "headless", "--max-nudges", "8",
               "--max-wall-s", "1800", "--estimate-gb", str(estimate_gb),
               "--replay-round", str(round_folder), *registration]
    with open(folder / "run.log", "w") as log:
        code = subprocess.run(command, cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT).returncode
    replay_retention.share_closed_inputs(folder, inputs or replay_retention.ReplayInputs(out))
    compact_rounds.compact(folder, set())
    return task, code


def _tool_results(record: dict) -> list[dict]:
    results = []
    for entry in (record.get("conversation") or {}).get("entries") or []:
        payload = entry["payload"]
        if entry["entry_type"] == "message" and payload.get("role") == "tool":
            try:
                result = json.loads(payload["content"])
            except (TypeError, ValueError):
                result = None
            if not isinstance(result, dict):
                result = {"unparsed": True}
            results.append({**result, "tool": payload.get("name") or result.get("tool")})
    return results


def _outcome(result: dict) -> tuple[bool, str | None]:
    return bool(result.get("ok")), result.get("error")


def _effect(result):
    """Compare explicit receipt fields, excluding run-local IDs and read-only summaries."""
    output = result.get("output")
    if not isinstance(output, dict):
        return {}
    effect = {key: output[key] for key in ("executed", "saved") if isinstance(output.get(key), bool)}
    for key in ("requires_confirmation", "denied"):
        if output.get(key) is True:
            effect[key] = True
    operation = output.get("operation")
    if output.get("executed") is True and isinstance(operation, dict) and isinstance(operation.get("status"), str):
        effect["operation_status"] = operation["status"]
    if output.get("artifact_id"):
        effect["artifact_returned"] = True
    return effect


def refusal_actions(results: list[dict]) -> dict[str, int]:
    """How many refusals offer each next action (resend, call, choose, decide, patch, or text only)."""
    counts: dict[str, int] = {}
    for result in results:
        if not result.get("ok") and not result.get("unparsed"):
            details = result.get("error_details") or [{}]
            action = refusal_action(details[0] if isinstance(details[0], dict) else {})
            counts[action] = counts.get(action, 0) + 1
    return dict(sorted(counts.items()))


def _change(old, new, index):
    old_outcome = _outcome(old) if old is not None else None
    new_outcome = _outcome(new) if new is not None else None
    detail = {}
    if old is None or new is None:
        reason = "extra_tool_result" if old is None else "missing_tool_result"
    elif old.get("tool") != new.get("tool"):
        reason = "tool_changed"
        detail = {"recorded_tool": old.get("tool"), "replayed_tool": new.get("tool")}
    elif old_outcome != new_outcome:
        reason = "tool_outcome_changed"
        message = (new.get("error_details") or [{}])[0].get("message")
        if message:
            detail["message"] = str(message)[:300]
    else:
        old_effect, new_effect = _effect(old), _effect(new)
        if old_effect == new_effect:
            return None
        reason = "tool_effect_changed"
        detail = {"recorded_effect": old_effect, "replayed_effect": new_effect}
    return {"index": index, "reason": reason, "recorded": old_outcome, "replayed": new_outcome,
            "message": reason.replace("_", " "), **detail}


def compare(round_folder: Path, out: Path, tasks=None) -> dict:
    """Refusals per task up to the first tool result whose outcome differs from the recording."""
    rows = []
    transport_failures = []
    sources = eligible_recordings(round_folder)
    if tasks is not None:
        sources = {name: sources[name] for name in tasks if name in sources}
    for replayed_path in sorted(out.glob("qrdata40/ask/*/tasks/*/record.json")):
        task_folder = replayed_path.parts[-4]
        recorded_path = sources.get(task_folder)
        if recorded_path is None:
            continue
        replayed_record = json.loads(replayed_path.read_text())
        turns = (replayed_record.get("conversation") or {}).get("turns") or []
        if turns and all(turn.get("status") == "transport_error" for turn in turns):
            transport_failures.append({"task": task_folder, "status": "transport_error",
                                       "replay": replayed_record.get("replay")})
            continue
        recorded = _tool_results(json.loads(recorded_path.read_text()))
        replayed = _tool_results(replayed_record)
        aligned = 0
        first_change = None
        for old, new in zip_longest(recorded, replayed):
            first_change = _change(old, new, aligned)
            if first_change is not None:
                break
            aligned += 1
        rows.append({
            "task": task_folder, "status": replayed_record.get("status"), "replay": replayed_record.get("replay"),
            "recorded_refusals": sum(not ok for ok, _ in map(_outcome, recorded)),
            "replayed_refusals": sum(not ok for ok, _ in map(_outcome, replayed)),
            "replayed_refusal_actions": refusal_actions(replayed),
            "aligned_results": aligned, "recorded_results": len(recorded), "replayed_results": len(replayed),
            "first_change": first_change,
        })
    return {"tasks": rows + transport_failures, "transport_failures": [row["task"] for row in transport_failures],
            "recorded_refusals": sum(row["recorded_refusals"] for row in rows),
            "replayed_refusals": sum(row["replayed_refusals"] for row in rows),
            "tasks_diverged": sum(row["first_change"] is not None for row in rows)}


def registration_arguments(args: argparse.Namespace) -> list[str]:
    """The round-registry fields every replayed task registers with."""
    return ["--reason", args.reason, *(["--compare-round", args.compare_round] if args.compare_round else []),
            *(["--repeat-reason", args.repeat_reason] if args.repeat_reason else [])]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("round_folder", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--suite", choices=("external", "dev"), default="external",
                        help="the task suite the recorded round ran on; held-out rounds are never replayed")
    parser.add_argument("--tasks", default="", help="comma-separated task ids; empty = every eligible recorded task")
    parser.add_argument("--reason", required=True,
                        help="what changed since the recorded round and which result the replay can move")
    parser.add_argument("--compare-round", default="", help="the round this replay is compared with")
    parser.add_argument("--repeat-reason", default="", help="why an identical replay must run again")
    parser.add_argument("--estimate-gb", type=float, default=0.05,
                        help="disk this task copy is expected to take; the round launcher refuses a round without one")
    args = parser.parse_args()
    round_folder, out = args.round_folder.resolve(), args.out.resolve()
    tasks = [task for task in args.tasks.split(",") if task] if args.tasks else _recorded_tasks(round_folder)
    try:
        require_certified(tasks)
    except ValueError as exc:
        parser.error(str(exc))
    if not tasks:
        parser.error("Supply a recorded panel or focused task directory with final records.")
    if len(set(tasks)) != len(tasks):
        parser.error("a replay task can only have one writer")
    if (out / "replay-archive.json").exists() or (out / "replay_report.json").exists():
        parser.error("Replay output already exists. Use a new directory for a new measurement.")
    out.mkdir(parents=True, exist_ok=True)
    failed = []
    inputs = replay_retention.ReplayInputs(out)
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        for task, code in pool.map(
                lambda task: _replay_one(task, round_folder, out, registration_arguments(args), args.estimate_gb, inputs,
                                     args.suite),
                tasks):
            print(f"{task} exit {code}", flush=True)
            if code:
                failed.append(task)
    report = compare(round_folder, out, tasks)
    transport_failures = report.get("transport_failures", ())
    failed.extend(task for task in transport_failures if task in tasks and task not in failed)
    compared = {row["task"] for row in report["tasks"] if row.get("status") == "ran"}
    unmatched = sorted(set(tasks).difference(failed, compared))
    if unmatched:
        print("Missing recorded or replayed results for " + ", ".join(unmatched))
        failed.extend(unmatched)
    report["tasks_failed"] = failed
    report["input_sharing"] = inputs.totals
    (out / "replay_report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1))
    print(f"recorded refusals {report['recorded_refusals']}, replayed {report['replayed_refusals']}, "
          f"tasks diverged {report['tasks_diverged']} of {len(report['tasks']) - len(transport_failures)}")
    if failed:
        print(f"REPLAY INCOMPLETE: {len(failed)} of {len(tasks)} tasks did not run ({', '.join(failed)}); "
              "read their run.log, fix the cause and replay them in a new directory with --tasks", flush=True)
        return 1
    if out.parent == ROOT / "local/agent-eval":
        replay_retention.rotate(ROOT / "local", apply=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())

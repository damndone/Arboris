"""Run a fixed retest panel on a frozen release tree with that tree's own runner, left unchanged on disk.

A frozen tree's runner predates the panels, so its NVIDIA dev8 guard admits only the original four tasks. This
launcher checks the runner against its pinned SHA-256, replaces that one admission check in memory with the panel's
task set, and executes the frozen file under its own path in a fresh interpreter, so the tree's own backend, tasks,
grader and runner run. Each task is registered as a panel round in the frozen checkout's registry first, runs under
the storage guard, and has its own NVIDIA ledger; tasks run one at a time, which keeps the free route at or under 30
requests a minute.

    python3 scripts/agent_eval/frozen_baseline.py --tree .worktrees/eval-v191-frozen --panel dev18-ask \\
        --panel-round dev18-ask-v191-nvidia60 --llm-config <nvidia-only providers.json> --reason ... --compare-round none

A bisection between two releases runs a subset of a panel on an archived intermediate tree, each task several times,
as an exploratory round (it locates a regression and is never a panel score):

    python3 scripts/agent_eval/frozen_baseline.py --tree .worktrees/bisect-9311c875 --panel dev18-ask \\
        --panel-round bisect-9311c875 --tasks collinear.open,leverage.open --repeats 2 \\
        --exploratory-reason ... --llm-config ... --reason ... --compare-round dev18-ask-v191-nvidia60
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

MAIN = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(MAIN / "scripts"))

from agent_eval.budget import NVIDIA_MODEL  # noqa: E402
from agent_eval.retest_panels import PANELS  # noqa: E402
from agent_eval.round_registry import RegistrationRefused, product_diff, register  # noqa: E402

RUNNER = "scripts/agent_eval_run.py"
DEV8_TASKS = ("iv_weak.goal", "panel_fe.specific", "leverage.goal", "survival.open")
FROZEN_RUNNERS = {
    "91718502d72a7a0cffac100288e9a74e3076b5ab4d47d4b9aa9d3116aa0199c0": (
        '    if args.nvidia_free_round == "dev8" and (not selected or not selected <= {\n'
        '            "iv_weak.goal", "panel_fe.specific", "leverage.goal", "survival.open"}):\n'
    ),
}
BOOTSTRAP = """
import json, sys
path, check, admitted = sys.argv[1], sys.argv[2], json.loads(sys.argv[3])
source = open(path, encoding="utf-8").read()
replacement = ("    if args.nvidia_free_round == \\"dev8\\" and (not selected or not any(selected <= set(group) for group in "
               + repr(admitted) + ")):\\n")
assert source.count(check) == 1
sys.argv = [path, *sys.argv[4:]]
exec(compile(source.replace(check, replacement), path, "exec"), {"__name__": "__main__", "__file__": path})
"""


def _git(tree: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=tree, capture_output=True, text=True, check=False).stdout.strip()


def frozen_admission_check(tree: Path) -> str:
    """The exact admission text of a pinned frozen runner, or a refusal naming the unknown digest."""
    digest = hashlib.sha256((tree / RUNNER).read_bytes()).hexdigest()
    if digest not in FROZEN_RUNNERS:
        raise SystemExit(f"{tree / RUNNER} has SHA-256 {digest}, not a pinned frozen runner; nothing ran")
    if _git(tree, "status", "--porcelain", "--", "backend", "frontend", "scripts"):
        raise SystemExit(f"{tree} has uncommitted product or script changes; a frozen baseline runs a clean tree")
    return FROZEN_RUNNERS[digest]


def task_command(tree: Path, check: str, panel: str, task: str, out: Path, args: argparse.Namespace) -> list[str]:
    admitted = [list(DEV8_TASKS), sorted(PANELS[panel].tasks)]
    runner_args = ["--out", str(out), "--suite", PANELS[panel].suite, "--tasks", task, "--mode", PANELS[panel].mode,
                   "--transport", "headless", "--max-nudges", "8", "--max-wall-s", "1800",
                   "--nvidia-free-ledger", str(out / "budget.json"), "--nvidia-free-round", "dev8",
                   "--nvidia-free-request-limit", str(args.request_limit), "--label", args.panel_round]
    return [sys.executable, str(args.storage_guard), "--checkout", str(tree), "--estimate-gb",
            str(args.estimate_gb), "--run", args.python, "-c", BOOTSTRAP, str(tree / RUNNER), check,
            json.dumps(admitted), *runner_args]


def run_dirs(root: Path, tasks: list[str], repeats: int) -> list[tuple[str, Path]]:
    """One output directory per run: the task's own for a single run, numbered siblings for repeats."""
    if repeats == 1:
        return [(task, root / task) for task in tasks]
    return [(task, root / f"{task}.{index}") for task in tasks for index in range(1, repeats + 1)]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--tree", type=Path, required=True)
    parser.add_argument("--panel", choices=sorted(name for name, panel in PANELS.items() if panel.suite == "dev"),
                        required=True)
    parser.add_argument("--panel-round", required=True)
    parser.add_argument("--llm-config", type=Path, required=True)
    parser.add_argument("--reason", required=True)
    parser.add_argument("--compare-round", required=True)
    parser.add_argument("--request-limit", type=int, default=60)
    parser.add_argument("--estimate-gb", type=float, default=0.3)
    parser.add_argument("--python", default=sys.executable)
    parser.add_argument("--storage-guard", type=Path, default=MAIN / "scripts/storage_guard.py",
                        help="main's scripts/storage_guard.py, which AGENTS.md requires for an older checkout")
    parser.add_argument("--tasks", default="", help="comma-separated subset of the panel, to resume a stopped round")
    parser.add_argument("--repeats", type=int, default=1, help="independent runs per task, each with its own ledger")
    parser.add_argument("--exploratory-reason", default="",
                        help="register an exploratory round instead of a panel round (bisection, defect location)")
    args = parser.parse_args()
    tree = args.tree.resolve()
    check = frozen_admission_check(tree)
    panel = PANELS[args.panel]
    tasks = [task for task in panel.tasks if not args.tasks or task in args.tasks.split(",")]
    if args.repeats < 1 or (args.repeats > 1 and not args.exploratory_reason):
        raise SystemExit("--repeats above 1 is for exploratory rounds; a panel round runs each task once")
    root = tree / "local/agent-eval" / args.panel_round
    environment = {**{key: value for key, value in os.environ.items() if not key.startswith("WORKBENCH_LLM_")},
                   "WORKBENCH_LLM_CONFIG_PATH": str(args.llm_config.resolve()), "LC_ALL": "en_US.UTF-8",
                   "LANG": "en_US.UTF-8", "WORKBENCH_AGENT_MODEL": NVIDIA_MODEL, "WORKBENCH_REASONING_EFFORT": "high"}
    for task, out in run_dirs(root, tasks, args.repeats):
        if (out / "tasks").is_dir():
            print(f"{task}: already has a record under {out}; skipped", flush=True)
            continue
        try:
            register(tree, {
                "out": str(out), "label": args.panel_round, "git_head": _git(tree, "rev-parse", "HEAD"),
                "product_tree": {path: _git(tree, "rev-parse", f"HEAD:{path}") for path in ("backend", "frontend")},
                "product_diff": product_diff(tree), "tasks": [task], "mode": panel.mode, "suite": panel.suite,
                "model": NVIDIA_MODEL, "route": "nvidia-free", "estimate_gb": args.estimate_gb, "replay_round": None,
                "runner": f"frozen {RUNNER} through scripts/agent_eval/frozen_baseline.py",
            }, reason=args.reason, compare_round=args.compare_round,
                repeat_reason=(f"{args.repeats} independent runs per task measure run-to-run variance of one tree"
                               if args.repeats > 1 else ""),
                **({"exploratory_reason": args.exploratory_reason} if args.exploratory_reason else
                   {"panel": args.panel, "panel_round": args.panel_round}))
        except RegistrationRefused as exc:
            print(f"{task}: registration refused: {exc}", file=sys.stderr)
            return 2
        out.mkdir(parents=True, exist_ok=True)
        with open(out / "run.log", "w", encoding="utf-8") as log:
            code = subprocess.run(task_command(tree, check, args.panel, task, out, args), cwd=tree, env=environment,
                                  stdout=log, stderr=subprocess.STDOUT).returncode
        print(f"{task} exit={code}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Evaluation round registry: every round states why it runs before it starts (rule of 2026-12-03).

v1.9.1 ran 142 evaluation rounds in 30 days, 28 of them replays of one recording, and
nothing asked what each round could change. A round now registers in
``local/agent-eval/ROUND_REGISTRY.jsonl`` before its first task. Registration refuses:

- a round without a reason (what changed since the compared round, and which result it can move);
- a round without a compared round (``none`` only for the first round of a question);
- a repeat of an identical round (same product tree, tasks, mode, suite, model and replay source)
  that left a result (a task ``record.json`` under its ``out``) unless ``--repeat-reason`` says why the
  repeat can tell something new; an attempt stopped before any task finished has no result to reuse, so
  it does not block its own rerun;
- a paid route (any CNY budget) without ``--paid-approval`` quoting the user's request for it;
- a live round (any route but replay; the sealed held-out suite has its own admission) that names neither a
  fixed retest panel (``--panel``, scripts/agent_eval/retest_panels.py) nor ``--exploratory-reason``
  (rule of 2026-12-04: only panel rounds can show progress; exploratory tasks are reported as tuned).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import time
from pathlib import Path

try:
    from .retest_panels import QR_CERTIFIED, check_panel_round
except ImportError:
    from retest_panels import QR_CERTIFIED, check_panel_round

REGISTRY = Path("local/agent-eval/ROUND_REGISTRY.jsonl")
MIN_REASON = 20
IDENTITY = ("product_tree", "product_diff", "tasks", "mode", "suite", "model", "replay_round")


class RegistrationRefused(ValueError):
    pass


def admitted(task: str) -> bool:
    """QR55 remains readable for historical scoring only. Other suites are independent."""
    return not task.startswith("qrdata.") or task in QR_CERTIFIED


def require_certified(tasks, panel=""):
    excluded = [task for task in tasks if not admitted(task)]
    if panel.strip() == "qr55-ask" or excluded:
        raise RegistrationRefused(f"Use qr-certified-ask. Historical or uncertified QR tasks: {excluded}")


def add_registry_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--reason", default="",
                        help="what changed since the compared round and which result this round can move")
    parser.add_argument("--compare-round", default="",
                        help="the round this one is compared with (path or label), or 'none' for a first round")
    parser.add_argument("--repeat-reason", default="",
                        help="why an identical earlier round must run again (variance, flaky provider, ...)")
    parser.add_argument("--paid-approval", default="",
                        help="the user's own words asking for this paid round, with the date")
    parser.add_argument("--panel", default="",
                        help="the fixed retest panel this live round belongs to (scripts/agent_eval/retest_panels.py)")
    parser.add_argument("--panel-round", default="",
                        help="one label shared by every invocation of the same panel round; defaults to --label")
    parser.add_argument("--exploratory-reason", default="",
                        help="why this live round runs outside a panel; it cannot be cited as progress")


def product_diff(root: Path, paths: tuple[str, ...] = ("backend", "frontend")) -> str:
    """Uncommitted product changes, new untracked files included, as one SHA-256."""
    def git(*args: str) -> str:
        return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, check=False).stdout
    digest = hashlib.sha256(git("diff", "HEAD", "--", *paths).encode())
    for name in sorted(git("ls-files", "--others", "--exclude-standard", "--", *paths).splitlines()):
        file = root / name
        if file.is_file():
            digest.update(f"\0{name}\0".encode() + hashlib.sha256(file.read_bytes()).digest())
    return digest.hexdigest()


def route_of(args: argparse.Namespace) -> str:
    if getattr(args, "replay_round", None) is not None:
        return "replay"
    if getattr(args, "round_budget_cny", None) is not None:
        return "paid"
    if getattr(args, "nvidia_free_ledger", None) is not None:
        return "nvidia-free"
    if getattr(args, "free_route_ledger", None) is not None:
        return "magpie-free"
    return "configured"


def _entries(registry: Path) -> list[dict]:
    if not registry.is_file():
        return []
    with registry.open(encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


def has_result(checkout: Path, entry: dict) -> bool:
    """The round's output holds at least one finished task record."""
    out = Path(str(entry.get("out") or ""))
    if not str(out).strip() or str(out) == ".":
        return True
    out = out if out.is_absolute() else checkout / out
    if out.parent.name == "ask" and out.parent.parent.name == "qrdata40":
        if (out.parents[2] / "replay-archive.json").is_file():
            return True
    return any(out.glob("tasks/*/record.json")) or any(out.glob("*/tasks/*/record.json"))


def _panel_fields(entry: dict, panel: str, panel_round: str, exploratory_reason: str) -> dict:
    live = entry.get("route") != "replay" and entry.get("suite") != "heldout"
    if panel.strip():
        problem = check_panel_round(entry, panel.strip())
        if problem:
            raise RegistrationRefused(f"{problem}; run the panel's own tasks, or register an exploratory round")
        label = panel_round.strip() or str(entry.get("label") or "").strip()
        if not label:
            raise RegistrationRefused("a panel round needs --panel-round (or --label) shared by all of its tasks")
        return {"panel": panel.strip(), "panel_round": label, "exploratory": False}
    if not live:
        return {"panel": None, "panel_round": None, "exploratory": False}
    if len(exploratory_reason.strip()) < MIN_REASON:
        raise RegistrationRefused(
            "a live round names --panel (a fixed retest panel run with the frozen runner and grader) or states "
            "--exploratory-reason; exploratory rounds locate defects but never count as progress")
    return {"panel": None, "panel_round": None, "exploratory": True, "exploratory_reason": exploratory_reason.strip()}


def register(checkout: Path, entry: dict, *, reason: str, compare_round: str,
             repeat_reason: str = "", paid_approval: str = "", panel: str = "", panel_round: str = "",
             exploratory_reason: str = "") -> dict:
    if len(reason.strip()) < MIN_REASON:
        raise RegistrationRefused(
            "state --reason: what changed since the compared round and which result it can move; "
            "a change a unit test or a single task can check does not need a round")
    if not compare_round.strip():
        raise RegistrationRefused("state --compare-round: the earlier round this one is compared with, or 'none'")
    if entry.get("route") == "paid" and len(paid_approval.strip()) < MIN_REASON:
        raise RegistrationRefused(
            "paid rounds need --paid-approval quoting the user's request with its date; the default is the free "
            "NVIDIA route (--nvidia-free-ledger)")
    panel_fields = _panel_fields(entry, panel, panel_round, exploratory_reason)
    require_certified(entry.get('tasks') or (), panel)
    registry = checkout / REGISTRY
    identity = {key: entry.get(key) for key in IDENTITY}
    earlier = [item for item in _entries(registry)
               if {key: item.get(key) for key in IDENTITY} == identity and has_result(checkout, item)]
    if earlier and len(repeat_reason.strip()) < MIN_REASON:
        raise RegistrationRefused(
            f"an identical round is already registered ({earlier[-1].get('out')}); reuse its result, or state "
            "--repeat-reason for what the repeat can tell that the earlier round cannot")
    record = {**entry, **panel_fields, "reason": reason.strip(), "compare_round": compare_round.strip(),
              "repeat_reason": repeat_reason.strip() or None, "paid_approval": paid_approval.strip() or None,
              "registered_at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    registry.parent.mkdir(parents=True, exist_ok=True)
    with registry.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
        handle.flush()
        os.fsync(handle.fileno())
    return record

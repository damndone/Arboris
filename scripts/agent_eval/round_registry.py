"""Evaluation round registry: every round states why it runs before it starts (rule of 2026-12-03).

v1.9.1 ran 142 evaluation rounds in 30 days, 28 of them replays of one recording, and
nothing asked what each round could change. A round now registers in
``local/agent-eval/ROUND_REGISTRY.jsonl`` before its first task. Registration refuses:

- a round without a reason (what changed since the compared round, and which result it can move);
- a round without a compared round (``none`` only for the first round of a question);
- a repeat of an identical round (same product tree, tasks, mode, suite, model and replay source)
  unless ``--repeat-reason`` says why the repeat can tell something new;
- a paid route (any CNY budget) without ``--paid-approval`` quoting the user's request for it.
"""

from __future__ import annotations

import argparse
import json
import os
import time
from pathlib import Path

REGISTRY = Path("local/agent-eval/ROUND_REGISTRY.jsonl")
MIN_REASON = 20
IDENTITY = ("product_tree", "product_diff", "tasks", "mode", "suite", "model", "replay_round")


class RegistrationRefused(ValueError):
    pass


def add_registry_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--reason", default="",
                        help="what changed since the compared round and which result this round can move")
    parser.add_argument("--compare-round", default="",
                        help="the round this one is compared with (path or label), or 'none' for a first round")
    parser.add_argument("--repeat-reason", default="",
                        help="why an identical earlier round must run again (variance, flaky provider, ...)")
    parser.add_argument("--paid-approval", default="",
                        help="the user's own words asking for this paid round, with the date")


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


def register(checkout: Path, entry: dict, *, reason: str, compare_round: str,
             repeat_reason: str = "", paid_approval: str = "") -> dict:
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
    registry = checkout / REGISTRY
    identity = {key: entry.get(key) for key in IDENTITY}
    earlier = [item for item in _entries(registry) if {key: item.get(key) for key in IDENTITY} == identity]
    if earlier and len(repeat_reason.strip()) < MIN_REASON:
        raise RegistrationRefused(
            f"an identical round is already registered ({earlier[-1].get('out')}); reuse its result, or state "
            "--repeat-reason for what the repeat can tell that the earlier round cannot")
    record = {**entry, "reason": reason.strip(), "compare_round": compare_round.strip(),
              "repeat_reason": repeat_reason.strip() or None, "paid_approval": paid_approval.strip() or None,
              "registered_at": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    registry.parent.mkdir(parents=True, exist_ok=True)
    with registry.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
        handle.flush()
        os.fsync(handle.fileno())
    return record

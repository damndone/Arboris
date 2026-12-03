"""Refuse work in a checkout whose AGENTS.md is behind main (rule of 2026-12-03).

Each worktree reads its own branch's AGENTS.md, so a long-lived version branch kept
following rules the user had already replaced. A checkout passes when its AGENTS.md
equals main's, or when it already contains main's latest AGENTS.md commit. A
checkout whose HEAD is exactly a release tag (``v*``) or a retired-worktree tag
(``archive/worktree/*``) is a frozen baseline and passes.

Run ``python3 scripts/rules_sync.py [--checkout PATH]``; the gate, the storage guard
launcher and every round preflight call ``behind_main``.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

MAIN_REFS = ("refs/heads/main", "refs/remotes/origin/main")
FROZEN_TAGS = ("v*", "archive/worktree/*")


def _git(checkout: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=checkout, capture_output=True, text=True, check=False)


def behind_main(checkout: Path) -> str | None:
    if _git(checkout, "rev-parse", "--is-inside-work-tree").stdout.strip() != "true":
        return None
    main = next((ref for ref in MAIN_REFS if _git(checkout, "rev-parse", "--verify", "--quiet", ref).returncode == 0),
                None)
    if main is None:
        return None
    latest = _git(checkout, "log", "-1", "--format=%H", main, "--", "AGENTS.md").stdout.strip()
    if not latest:
        return None
    if _git(checkout, "merge-base", "--is-ancestor", latest, "HEAD").returncode == 0:
        return None
    if any(_git(checkout, "describe", "--exact-match", "--tags", "--match", pattern, "HEAD").returncode == 0
           for pattern in FROZEN_TAGS):
        return None
    main_text = _git(checkout, "show", f"{main}:AGENTS.md").stdout
    local = checkout / "AGENTS.md"
    if local.is_file() and local.read_text(encoding="utf-8") == main_text:
        return None
    return (f"[rules] this checkout's AGENTS.md is behind {main} ({latest[:8]}). Fix: run `git merge main` in "
            f"{checkout}, resolve conflicts, and read AGENTS.md again before continuing.")


def require_current_rules(checkout: Path) -> None:
    if message := behind_main(checkout):
        print("FAIL " + message, file=sys.stderr)
        raise SystemExit(1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--checkout", type=Path, default=Path.cwd())
    found = behind_main(parser.parse_args().checkout.resolve())
    print("FAIL " + found if found else "RULES_SYNC ok")
    sys.exit(1 if found else 0)

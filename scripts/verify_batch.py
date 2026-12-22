"""Verify one batch of changes once: storage guard, the sharded suite, then the replay check.

The suite includes the repository lint (tests/test_lint_rules.py). The result is keyed by the tree's state
(HEAD plus the diff and untracked files of backend, scripts, tests and pyproject.toml): a passing state is
never verified twice, and a state that changed while the checks ran is refused, because the result would
describe neither version. The checks run one after the other: side by side they overloaded the host (both
took about three times as long, and the suite's timing budgets failed), and the suite goes first because
it fails sooner. Run it once per batch, after the targeted tests of each change pass.

    .venv/bin/python scripts/verify_batch.py [--shards N]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "local" / "verify-batch"
TREE_PATHS = ("backend", "scripts", "tests", "pyproject.toml")
ENV = {"LC_ALL": "en_US.UTF-8", "LANG": "en_US.UTF-8"}


def tree_state(root: Path = ROOT) -> str:
    """HEAD and a digest of every uncommitted byte under the verified paths."""

    def git(*args: str) -> bytes:
        return subprocess.check_output(["git", *args], cwd=root)

    digest = hashlib.sha256(git("diff", "HEAD", "--binary", "--", *TREE_PATHS))
    for name in sorted(git("ls-files", "--others", "--exclude-standard", "--", *TREE_PATHS).decode().splitlines()):
        digest.update(name.encode() + b"\0" + (root / name).read_bytes())
    return f"{git('rev-parse', 'HEAD').decode().strip()[:12]}-{digest.hexdigest()[:12]}"


def _tail(path: Path, lines: int) -> list[str]:
    text = path.read_text(errors="replace").splitlines() if path.exists() else []
    return [line for line in text if line.strip()][-lines:]


def verify(python: str, shards: int, *, replay_workers: int = 8, root: Path = ROOT, results: Path = RESULTS) -> int:
    state = tree_state(root)
    record = results / f"{state}.json"
    if record.exists() and json.loads(record.read_text()).get("passed"):
        print(f"{state} already verified: {record}")
        return 0
    folder = results / state
    folder.mkdir(parents=True, exist_ok=True)
    started = time.monotonic()
    guard = folder / "storage-guard.log"
    with open(guard, "w") as log:
        subprocess.run([python, "scripts/storage_guard.py", "--fix-clones"], cwd=root, stdout=log,
                       stderr=subprocess.STDOUT)
        guarded = subprocess.run([python, "scripts/storage_guard.py", "--estimate-gb", "1"], cwd=root, stdout=log,
                                 stderr=subprocess.STDOUT).returncode
    if guarded:
        print("\n".join(["storage guard FAILED; nothing ran:", *_tail(guard, 6)]))
        return 1
    checks = {"suite": [python, "scripts/test_shards.py", "--shards", str(shards)],
              "replay": [python, "scripts/agent_eval/replay_check.py", "--workers", str(replay_workers)]}
    outcome = {}
    for name, command in checks.items():
        began = time.monotonic()
        with open(folder / f"{name}.log", "w") as handle:
            code = subprocess.run(command, cwd=root, env={**os.environ, **ENV}, stdout=handle,
                                  stderr=subprocess.STDOUT).returncode
        outcome[name] = {"exit": code, "seconds": round(time.monotonic() - began)}
        if code:
            break
    after = tree_state(root)
    passed = len(outcome) == len(checks) and all(item["exit"] == 0 for item in outcome.values()) and after == state
    summary = {"state": state, "passed": passed, "checks": outcome, "seconds": round(time.monotonic() - started),
               "changed_during_run": after != state}
    (folder / "summary.json").write_text(json.dumps(summary, indent=1))
    for name in outcome:
        print(f"== {name}: exit {outcome[name]['exit']} in {outcome[name]['seconds']}s")
        print("\n".join(_tail(folder / f"{name}.log", 5 if name == "replay" else 2)))
    if after != state:
        print(f"REFUSED: the tree changed during the run ({state} -> {after}); the result describes neither. "
              "Do not edit while verifying; run again once.")
        return 1
    if passed:
        record.write_text(json.dumps(summary, indent=1))
    print(f"{'PASSED' if passed else 'FAILED'} {state} in {summary['seconds']}s; logs in {folder}")
    return 0 if passed else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--shards", type=int, default=10,
                        help="6 shards peaked at 5.6 GiB summed (2026-12-16); the host has 12 cores and 24 GiB")
    parser.add_argument("--replay-workers", type=int, default=8, help="replay tasks at once")
    parser.add_argument("--python", default=str(ROOT / ".venv" / "bin" / "python"))
    args = parser.parse_args(argv)
    return verify(args.python, args.shards, replay_workers=args.replay_workers)


if __name__ == "__main__":
    sys.exit(main())

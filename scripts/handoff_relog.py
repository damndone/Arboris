"""Record the v1.9.2 ledger's automated logs on the clean, frozen checkout."""

from __future__ import annotations

import argparse
import fcntl
import json
from pathlib import Path
import tempfile

import handoff_check as checker


LEDGER = Path("docs/superpowers/handoffs/2026-11-20-v1.9.2-codex-tasks.json")


def require_freeze(root: Path, freeze_sha: str) -> None:
    if checker.git("rev-parse", "HEAD", root=root).strip() != freeze_sha:
        raise ValueError("HEAD must match the full freeze SHA")
    if checker.git("status", "--porcelain", "--untracked-files=normal", root=root).strip():
        raise ValueError("the freeze checkout must be clean")


def retain_log(log: Path, root: Path) -> None:
    archive = Path(tempfile.mkdtemp(prefix=f"{log.stem}-", dir=log.parent))
    previous = log.rename(archive / log.name)
    print(f"Retained log at {previous.relative_to(root)}", flush=True)


def record_batch(root: Path, freeze_sha: str) -> None:
    require_freeze(root, freeze_sha)
    path = root / LEDGER
    ledger = json.loads(path.read_text())
    base = checker._base_commit(str(LEDGER), root)
    original = json.loads(checker.git("show", f"{base}:{LEDGER}", root=root))
    if checker._definitions(ledger) != checker._definitions(original):
        raise SystemExit("task definitions changed after handoff")

    directory = root / "local/handoff" / ledger["handoff_id"]
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / ".relog.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise SystemExit("a batch is already recording logs in this checkout") from exc
        for task in original["tasks"]:
            for spec in task["done_when"]:
                if spec["kind"] != "log":
                    continue
                task_id, name = task["id"], spec["name"]
                if (task_id, name) == ("D01", "host-gate"):
                    print("D01 host-gate is recorded separately in the host terminal")
                    continue
                require_freeze(root, freeze_sha)
                log = checker._log_path(ledger, task_id, name, root)
                command = ["sh", "-c", spec["suggested_command"]]
                if log.exists():
                    with log.open(encoding="utf-8", errors="replace") as stream:
                        header = [stream.readline().rstrip("\n") for _ in range(3)]
                    expected = [f"commit={freeze_sha}", "tree_clean=true", f"cmd={json.dumps(command)}"]
                    if header == expected and not checker._check_log(ledger, task_id, spec, root, str(LEDGER)):
                        print(f"Reusing {task_id} {name} at {freeze_sha}")
                        continue
                    retain_log(log, root)
                code = checker.record_log(path, task_id, name, command, root=root)
                try:
                    require_freeze(root, freeze_sha)
                except ValueError:
                    retain_log(log, root)
                    raise
                if code:
                    raise SystemExit(code)
                issues = checker._check_log(ledger, task_id, spec, root, str(LEDGER))
                if issues:
                    raise SystemExit("\n".join(issues))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--freeze-sha", required=True, help="the full commit SHA of the release freeze")
    try:
        record_batch(checker.ROOT, parser.parse_args().freeze_sha)
    except ValueError as error:
        raise SystemExit(str(error)) from error

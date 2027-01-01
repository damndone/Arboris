"""Daily commands of the v1.9.2 main line. Run them from the root of its worktree.

    .venv/bin/python evaluations/v1.9.2/main-line/main_line.py full LEDGER TASK [TASK ...]
    .venv/bin/python evaluations/v1.9.2/main-line/main_line.py totals
    .venv/bin/python evaluations/v1.9.2/main-line/main_line.py preview NAME

``full`` runs the backend suite, the replay check and every frontend check once on the committed code, and stores the
logs as evidence for each task. It refuses a tree with uncommitted changes. ``totals`` adds up the latest backend run.
``preview`` serves the interface on http://127.0.0.1:5273 without a model until it is interrupted or terminated, and keeps its state
under ``local/test-evidence/NAME``. Create the project there too, and stop the preview before ``full``.
"""
import argparse
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
FRONTEND = ("cd frontend && npx vitest run && npx tsc --noEmit -p . && npx eslint . && cd .. && "
            f"{sys.executable} scripts/generate_api_types.py --check && {sys.executable} scripts/lint_rules.py")
COUNT = re.compile(r"(\d+) (passed|failed|skipped|xfailed|xpassed|errors?)\b")


def preserve_evidence(ledger, tasks):
    local = ROOT / "local"
    request = json.loads((ROOT / ledger).read_bytes())
    name = request["handoff_id"]
    if (not set(tasks) <= {item["id"] for item in request["tasks"]}
            or any(not key or key in {".", ".."} or Path(key).name != key for key in [name, *tasks])):
        raise ValueError("Invalid evidence destination.")
    folder = local / "handoff" / name
    batch = "verify-" + uuid.uuid4().hex
    prior = []
    for task in tasks:
        for log in ("batch.log", "frontend.log"):
            path = folder / task / log
            if path.resolve() != path or path.exists() and (not path.is_file() or path.stat().st_nlink != 1):
                raise ValueError("Unsafe evidence path. Keep the active logs in private regular files.")
            if path.exists():
                prior.append(path)
    archive = folder / "previous" / batch
    if prior:
        if archive.resolve() != archive:
            raise ValueError("Unsafe evidence archive path.")
        archive.mkdir(parents=True, mode=0o700)
        for path in prior:
            saved = archive / path.relative_to(folder)
            saved.parent.mkdir(exist_ok=True, mode=0o700)
            with path.open("rb") as source, saved.open("xb") as target:
                shutil.copyfileobj(source, target)
                target.flush()
                os.fsync(target.fileno())
            if saved.stat().st_size != path.stat().st_size:
                raise OSError("The previous handoff log changed during preservation.")
    print(f"Preserve all test evidence and expanded replays. Test batch {batch}. "
          f"Prior handoff logs saved {len(prior)}. Planned removals 0.", flush=True)
    environment = {key: value for key, value in os.environ.items() if key != "PYTHONPATH"}
    environment.update(LC_ALL="en_US.UTF-8", LANG="en_US.UTF-8", WORKBENCH_TEST_EVIDENCE_BATCH=batch,
                       WORKBENCH_PRESERVE_EVIDENCE_ROOT=str(local.resolve()))
    return folder, environment


def recorded(ledger, task, name, command, environment):
    return subprocess.run([sys.executable, "scripts/handoff_check.py", "log", ledger, task, name, "--", *command],
                          cwd=ROOT, env=environment).returncode


def full(ledger, tasks, shards, replay_workers):
    if subprocess.run(["git", "status", "--porcelain"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip():
        raise SystemExit("Commit or set aside the changes first: the logs must describe a commit.")
    first, *others = tasks
    folder, environment = preserve_evidence(ledger, tasks)
    failed = recorded(ledger, first, "batch", [sys.executable, "scripts/verify_batch.py", "--shards", str(shards),
                                               "--replay-workers", str(replay_workers)], environment)
    failed |= recorded(ledger, first, "frontend", ["sh", "-c", FRONTEND], environment)
    for task in others:
        (folder / task).mkdir(parents=True, exist_ok=True)
        for name in ("batch.log", "frontend.log"):
            shutil.copyfile(folder / first / name, folder / task / name)
    totals()
    return failed


def totals():
    log = max((ROOT / "local" / "verify-batch").glob("*/suite.log"), key=lambda path: path.stat().st_mtime)
    counts = {}
    for line in log.read_text(encoding="utf-8").splitlines():
        if line.startswith("shard "):
            for number, kind in COUNT.findall(line):
                counts[kind] = counts.get(kind, 0) + int(number)
    print(log.parent.name, counts, "total", sum(counts.values()))
    return 0


def stop(*_):
    raise KeyboardInterrupt


def preview(name):
    for number in (signal.SIGINT, signal.SIGTERM):
        signal.signal(number, stop)
    state = ROOT / "local" / "test-evidence" / name / "state"
    state.mkdir(parents=True, exist_ok=True)
    environment = {key: value for key, value in os.environ.items() if not key.startswith("WORKBENCH_LLM_")}
    environment |= {
        "PYTHONPATH": str(ROOT / "backend"), "WORKBENCH_LLM_CONFIG_PATH": str(state / "llm-providers.json"),
        "WORKBENCH_ALLOWED_ORIGINS": "http://127.0.0.1:5273", "WORKBENCH_EGRESS_AUDIT_DIR": str(state / "audit"),
        "WORKBENCH_AGENT_RECOVERY_DIR": str(state / "recovery"), "WORKBENCH_DOMAIN_MEMORY_ROOT": str(state / "memory"),
        "VITE_API_PROXY_TARGET": "http://127.0.0.1:8072", "VITE_WORKBENCH_ASK_AI": "1"}
    servers = [subprocess.Popen([sys.executable, "-m", "uvicorn", "workbench.api:app", "--host", "127.0.0.1", "--port", "8072"],
                                cwd=ROOT / "backend", env=environment),
               subprocess.Popen([str(ROOT / "frontend/node_modules/.bin/vite"), "--host", "127.0.0.1", "--port", "5273", "--strictPort"],
                                cwd=ROOT / "frontend", env=environment)]
    try:
        while all(server.poll() is None for server in servers):
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        for server in servers:
            server.terminate()
    return max(server.wait() for server in servers)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser("full")
    run.add_argument("ledger")
    run.add_argument("tasks", nargs="+")
    run.add_argument("--shards", type=int, default=5)
    run.add_argument("--replay-workers", type=int, default=3)
    commands.add_parser("totals")
    commands.add_parser("preview").add_argument("name")
    chosen = parser.parse_args()
    if chosen.command == "preview":
        return preview(chosen.name)
    if chosen.command == "totals":
        return totals()
    return full(chosen.ledger, chosen.tasks, chosen.shards, chosen.replay_workers)


if __name__ == "__main__":
    sys.exit(main())

"""Mechanical check of a handoff ledger: what was asked, what was done, and whether it holds.

A handoff ledger (JSON) lists tasks with their allowed paths and their "done when" checks. The
person receiving the handoff fills only the top-level ``progress`` object. This script fails when:

- a task definition (anything outside ``progress``) differs from the version first committed;
- a commit after that version names no task id in its subject, or touches files outside the
  paths its tasks allow, or touches a forbidden path;
- a commit removes or changes lines of an existing test without a ``test_changes`` entry;
- a task marked done lacks its commits, a check command fails, or an evidence log is missing,
  failed, or was recorded on a commit that code changes have since superseded;
- the working tree has uncommitted changes.

Someone else working in the same branch meanwhile marks a commit ``(outside-handoff)`` in its subject.
It is listed in the report, and it fails when it touches a forbidden path, the ledger, or any path a
task allows: two writers never share a file.

Three situations every handoff meets are handled by rule, never by naming commits:

- merging ``main`` into the branch: commits that arrive from ``main`` are not the receiver's work and
  are not checked; in the merge commit, only files that differ from every parent (the conflict
  resolutions) count, and a resolution may not touch a forbidden path or a ledger;
- tightening a ratchet baseline (``scripts/lint_baselines/*.json``): a change that only lowers counts or
  drops entries is allowed in any task, forbidden path or not; raising one is always a problem;
- sibling ledgers committed in the same commit and folder: a commit that names only a sibling's
  tasks is checked by that sibling's ledger, and sibling ledgers count as always allowed.

Evidence logs are written by this script, so the exit code in them is the command's own (a
``cmd | tail`` pipeline reports tail's):

    .venv/bin/python scripts/handoff_check.py log <ledger> <task> <name> -- <command ...>
    .venv/bin/python scripts/handoff_check.py check <ledger> [--partial] [--no-run]
"""

from __future__ import annotations

import argparse
import fnmatch
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATUSES = {"open", "in_progress", "blocked", "done"}
TEST_FILE = re.compile(r"^(tests/.*\.py|frontend/src/.*\.test\.tsx?)$")
UPSTREAM_REFS = ("refs/heads/main", "refs/remotes/origin/main")
RATCHET_BASELINES = ("scripts/lint_baselines/*.json",)


def git(*args: str, root: Path = ROOT) -> str:
    return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True).stdout


def _matches(path: str, patterns: list[str]) -> bool:
    return any(fnmatch.fnmatchcase(path, pattern) or path == pattern for pattern in patterns)


def _definitions(ledger: dict) -> dict:
    return {key: value for key, value in ledger.items() if key != "progress"}


def _base_commit(ledger_path: str, root: Path) -> str:
    added = git("log", "--diff-filter=A", "--format=%H", "--", ledger_path, root=root).split()
    if not added:
        raise SystemExit(f"{ledger_path} is not committed; commit the ledger before handing it over")
    return added[-1]


def _log_path(ledger: dict, task: str, name: str, root: Path) -> Path:
    return root / "local" / "handoff" / ledger["handoff_id"] / task / f"{name}.log"


def _code_paths_changed(since: str, root: Path, ledger_path: str, evidence_only: list[str]) -> list[str]:
    changed = git("diff", "--name-only", since, "HEAD", root=root).split()
    return [path for path in changed if path != ledger_path and not _matches(path, evidence_only)]


def record_log(ledger_path: Path, task: str, name: str, command: list[str], root: Path = ROOT) -> int:
    ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
    if task not in {item["id"] for item in ledger["tasks"]}:
        raise SystemExit(f"unknown task {task}")
    path = _log_path(ledger, task, name, root)
    path.parent.mkdir(parents=True, exist_ok=True)
    head = git("rev-parse", "HEAD", root=root).strip()
    clean = not git("status", "--porcelain", "--untracked-files=normal", root=root).strip()
    with path.open("w", encoding="utf-8") as stream:
        stream.write(f"commit={head}\ntree_clean={str(clean).lower()}\ncmd={json.dumps(command)}\n")
        stream.flush()
        code = subprocess.run(command, cwd=root, stdout=stream, stderr=subprocess.STDOUT).returncode
        stream.write(f"\nexit={code}\n")
    print(f"{path.relative_to(root)}: exit={code}" + ("" if clean else " (tree was not clean: not valid evidence)"))
    return code


def _check_log(ledger: dict, task: str, spec: dict, root: Path, ledger_path: str) -> list[str]:
    path = _log_path(ledger, task, spec["name"], root)
    label = f"{task} log {spec['name']}"
    if not path.exists():
        return [f"{label}: missing; record it with `handoff_check.py log {ledger_path} {task} {spec['name']} -- ...`"]
    text = path.read_text(encoding="utf-8", errors="replace")
    header = dict(line.split("=", 1) for line in text.splitlines()[:3] if "=" in line)
    problems = []
    if not text.rstrip().endswith("exit=0"):
        problems.append(f"{label}: the command did not exit 0")
    if header.get("tree_clean") != "true":
        problems.append(f"{label}: recorded with uncommitted changes")
    commit = header.get("commit", "")
    try:
        git("merge-base", "--is-ancestor", commit, "HEAD", root=root)
    except subprocess.CalledProcessError:
        return problems + [f"{label}: recorded on {commit[:8] or '?'}, which is not in this branch"]
    later = _code_paths_changed(commit, root, ledger_path, ledger.get("evidence_only_paths", []))
    if later:
        problems.append(f"{label}: recorded on {commit[:8]}; code changed since ({', '.join(later[:4])}); record it again")
    if spec.get("must_match") and not re.search(spec["must_match"], text, re.M):
        problems.append(f"{label}: output does not match /{spec['must_match']}/")
    if spec.get("must_not_match") and re.search(spec["must_not_match"], text, re.M):
        problems.append(f"{label}: output matches /{spec['must_not_match']}/")
    return problems


def _removed_test_lines(commit: str, root: Path) -> list[str]:
    files = []
    for line in git("show", "--format=", "--numstat", "--diff-filter=MRD", commit, root=root).splitlines():
        added, removed, path = line.split("\t", 2)
        path = path.split(" => ")[-1].rstrip("}")
        if TEST_FILE.match(path) and removed not in {"0", "-"}:
            files.append(path)
    return files


def _upstream_refs(root: Path) -> list[str]:
    return [ref for ref in UPSTREAM_REFS
            if subprocess.run(["git", "rev-parse", "--verify", "--quiet", ref], cwd=root,
                              capture_output=True).returncode == 0]


def _is_ancestor(commit: str, ref: str, root: Path) -> bool:
    return subprocess.run(["git", "merge-base", "--is-ancestor", commit, ref], cwd=root,
                          capture_output=True).returncode == 0


def _upstream_merges(base: str, root: Path) -> dict[str, list[str]]:
    """Merge commits after ``base`` whose other parents all come from main, with those parents."""
    refs = _upstream_refs(root)
    merges = {}
    for commit in git("rev-list", "--merges", f"{base}..HEAD", root=root).split():
        others = git("show", "-s", "--format=%P", commit, root=root).split()[1:]
        if refs and all(any(_is_ancestor(parent, ref, root) for ref in refs) for parent in others):
            merges[commit] = others
    return merges


def _only_lowers(before, after) -> bool:
    if isinstance(before, dict) and isinstance(after, dict):
        return all(key in before and _only_lowers(before[key], value) for key, value in after.items())
    numeric = (int, float)
    return (isinstance(before, numeric) and isinstance(after, numeric) and not isinstance(after, bool)
            and after <= before)


def _ratchet_lowered(commit: str, path: str, root: Path) -> bool | None:
    """True when the commit only lowers a ratchet baseline, False when it raises it, None if not one."""
    if not _matches(path, list(RATCHET_BASELINES)):
        return None
    try:
        after = json.loads(git("show", f"{commit}:{path}", root=root))
    except subprocess.CalledProcessError:
        return True
    try:
        before = json.loads(git("show", f"{commit}^:{path}", root=root))
    except subprocess.CalledProcessError:
        return False
    return _only_lowers(before, after)


def _sibling_ledgers(relative: str, base: str, root: Path) -> dict[str, dict]:
    """Ledgers committed in the same commit and folder as this one: handed over together."""
    folder = str(Path(relative).parent)
    added = git("show", "--format=", "--name-only", "--diff-filter=A", base, root=root).split()
    siblings = {}
    for name in added:
        if name == relative or str(Path(name).parent) != folder or not name.endswith(".json"):
            continue
        try:
            other = json.loads((root / name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(other, dict) and isinstance(other.get("tasks"), list):
            siblings[name] = other
    return siblings

def check(ledger_path: Path, *, partial: bool, run: bool, root: Path = ROOT) -> tuple[list[str], list[str]]:
    relative = str(ledger_path.resolve().relative_to(root.resolve()))
    ledger = json.loads(ledger_path.read_text(encoding="utf-8"))
    base = _base_commit(relative, root)
    original = json.loads(git("show", f"{base}:{relative}", root=root))
    problems: list[str] = []
    report: list[str] = []
    if _definitions(ledger) != _definitions(original):
        problems.append("task definitions changed after the handoff; only `progress` may be edited")
    tasks = {task["id"]: task for task in original["tasks"]}
    progress = ledger.get("progress", {})
    for key, entry in progress.items():
        if key not in tasks:
            problems.append(f"progress names unknown task {key}")
        elif entry.get("status", "open") not in STATUSES:
            problems.append(f"{key}: status must be one of {sorted(STATUSES)}")

    tag = re.compile(r"\(([A-Z]\d+(?:,\s*[A-Z]\d+)*)\)")
    siblings = _sibling_ledgers(relative, base, root)
    sibling_tasks = {task["id"] for other in siblings.values() for task in other["tasks"]} - set(tasks)
    ledgers = [relative, *siblings]
    always = original.get("always_allowed", []) + ledgers
    forbidden = original.get("forbidden_paths", [])
    declared = {(task_id, change.get("path")) for task_id, entry in progress.items()
                for change in entry.get("test_changes", []) if change.get("reason", "").strip()}
    commits_by_task: dict[str, set[str]] = {task_id: set() for task_id in tasks}
    task_paths = [pattern for task in tasks.values() for pattern in task.get("allowed_paths", [])]
    merges = _upstream_merges(base, root)
    excluded = [f"^{parent}" for parents in merges.values() for parent in parents]
    for commit in git("rev-list", "--reverse", f"{base}..HEAD", *excluded, root=root).split():
        subject = git("show", "-s", "--format=%s", commit, root=root).strip()
        short = commit[:8]
        if commit in merges:
            resolved = git("diff-tree", "--cc", "--name-only", "-r", "--format=", commit, root=root).split()
            report.append(f"merge from main: {short}" + (f", resolved {', '.join(resolved)}" if resolved else ""))
            for path in resolved:
                if path in ledgers or _matches(path, forbidden):
                    problems.append(f"{short}: the merge from main resolves {path} differently from main; "
                                    "take main's version of forbidden paths and ledgers")
            continue
        files = git("show", "--format=", "--name-only", commit, root=root).split()
        named = [task_id.strip() for group in tag.findall(subject) for task_id in group.split(",")]
        if named and set(named) <= sibling_tasks:
            report.append(f"sibling handoff: {short} {subject[:70]}")
            continue
        named = [task_id for task_id in named if task_id in tasks]
        ratchets = {path: _ratchet_lowered(commit, path, root) for path in files}
        for path, lowered in ratchets.items():
            if lowered is False:
                problems.append(f"{short}: {path} is a ratchet baseline and may only go down")
        files = [path for path in files if ratchets[path] is None]
        if ratchets and not files and not named:
            continue
        if "(outside-handoff)" in subject:
            report.append(f"outside the handoff: {short} {subject[:70]}")
            for path in files:
                if path == relative or _matches(path, forbidden) or _matches(path, task_paths):
                    problems.append(f"{short} (outside-handoff): {path} belongs to the handoff or is forbidden")
            continue
        if not named:
            if files and all(_matches(path, always) for path in files):
                continue
            problems.append(f"{short} '{subject[:60]}': name its task in the subject, for example (C1)")
            continue
        for task_id in named:
            commits_by_task[task_id].add(commit)
        allowed = always + [pattern for task_id in named for pattern in tasks[task_id].get("allowed_paths", [])]
        for path in files:
            if _matches(path, forbidden):
                problems.append(f"{short}: {path} is forbidden in this handoff")
            elif not _matches(path, allowed):
                problems.append(f"{short}: {path} is outside the paths {', '.join(named)} allow")
        for path in _removed_test_lines(commit, root):
            if not any((task_id, path) in declared for task_id in named):
                problems.append(f"{short}: changes existing lines of {path}; add a test_changes entry with the reason "
                                "to progress, or keep the old assertions and add new ones")

    if git("status", "--porcelain", "--untracked-files=normal", root=root).strip():
        problems.append("the working tree has uncommitted changes; commit them under their task id")

    for task_id, task in tasks.items():
        entry = progress.get(task_id, {})
        status = entry.get("status", "open")
        report.append(f"{task['priority']:<3} {task_id:<4} {status:<12} {task['title']}"
                      + (f"  [{entry.get('blocked_reason')}]" if status == "blocked" else ""))
        if status != "done":
            if not partial:
                problems.append(f"{task_id} is {status}")
            continue
        listed = set(entry.get("commits", []))
        resolved = set()
        for sha in listed:
            try:
                resolved.add(git("rev-parse", "--verify", f"{sha}^{{commit}}", root=root).strip())
            except subprocess.CalledProcessError:
                problems.append(f"{task_id}: commit {sha} does not exist")
        if task.get("allowed_paths") and not commits_by_task[task_id]:
            problems.append(f"{task_id}: done, but no commit names ({task_id})")
        if resolved - commits_by_task[task_id]:
            problems.append(f"{task_id}: progress lists commits that do not name ({task_id}) after the handoff")
        for spec in task.get("done_when", []):
            if spec["kind"] == "log":
                problems.extend(_check_log(original, task_id, spec, root, relative))
            elif spec["kind"] == "command" and run:
                command = spec["run"].replace("{python}", sys.executable)
                result = subprocess.run(command, cwd=root, shell=True, capture_output=True, text=True)
                if result.returncode != 0:
                    tail = (result.stdout + result.stderr).strip().splitlines()[-3:]
                    problems.append(f"{task_id}: `{spec['run']}` exited {result.returncode}: {' | '.join(tail)[:300]}")
            elif spec["kind"] == "devline":
                events = (root / spec["path"]).read_text(encoding="utf-8")
                if f"handoff:{original['handoff_id']}:{task_id}" not in events:
                    problems.append(f"{task_id}: no devline event links handoff:{original['handoff_id']}:{task_id}")
    return problems, report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="action", required=True)
    log = sub.add_parser("log", help="run a command and record its evidence log")
    log.add_argument("ledger", type=Path)
    log.add_argument("task")
    log.add_argument("name")
    log.add_argument("command", nargs=argparse.REMAINDER)
    checker = sub.add_parser("check", help="verify the ledger against the branch")
    checker.add_argument("ledger", type=Path)
    checker.add_argument("--partial", action="store_true", help="do not fail on tasks that are not done yet")
    checker.add_argument("--no-run", action="store_true", help="skip the quick check commands")
    args = parser.parse_args(argv)
    if args.action == "log":
        command = args.command[1:] if args.command[:1] == ["--"] else args.command
        if not command:
            parser.error("give the command after --")
        return record_log(args.ledger, args.task, args.name, command)
    problems, report = check(args.ledger, partial=args.partial, run=not args.no_run)
    print("\n".join(report))
    print()
    for problem in problems:
        print(f"FAIL {problem}")
    print(f"{len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())

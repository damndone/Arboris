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
    .venv/bin/python scripts/handoff_check.py commit <ledger> -m "<subject> (C1)"
    .venv/bin/python scripts/handoff_check.py check <ledger> [--partial] [--no-run] [--at <commit>]

``commit`` applies the commit rules above to the staged files before it commits them: afterwards a wrong subject
or a mixed commit could only be corrected by rewriting history. ``check`` judges the branch as it stands, so a
closed handoff fails once later work lands; ``--at`` judges it at the commit that closed it.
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
TASK_TAG = re.compile(r"\(([A-Z]\d+(?:,\s*[A-Z]\d+)*)\)")
TEST_FILE = re.compile(r"^(tests/.*\.py|frontend/src/.*\.test\.tsx?)$")
UPSTREAM_REFS = ("refs/heads/main", "refs/remotes/origin/main")
RATCHET_BASELINES = ("scripts/lint_baselines/*.json",)


def git(*args: str, root: Path = ROOT) -> str:
    return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True).stdout


def _matches(path: str, patterns: list[str]) -> bool:
    return any(fnmatch.fnmatchcase(path, pattern) or path == pattern for pattern in patterns)


def _definitions(ledger: dict) -> dict:
    return {key: value for key, value in ledger.items() if key != "progress"}


def _base_commit(ledger_path: str, root: Path, end: str = "HEAD") -> str:
    added = git("log", "--diff-filter=A", "--format=%H", end, "--", ledger_path, root=root).split()
    if not added:
        raise SystemExit(f"{ledger_path} is not committed; commit the ledger before handing it over")
    return added[-1]


def _log_path(ledger: dict, task: str, name: str, root: Path) -> Path:
    return root / "local" / "handoff" / ledger["handoff_id"] / task / f"{name}.log"


def _code_paths_changed(since: str, root: Path, ledger_path: str, evidence_only: list[str],
                        end: str = "HEAD") -> list[str]:
    changed = git("diff", "--name-only", since, end, root=root).split()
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


def _check_log(ledger: dict, task: str, spec: dict, root: Path, ledger_path: str,
               end: str = "HEAD") -> list[str]:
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
        git("merge-base", "--is-ancestor", commit, end, root=root)
    except subprocess.CalledProcessError:
        return problems + [f"{label}: recorded on {commit[:8] or '?'}, which is not in this branch"]
    later = _code_paths_changed(commit, root, ledger_path, ledger.get("evidence_only_paths", []), end)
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


def _upstream_merges(base: str, root: Path, end: str = "HEAD") -> dict[str, list[str]]:
    """Merge commits after ``base`` whose other parents all come from main, with those parents."""
    refs = _upstream_refs(root)
    merges = {}
    for commit in git("rev-list", "--merges", f"{base}..{end}", root=root).split():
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



class _Scope:
    """What the commits of a handoff may touch, from its first committed ledger and the progress declared so far."""

    def __init__(self, ledger_path: Path, root: Path, at: str | None = None) -> None:
        self.root, self.end = root, at or "HEAD"
        self.relative = str(ledger_path.resolve().relative_to(root.resolve()))
        self.base = _base_commit(self.relative, root, self.end)
        self.original = json.loads(git("show", f"{self.base}:{self.relative}", root=root))
        text = git("show", f"{at}:{self.relative}", root=root) if at else ledger_path.read_text(encoding="utf-8")
        self.ledger = json.loads(text)
        self.tasks = {task["id"]: task for task in self.original["tasks"]}
        self.progress = self.ledger.get("progress", {})
        siblings = _sibling_ledgers(self.relative, self.base, root)
        self.sibling_tasks = {task["id"] for other in siblings.values() for task in other["tasks"]} - set(self.tasks)
        self.ledgers = [self.relative, *siblings]
        self.always = self.original.get("always_allowed", []) + self.ledgers
        self.forbidden = self.original.get("forbidden_paths", [])
        self.task_paths = [pattern for task in self.tasks.values() for pattern in task.get("allowed_paths", [])]
        self.declared = {(task_id, change.get("path")) for task_id, entry in self.progress.items()
                         for change in entry.get("test_changes", []) if change.get("reason", "").strip()}

    def judge(self, commit: str) -> tuple[list[str], list[str], list[str]]:
        """The problems of one commit, the lines it adds to the report, and the tasks it counts for."""
        problems: list[str] = []
        subject = git("show", "-s", "--format=%s", commit, root=self.root).strip()
        short = commit[:8]
        files = git("show", "--format=", "--name-only", commit, root=self.root).split()
        named = [task_id.strip() for group in TASK_TAG.findall(subject) for task_id in group.split(",")]
        if named and set(named) <= self.sibling_tasks:
            return problems, [f"sibling handoff: {short} {subject[:70]}"], []
        named = [task_id for task_id in named if task_id in self.tasks]
        ratchets = {path: _ratchet_lowered(commit, path, self.root) for path in files}
        for path, lowered in ratchets.items():
            if lowered is False:
                problems.append(f"{short}: {path} is a ratchet baseline and may only go down")
        files = [path for path in files if ratchets[path] is None]
        if ratchets and not files and not named:
            return problems, [], []
        if "(outside-handoff)" in subject:
            for path in files:
                if path == self.relative or _matches(path, self.forbidden) or _matches(path, self.task_paths):
                    problems.append(f"{short} (outside-handoff): {path} belongs to the handoff or is forbidden; "
                                    "commit a task's files under its id, apart from the outside files")
            return problems, [f"outside the handoff: {short} {subject[:70]}"], []
        if not named:
            if not files or not all(_matches(path, self.always) for path in files):
                problems.append(f"{short} '{subject[:60]}': name its task in the subject, for example (C1)")
            return problems, [], []
        allowed = self.always + [pattern for task_id in named
                                 for pattern in self.tasks[task_id].get("allowed_paths", [])]
        for path in files:
            if _matches(path, self.forbidden):
                problems.append(f"{short}: {path} is forbidden in this handoff")
            elif not _matches(path, allowed):
                problems.append(f"{short}: {path} is outside the paths {', '.join(named)} allow")
        for path in _removed_test_lines(commit, self.root):
            if not any((task_id, path) in self.declared for task_id in named):
                problems.append(f"{short}: changes existing lines of {path}; add a test_changes entry with the reason "
                                "to progress, or keep the old assertions and add new ones")
        return problems, [], named


def commit_staged(ledger_path: Path, message: str, root: Path = ROOT) -> list[str]:
    """Commit the staged files when the handoff allows them under this message; otherwise return why it does not.

    The check judges finished commits, and a branch keeps its history, so a wrong subject has to be caught first.
    """
    scope = _Scope(ledger_path, root)
    tree = git("write-tree", root=root).strip()
    if tree == git("rev-parse", "HEAD^{tree}", root=root).strip():
        return ["nothing is staged"]
    trial = git("commit-tree", tree, "-p", "HEAD", "-m", message, root=root).strip()
    problems, _, _ = scope.judge(trial)
    if not problems:
        git("commit", "-q", "-m", message, root=root)
    return [problem.replace(trial[:8], "this commit", 1) for problem in problems]


def check(ledger_path: Path, *, partial: bool, run: bool, root: Path = ROOT,
          at: str | None = None) -> tuple[list[str], list[str]]:
    """Judge the branch as it stands, or a closed handoff as it stood ``at`` a commit.

    Later work belongs to other ledgers, so a closed handoff passes only where it was closed. ``at`` reads the ledger
    and the history there and runs no command, because the checkout holds a later version.
    """
    scope = _Scope(ledger_path, root, at)
    relative, base, original, ledger = scope.relative, scope.base, scope.original, scope.ledger
    tasks, progress = scope.tasks, scope.progress
    problems: list[str] = []
    report: list[str] = []
    if _definitions(ledger) != _definitions(original):
        problems.append("task definitions changed after the handoff; only `progress` may be edited")
    for key, entry in progress.items():
        if key not in tasks:
            problems.append(f"progress names unknown task {key}")
        elif entry.get("status", "open") not in STATUSES:
            problems.append(f"{key}: status must be one of {sorted(STATUSES)}")

    commits_by_task: dict[str, set[str]] = {task_id: set() for task_id in tasks}
    merges = _upstream_merges(base, root, scope.end)
    excluded = [f"^{parent}" for parents in merges.values() for parent in parents]
    for commit in git("rev-list", "--reverse", f"{base}..{scope.end}", *excluded, root=root).split():
        if commit in merges:
            short = commit[:8]
            resolved = git("diff-tree", "--cc", "--name-only", "-r", "--format=", commit, root=root).split()
            report.append(f"merge from main: {short}" + (f", resolved {', '.join(resolved)}" if resolved else ""))
            for path in resolved:
                if path in scope.ledgers or _matches(path, scope.forbidden):
                    problems.append(f"{short}: the merge from main resolves {path} differently from main; "
                                    "take main's version of forbidden paths and ledgers")
            continue
        found, lines, named = scope.judge(commit)
        problems.extend(found)
        report.extend(lines)
        for task_id in named:
            commits_by_task[task_id].add(commit)

    if at is None and git("status", "--porcelain", "--untracked-files=normal", root=root).strip():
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
                problems.extend(_check_log(original, task_id, spec, root, relative, scope.end))
            elif spec["kind"] == "command" and run and at is None:
                command = spec["run"].replace("{python}", sys.executable)
                result = subprocess.run(command, cwd=root, shell=True, capture_output=True, text=True)
                if result.returncode != 0:
                    tail = (result.stdout + result.stderr).strip().splitlines()[-3:]
                    problems.append(f"{task_id}: `{spec['run']}` exited {result.returncode}: {' | '.join(tail)[:300]}")
            elif spec["kind"] == "devline":
                events = git("show", f"{at}:{spec['path']}", root=root) if at else (
                    root / spec["path"]).read_text(encoding="utf-8")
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
    checker.add_argument("--at", help="judge a closed handoff at this commit; no check command runs")
    committer = sub.add_parser("commit", help="commit the staged files if the handoff allows them")
    committer.add_argument("ledger", type=Path)
    committer.add_argument("-m", "--message", required=True)
    args = parser.parse_args(argv)
    if args.action == "commit":
        refused = commit_staged(args.ledger, args.message)
        print("\n".join(f"FAIL {problem}" for problem in refused) or git("log", "-1", "--format=%h %s").strip())
        return 1 if refused else 0
    if args.action == "log":
        command = args.command[1:] if args.command[:1] == ["--"] else args.command
        if not command:
            parser.error("give the command after --")
        return record_log(args.ledger, args.task, args.name, command)
    problems, report = check(args.ledger, partial=args.partial, run=not args.no_run, at=args.at)
    print("\n".join(report))
    print()
    for problem in problems:
        print(f"FAIL {problem}")
    print(f"{len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())

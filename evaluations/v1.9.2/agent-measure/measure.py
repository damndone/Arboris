"""Agent measurements for v1.9.2, run from the product checkout whose tree recorded the tapes.

Subcommands:

``dev18-compare <round root> <v1.9.1 regraded root> <round registry> <label template>``
    Set a dev18 panel round beside the v1.9.1 round on the same panel, task by task. Both sides are graded by grader
    v2. Requests and tokens come from each task's budget ledger, because a task stopped at its request limit keeps no
    usage in its grade. Tasks that exploratory rounds touched are read from the registry and reported apart.

``replay <out root> <corpus>=<mode>:<suite>:<model>:<recorded round label>:<round folder> [...] [--workers N]``
    Replay each recorded task once, with no model or network request, under the live round's settings, with the line
    tracer in ``trace_site`` on. Lines land in ``<out root>/lines/<corpus>/<mode>/<task>``.

``summarize <out root> <baseline tag>``
    Which backend lines the traced replays reached, beside the lines added since the tag. "Body lines" are lines
    inside functions and methods, so lines run by importing do not count as use. A function is "entered" when any
    of its body lines ran; a name is "unreferenced" when no file under backend, scripts, tests or frontend mentions
    it again.

``fidelity <out root>``
    Each traced replay against its recording, tool result by tool result, up to the first difference.

``test-reach <summary.json.gz> <traced test lines folder>``
    Which functions the replays never entered are still run by the traced tests. A trace that a test's child process
    left empty is listed as unreadable and adds nothing.

Every subcommand but ``replay`` prints JSON.
"""

from __future__ import annotations

import argparse
import ast
import gzip
import json
import os
import re
import subprocess
import sys
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from itertools import zip_longest
from pathlib import Path

def _grade_row(grade: Path, ledger: Path) -> dict:
    task = json.loads(grade.read_text())["tasks"][0]
    budget = json.loads(ledger.read_text()) if ledger.is_file() else {}
    record = json.loads(next(grade.parent.glob("tasks/*/record.json")).read_text())
    estimate = task.get("estimate") or {}
    best = estimate.get("best") or {}
    usage = task.get("usage") or {}
    return dict(
        status=task["status"], stop=task.get("stop_reason"), done=bool(task.get("completed_marker")),
        fam=bool(task.get("appropriate_family_used")), rec=bool(estimate.get("recovered")),
        tol=bool(best.get("within_tolerance")), cov=bool(best.get("covers_truth")), est=best.get("estimate"),
        truth=estimate.get("truth"), nudges=task.get("nudges") or 0, calls=task.get("tool_calls") or 0,
        rej=task.get("tool_rejections") or 0, capped=task["status"] == "round_budget_stopped",
        req=budget.get("requests", usage.get("provider_calls") or 0),
        ptok=budget.get("prompt_tokens", usage.get("prompt_tokens") or 0),
        ctok=budget.get("completion_tokens", usage.get("completion_tokens") or 0),
        wall=record.get("elapsed_s") or 0,
    )


def _totals(rows: list[dict]) -> dict:
    return dict(
        n=len(rows), completed=sum(r["done"] for r in rows), family=sum(r["fam"] for r in rows),
        recovered=sum(r["rec"] for r in rows), within_tolerance=sum(r["tol"] for r in rows),
        covers_truth=sum(r["cov"] for r in rows), all_three=sum(r["done"] and r["fam"] and r["rec"] for r in rows),
        nudge_budget_stops=sum(r["stop"] == "nudge_budget" for r in rows),
        request_limit_stops=sum(r["capped"] for r in rows), requests=sum(r["req"] for r in rows),
        prompt_tokens=sum(r["ptok"] for r in rows), completion_tokens=sum(r["ctok"] for r in rows),
        wall_minutes=round(sum(r["wall"] for r in rows) / 60, 1), tool_calls=sum(r["calls"] for r in rows),
        tool_rejections=sum(r["rej"] for r in rows), nudges=sum(r["nudges"] for r in rows),
    )


def dev18_compare(round_root: Path, baseline_root: Path, registry: Path, label: str) -> dict:
    sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts/agent_eval"))
    from retest_panels import tuned_tasks

    tuned = set(tuned_tasks(registry))
    result = {}
    for mode in ("ask", "auto"):
        tasks = {}
        for folder in sorted((round_root / "dev18" / mode).glob("*.open")):
            new = _grade_row(folder / "grades-v2.json", round_root / "ledgers" / label.format(mode=mode) / folder.name / "budget.json")
            base = baseline_root / mode / folder.name
            old = _grade_row(base / "grades-v2.json", base / "budget.json")
            tasks[folder.name] = dict(tuned=folder.name in tuned, v191=old, v192=new)
        groups = {"all": list(tasks), "tuned": [t for t in tasks if tasks[t]["tuned"]],
                  "untouched": [t for t in tasks if not tasks[t]["tuned"]]}
        result[mode] = dict(
            tasks=tasks,
            totals={g: {v: _totals([tasks[t][v] for t in names]) for v in ("v191", "v192")} for g, names in groups.items()},
        )
    return result


TRACE_SITE = Path(__file__).resolve().parent / "trace_site"


REASON = ("Code-usage measurement: replay the recorded rounds on the product tree that recorded them, with a line "
          "tracer outside the product, to find which Agent code the recorded model calls reach. Moves no score.")


def tasks_of(round_folder: Path) -> list[tuple[str, Path]]:
    found = {}
    for tape in sorted(round_folder.rglob("tasks/*/provider_tape.jsonl*")):
        if "attempt0" in str(tape) or "interrupted" in tape.parts:
            continue
        name = tape.parent.name.rsplit(".r", 1)[0]
        if name in found:
            raise ValueError(f"two tapes for {name} under {round_folder}")
        found[name] = tape.parents[2]
    return sorted(found.items())


def _replay_task(checkout: Path, out: Path, corpus: str, mode: str, suite: str, model: str, label: str, task: str,
           source: Path) -> tuple[str, int]:
    sys.path.insert(0, str(checkout / "scripts"))
    from agent_eval_v192_state import worker_state_dirs

    folder = out / "runs" / corpus / mode / task
    lines = out / "lines" / corpus / mode / task
    if folder.exists():
        return task, 0 if any(lines.glob("*.json")) else 99
    folder.mkdir(parents=True)
    env = {**os.environ, **worker_state_dirs(folder),
           "PYTHONPATH": f"{TRACE_SITE}{os.pathsep}{checkout / 'backend'}", "LC_ALL": "en_US.UTF-8", "LANG": "en_US.UTF-8",
           "WORKBENCH_AGENT_MODEL": model, "WORKBENCH_REASONING_EFFORT": "high", "WORKBENCH_EVAL_RETRY_DELAYS_S": "0",
           "CODE_USAGE_OUT": str(lines), "CODE_USAGE_PREFIX": str(checkout / "backend" / "workbench")}
    env.pop("WORKBENCH_AGENT_PROGRESSIVE", None)
    command = [sys.executable, str(checkout / "scripts/agent_eval_run.py"), "--out", str(folder), "--suite", suite,
               "--tasks", task, "--repeat", "1", "--mode", mode, "--transport", "headless", "--max-nudges", "8",
               "--max-wall-s", "1800", "--estimate-gb", "0.05", "--replay-round", str(source), "--reason", REASON,
               "--compare-round", label]
    with open(folder / "run.log", "w") as log:
        code = subprocess.run(command, cwd=checkout, env=env, stdout=log, stderr=subprocess.STDOUT).returncode
    return task, code


def replay_rounds(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="measure.py replay")
    parser.add_argument("out", type=Path)
    parser.add_argument("corpora", nargs="+")
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--only", default="")
    args = parser.parse_args(argv)
    checkout = Path.cwd().resolve()
    sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts"))
    from agent_eval.round_registry import admitted, require_certified
    require_certified(args.only.split(","))
    jobs = []
    for spec in args.corpora:
        corpus, _, rest = spec.partition("=")
        mode, suite, model, label, folder = rest.split(":", 4)
        for task, source in tasks_of(Path(folder).resolve()):
            if admitted(task) and (not args.only or task in args.only.split(",")):
                jobs.append((corpus, mode, suite, model, label, task, source))
    if not jobs:
        parser.error("No eligible recordings")
    failed = []
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        for job, (task, code) in zip(jobs, pool.map(lambda j: _replay_task(checkout, args.out.resolve(), *j), jobs)):
            print(f"{job[0]}/{job[1]}/{task} exit {code}", flush=True)
            if code:
                failed.append(f"{job[0]}/{job[1]}/{task}")
    (args.out / "replay_jobs.json").write_text(json.dumps({"jobs": [list(map(str, j)) for j in jobs], "failed": failed}, indent=1))
    return 1 if failed else 0


PACKAGE = Path("backend/workbench")


def executable_lines(source: str, filename: str) -> tuple[set[int], set[int]]:
    """All executable lines, and the lines inside function and method bodies (not run merely by importing)."""
    lines: set[int] = set()
    bodies: set[int] = set()
    stack = [(compile(source, filename, "exec"), False)]
    while stack:
        code, inside = stack.pop()
        own = {line for _, _, line in code.co_lines() if line is not None}
        lines.update(own)
        function = inside or bool(code.co_flags & 0x02)
        if function:
            bodies.update(own)
        stack.extend((const, function) for const in code.co_consts if hasattr(const, "co_lines"))
    return lines, bodies - {line for line in lines if line not in bodies}


def added_lines(tag: str) -> dict[str, set[int]]:
    diff = subprocess.run(["git", "diff", "--unified=0", "--no-color", tag, "HEAD", "--", str(PACKAGE)],
                          capture_output=True, text=True, check=True).stdout
    added: dict[str, set[int]] = defaultdict(set)
    current = None
    for line in diff.splitlines():
        if line.startswith("+++ "):
            current = line[6:] if line.startswith("+++ b/") else None
        elif line.startswith("@@") and current:
            start, _, count = re.match(r"@@ -\S+ \+(\d+)(,(\d+))? @@", line).groups()
            count = int(count) if count is not None else 1
            added[current].update(range(int(start), int(start) + count))
    return added


def area(relative: str) -> str:
    parts = Path(relative).parts
    return "/".join(parts[:3]) if len(parts) > 3 else "/".join(parts[:2]) + "/(top level)"


def functions(tree: ast.AST) -> list[tuple[str, int, int]]:
    found = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            found.append((node.name, node.lineno, node.end_lineno or node.lineno))
    return found


def summarize(out: Path, tag: str) -> dict:
    root = Path.cwd().resolve()
    hits: dict[str, set[int]] = defaultdict(set)
    per_corpus: dict[str, dict[str, set[int]]] = defaultdict(lambda: defaultdict(set))
    tasks = 0
    for trace in sorted((out / "lines").glob("*/*/*/*.json")):
        corpus = trace.parts[-4]
        tasks += 1
        for name, lines in json.loads(trace.read_text())["files"].items():
            relative = str(Path(name).resolve().relative_to(root))
            hits[relative].update(lines)
            per_corpus[corpus][relative].update(lines)
    added = added_lines(tag)
    words = Counter()
    for folder in ("backend", "scripts", "tests", "frontend/src"):
        for path in (root / folder).rglob("*"):
            if path.suffix in {".py", ".ts", ".tsx"} and "node_modules" not in path.parts and path.is_file():
                words.update(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", path.read_text(errors="ignore")))
    areas: dict[str, dict] = defaultdict(lambda: defaultdict(int))
    files = {}
    never_entered = []
    for path in sorted((root / PACKAGE).rglob("*.py")):
        relative = str(path.relative_to(root))
        source = path.read_text()
        executable, body = executable_lines(source, str(path))
        ran = hits.get(relative, set()) & executable
        new = added.get(relative, set()) & executable
        body_ran = ran & body
        body_new = new & body
        record = dict(executable=len(executable), ran=len(ran), added=len(new), added_ran=len(new & ran),
                      body=len(body), body_ran=len(body_ran), body_added=len(body_new),
                      body_added_ran=len(body_new & body_ran), imported=bool(ran))
        files[relative] = record
        bucket = areas[area(relative)]
        bucket["files"] += 1
        bucket["files_imported"] += record["imported"]
        for key in ("executable", "ran", "added", "added_ran", "body", "body_ran", "body_added", "body_added_ran"):
            bucket[key] += record[key]
        if not relative.startswith(str(PACKAGE / "agent")):
            continue
        for name, first, last in functions(ast.parse(source)):
            body = {line for line in executable if first < line <= last}
            if body and not body & ran:
                mentions = words[name]
                never_entered.append(dict(file=relative, function=name, line=first, lines=last - first + 1,
                                          added_since_tag=bool(body & added.get(relative, set())),
                                          mentions=mentions))
    totals = defaultdict(int)
    for bucket in areas.values():
        for key, value in bucket.items():
            totals[key] += value
    return dict(tag=tag, traced_tasks=tasks, totals=dict(totals),
                corpus_lines_ran={c: sum(len(v) for v in files_.values()) for c, files_ in per_corpus.items()},
                areas={k: dict(v) for k, v in sorted(areas.items())}, files=files,
                agent_functions_never_entered=sorted(never_entered, key=lambda f: -f["lines"]))


def fidelity(out: Path) -> dict:
    sys.path[:0] = ["scripts/agent_eval", "scripts", "backend"]
    from replay_round import _change, _tool_results

    rows = []
    for corpus, mode, _suite, _model, _label, task, source in json.loads((out / "replay_jobs.json").read_text())["jobs"]:
        recorded = json.loads(next(Path(source).glob(f"tasks/{task}*/record.json")).read_text())
        replayed = json.loads(next((out / "runs" / corpus / mode / task).glob("tasks/*/record.json")).read_text())
        old, new = _tool_results(recorded), _tool_results(replayed)
        aligned, first = 0, None
        for before, after in zip_longest(old, new):
            first = _change(before, after, aligned)
            if first:
                break
            aligned += 1
        rows.append(dict(corpus=corpus, mode=mode, task=task, recorded_status=recorded.get("status"),
                         replayed_status=replayed.get("status"), recorded_results=len(old), aligned=aligned,
                         first_change=first and first["reason"]))
    return dict(tasks=len(rows), recorded_results=sum(r["recorded_results"] for r in rows),
                aligned=sum(r["aligned"] for r in rows), diverged=[r for r in rows if r["first_change"]], rows=rows)


def test_reach(summary_path: Path, traces: Path) -> dict:
    root = str(Path.cwd().resolve())
    summary = json.loads(gzip.open(summary_path).read())
    reached: dict[str, set[int]] = defaultdict(set)
    unreadable = []
    for trace in sorted(traces.glob("*.json")):
        try:
            files = json.loads(trace.read_text())["files"]
        except (ValueError, KeyError):
            unreadable.append(trace.name)
            continue
        for name, lines in files.items():
            if name.startswith(root + "/"):
                reached[name[len(root) + 1:]].update(lines)
    tested, untested = [], []
    for function in summary["agent_functions_never_entered"]:
        first, last = function["line"], function["line"] + function["lines"] - 1
        hit = any(first < line <= last for line in reached.get(function["file"], ()))
        (tested if hit else untested).append(function)
    areas: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for label, rows in (("tested", tested), ("untested", untested)):
        for row in rows:
            parts = row["file"].split("/")
            area = parts[3] if len(parts) > 4 else "(top level files)"
            areas[area][label + "_functions"] += 1
            areas[area][label + "_lines"] += row["lines"]
    return dict(
        unreadable_traces=unreadable,
        never_entered=len(tested) + len(untested),
        tested=dict(functions=len(tested), lines=sum(r["lines"] for r in tested)),
        untested=dict(functions=len(untested), lines=sum(r["lines"] for r in untested),
                      added_since_tag=sum(r["added_since_tag"] for r in untested)),
        areas={k: dict(v) for k, v in sorted(areas.items())},
        untested_functions=sorted(untested, key=lambda r: (r["file"], r["line"])),
    )



def main(argv: list[str]) -> int:
    if not argv:
        raise SystemExit(__doc__)
    command, rest = argv[0], argv[1:]
    if command == "replay":
        return replay_rounds(rest)
    readers = {
        "dev18-compare": (4, lambda a: dev18_compare(Path(a[0]), Path(a[1]), Path(a[2]), a[3])),
        "summarize": (2, lambda a: summarize(Path(a[0]), a[1])),
        "fidelity": (1, lambda a: fidelity(Path(a[0]))),
        "test-reach": (2, lambda a: test_reach(Path(a[0]), Path(a[1]))),
    }
    if command not in readers or len(rest) != readers[command][0]:
        raise SystemExit(__doc__)
    print(json.dumps(readers[command][1](rest), indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

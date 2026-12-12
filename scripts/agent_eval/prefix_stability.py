"""How much of each replayed request a prompt cache could reuse: within a task and across tasks.

Reads the replayed_requests.jsonl lines a replay writes (scripts/agent_eval/recorder.py, one line
per request: the tools' and each message's SHA-256) and reports
- per task, whether every request extends the previous one byte for byte (append-only), and where not;
- across tasks, how many distinct leading prefixes there are of 1, 2, ... messages, and their size.

Run: .venv/bin/python scripts/agent_eval/prefix_stability.py <replay out folder> [--json out.json]
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path


if __package__:
    from .dispatch_timing import summarize_dispatch
    from .tape_rows import rows as _rows
else:
    from dispatch_timing import summarize_dispatch
    from tape_rows import rows as _rows


def _usage(row):
    status = row.get("status")
    if not isinstance(status, int) or not 200 <= status < 300:
        return {"attempts": 1, "throttled" if status == 429 else "failed": 1}
    usage = row.get("usage") or {}
    details = usage.get("prompt_tokens_details") or {}
    counts = {"attempts": 1, "successes": 1}
    total = usage.get("prompt_tokens")
    if type(total) is not int or total < 0:
        return dict(counts, unknown_input=1, unknown_cache=1)
    counts["input"] = total
    hits = [n for n in (usage.get("prompt_cache_hit_tokens"), details.get("cached_tokens")) if n is not None]
    miss = usage.get("prompt_cache_miss_tokens")
    if (not hits or any(type(n) is not int or n != hits[0] or not 0 <= n <= total for n in hits)
            or miss is not None and (type(miss) is not int or miss != total - hits[0])):
        return dict(counts, unknown_cache=1)
    return dict(counts, cached=hits[0], uncached=total - hits[0])


def _tapes(folder):
    for path in folder.rglob("provider_tape.jsonl*"):
        if path.name not in {"provider_tape.jsonl", "provider_tape.jsonl.gz"} or path.parent.parent.name != "tasks":
            continue
        if path.suffix == ".gz" and path.with_suffix("").exists():
            raise ValueError(f"Two tapes for one run in {path.parent}")
        archived = any(part.startswith("attempt") for part in path.relative_to(folder).parts[:-3])
        yield path, archived


def dispatch_report(folder: Path) -> dict:
    return summarize_dispatch(folder, (path for path, archived in _tapes(folder) if not archived), _rows)


def provider_usage(folder: Path) -> dict:
    """Count recorded inputs separately from grades. First success per final run excludes archived attempts."""
    totals = {name: Counter() for name in ("all", "final", "first")}
    for path, archived in _tapes(folder):
        first = True
        for row in _rows(path):
            counts = _usage(row)
            totals["all"].update(counts)
            if not archived:
                totals["final"].update(counts)
                if first and counts.get("successes"):
                    totals["first"].update(counts)
                    first = False
    return totals


def report(folder: Path) -> dict:
    tasks = {}
    first_requests = []
    same = ordered_pairs = same_ordered = 0
    all_tools, ordered_tools = set(), set()
    for path in sorted(folder.glob("qrdata40/ask/*/tasks/*/replayed_requests.jsonl*")):
        if path.name not in {"replayed_requests.jsonl", "replayed_requests.jsonl.gz"}:
            continue
        if path.suffix == ".gz" and path.with_suffix("").exists():
            raise ValueError(f"Two request profiles for one run in {path.parent}")
        requests = _rows(path)
        earlier = next(requests, None)
        if earlier is None:
            continue
        first_requests.append(earlier)
        all_tools.add(earlier["tools_sha256"])
        if digest := earlier.get("tools_ordered_sha256"):
            ordered_tools.add(digest)
        count = 1
        breaks = []
        for index, later in enumerate(requests, start=1):
            all_tools.add(later["tools_sha256"])
            same += later["tools_sha256"] == earlier["tools_sha256"]
            if digest := later.get("tools_ordered_sha256"):
                ordered_tools.add(digest)
                if previous := earlier.get("tools_ordered_sha256"):
                    ordered_pairs += 1
                    same_ordered += digest == previous
            old = [message["sha256"] for message in earlier["messages"]]
            new = [message["sha256"] for message in later["messages"]]
            if new[: len(old)] != old or later["tools_sha256"] != earlier["tools_sha256"]:
                shared = next((k for k, (a, b) in enumerate(zip(old, new)) if a != b), min(len(old), len(new)))
                breaks.append({"request": index, "shared_messages": shared, "of": len(old),
                               "tools_changed": later["tools_sha256"] != earlier["tools_sha256"]})
            earlier = later
            count += 1
        tasks[path.parts[-4]] = {"requests": count, "breaks": breaks}
    across = []
    for k in range(1, 9):
        heads = {(request["tools_sha256"], tuple(message["sha256"] for message in request["messages"][:k]))
                 for request in first_requests if len(request["messages"]) >= k}
        chars = sorted(sum(message["chars"] for message in request["messages"][:k]) for request in first_requests)
        roles = sorted({request["messages"][k - 1]["role"] for request in first_requests if len(request["messages"]) >= k})
        across.append({"leading_messages": k, "distinct": len(heads), "tasks": len(first_requests),
                       "median_chars": chars[len(chars) // 2] if chars else 0, "roles": roles})
    return {"tasks": tasks,
            "transitions": sum(max(task["requests"] - 1, 0) for task in tasks.values()),
            "breaks": sum(len(task["breaks"]) for task in tasks.values()),
            "distinct_tools": len({request["tools_sha256"] for request in first_requests}),
            "distinct_all_tools": len(all_tools), "same_tools": same,
            "ordered_pairs": ordered_pairs, "same_ordered_tools": same_ordered,
            "distinct_ordered_tools": len(ordered_tools),
            "across_tasks": across}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("folder", type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--provider", action="store_true", help="Report actual provider cache counters for one round")
    mode.add_argument("--timing", action="store_true", help="Align final requests with dispatch and client events")
    parser.add_argument("--json", type=Path)
    args = parser.parse_args()
    run = dispatch_report if args.timing else provider_usage if args.provider else report
    result = run(args.folder)
    if args.json:
        args.json.write_text(json.dumps(result, indent=1, ensure_ascii=False), encoding="utf-8")
    if args.provider or args.timing:
        print(json.dumps(result))
        return
    print(f"tasks {len(result['tasks'])}, request transitions {result['transitions']}, prefix breaks {result['breaks']}, "
          f"distinct initial tool definitions {result['distinct_tools']}")
    print(f"same tools {result['same_tools']}/{result['transitions']}, "
          f"same including field order {result['same_ordered_tools']}/{result['ordered_pairs']} measured pairs")
    for row in result["across_tasks"]:
        print(f"first {row['leading_messages']} message(s): {row['distinct']} distinct over {row['tasks']} tasks, "
              f"median {row['median_chars']} chars, roles {row['roles']}")


if __name__ == "__main__":
    main()

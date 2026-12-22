"""Rescore recorded QR55 panel rounds on the certified tasks, offline, from their frozen grader-v2 records.

Usage: python rescore.py <verdicts json> <output json> <round directory> [<round directory> ...]
A task graded more than once in one round directory is reported and left out rather than chosen.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path


def grades(root: Path) -> tuple[dict[str, bool], list[str]]:
    seen: dict[str, list[bool]] = {}
    for path in sorted(root.rglob("grades-v2.json")):
        for row in json.loads(path.read_text(encoding="utf-8")).get("tasks", []):
            if row.get("source") == "qrdata" and isinstance(row.get("correct"), bool):
                task = ".".join(row["task"].split(".")[:2])
                seen.setdefault(task, []).append(row["correct"])
    duplicated = sorted(task for task, values in seen.items() if len(values) > 1)
    return {task: values[0] for task, values in seen.items() if len(values) == 1}, duplicated


def main() -> None:
    verdicts = json.loads(Path(sys.argv[1]).read_text())
    certified = sorted(task for task, row in verdicts.items() if row["certified"])
    rounds = {}
    for name in sys.argv[3:]:
        root = Path(name)
        graded, duplicated = grades(root)
        on_certified = [task for task in certified if task in graded]
        rounds[root.name] = {
            "graded": len(graded), "correct_all": sum(graded.values()),
            "graded_certified": len(on_certified), "correct_certified": sum(graded[t] for t in on_certified),
            "complete_on_certified": len(on_certified) == len(certified), "duplicated": duplicated,
            "wrong_certified": sorted(t for t in on_certified if not graded[t])}
    Path(sys.argv[2]).write_text(json.dumps({"certified": certified, "rounds": rounds}, indent=1) + "\n")
    print(f"{'round':48} all        certified")
    for name, row in rounds.items():
        print(f"{name:48} {row['correct_all']:>2}/{row['graded']:<2}      {row['correct_certified']:>2}/{row['graded_certified']:<2}"
              f"{'' if row['complete_on_certified'] else '  (incomplete)'}{'  dup ' + str(len(row['duplicated'])) if row['duplicated'] else ''}")


if __name__ == "__main__":
    main()

"""Apply CRITERIA.md mechanically to the R and Python recomputations. Usage:
    python judge.py <QRData.json> <python results json> <R results json> <output json> <output markdown>

Every reading a script computes counts as a standard reading; keys in DIAGNOSTIC are supporting numbers only.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "scripts" / "agent_eval"))
from retest_panels import QR55  # noqa: E402

DIAGNOSTIC = {"raw", "new_raw", "regression", "iv", "rows_dropped"}


def grader_accepts(reference: str, value, question_type: str) -> bool:
    """QRData's own rule (benchmark/eval.py): ±3% for numbers, prefix match for choices."""
    if question_type == "numerical":
        gold = float(reference[:-1]) / 100 if reference.endswith("%") else float(reference)
        text = str(value)
        pred = float(text[:-1]) / 100 if text.endswith("%") else float(text)
        low, high = sorted((gold * 0.97, gold * 1.03))
        return low < pred < high
    return str(value).lower()[:len(reference)] == reference.lower()


def same(left, right) -> bool:
    try:
        return float(str(left).rstrip("%")) == float(str(right).rstrip("%")) and str(left).endswith("%") == str(right).endswith("%")
    except ValueError:
        return str(left) == str(right)


def verdict(task: str, item: dict, python: dict, r: dict) -> dict:
    reference, question_type = item["answer"], item["meta_data"]["question_type"]
    if "malformed" in python or "malformed" in r:
        return {"certified": False, "failed": "1 determinate", "why": python.get("malformed") or r.get("malformed"),
                "readings": {}}
    readings = {}
    for language, values in (("python", python), ("r", r)):
        for key, value in values.items():
            if key not in DIAGNOSTIC:
                readings.setdefault(key, {})[language] = value
    disagreements = [k for k, v in readings.items() if len(v) == 2 and not same(v["python"], v["r"])]
    accepted = {k: all(grader_accepts(reference, x, question_type) for x in v.values()) for k, v in readings.items()}
    causal = all(k.removesuffix("_path") in {"direct_lingam", "pcalg_gauss", "pcalg_g2", "bnlearn_pc_stable"}
                 for k in readings)
    if causal:
        methods = {f"{k}:{lang}": v for k, by in readings.items() for lang, v in by.items()}
        if len(methods) < 2:
            return {"certified": False, "failed": "3 supported by the data", "why": "fewer than two methods ran",
                    "readings": readings}
        if all(accepted.values()):
            return {"certified": True, "failed": None, "why": "every method selects the reference option under both readings",
                    "readings": readings}
        selected = ", ".join(f"{k}={v}" for k, v in methods.items())
        if all(ok for k, ok in accepted.items() if not k.endswith("_path")):
            return {"certified": False, "failed": "1 determinate",
                    "why": "every method selects the reference as a direct edge, not as a directed path: " + selected,
                    "readings": readings}
        return {"certified": False, "failed": "3 supported by the data", "why": "methods select " + selected,
                "readings": readings}
    paired = [k for k, v in readings.items() if len(v) == 2]
    if len(paired) != len(readings):
        return {"certified": False, "failed": "2 reproduced twice", "why": "a reading ran in one language only",
                "readings": readings}
    if disagreements:
        return {"certified": False, "failed": "2 reproduced twice",
                "why": "R and Python disagree on " + ", ".join(disagreements), "readings": readings}
    if all(accepted.values()):
        return {"certified": True, "failed": None, "why": "every reading reproduces the reference in R and Python",
                "readings": readings}
    if not any(accepted.values()):
        return {"certified": False, "failed": "2 reproduced twice", "why": "no reading reproduces the reference",
                "readings": readings}
    rejected = [k for k, ok in accepted.items() if not ok]
    return {"certified": False, "failed": "1 determinate",
            "why": "readings disagree with the reference: " + ", ".join(rejected), "readings": readings}


def main() -> None:
    items = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    python = json.loads(Path(sys.argv[2]).read_text())
    r = json.loads(Path(sys.argv[3]).read_text())["results"]
    rows = {}
    for task in QR55:
        item = items[int(task.split(".")[1])]
        rows[task] = {"reference": item["answer"], "type": item["meta_data"]["question_type"],
                      **verdict(task, item, python.get(task, {}), r.get(task, {}))}
    Path(sys.argv[4]).write_text(json.dumps(rows, indent=1, sort_keys=True, default=str) + "\n")
    certified = [t for t, row in rows.items() if row["certified"]]
    lines = [f"# QR55 certification: {len(certified)} of {len(rows)} tasks certified", "",
             "| Task | Type | Reference | Verdict | Failed criterion | Why | Readings (python / R) |",
             "|---|---|---|---|---|---|---|"]
    for task, row in rows.items():
        shown = "; ".join(f"{k}: {v.get('python', '-')} / {v.get('r', '-')}" for k, v in row["readings"].items())
        lines.append(f"| {task} | {row['type'][:3]} | {row['reference']} | {'certified' if row['certified'] else 'removed'} "
                     f"| {row['failed'] or ''} | {row['why']} | {shown} |")
    Path(sys.argv[5]).write_text("\n".join(lines) + "\n")
    print(len(certified), "certified:", " ".join(certified))


if __name__ == "__main__":
    main()

"""Print a read-only five-Ask pairing plan. No provider, credential or launcher dependencies."""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
from pathlib import Path
import re
import subprocess

ROOT = Path(__file__).resolve().parents[1]
BASELINE = "de0dfba3bf3b3c4f92ffa75a43444e5decc4da98"
DEV = "m5-dev-nvidia-de0dfba3-five-20261120/nvidia/tasks"
MANIFEST = "docs/superpowers/evaluations/2026-11-20-v1.9.2-a0-replay.json"
MANIFEST_SHA = "2939dc4b7b76dcdb44e23e9c3d4cfad8b3739544c31f951d4b2bdfe3518c638a"
META_SHA = "cc766cf100479fd4f053a0e270db14f197d90809cf5b66b2c6a7db63b0b2d7c7"
DENY = {"deny": [{"class": "external"}, {"class": "high"}]}
CAP = 32
RULES = tuple(f"scripts/agent_eval/{name}.py" for name in
              ("tasks", "dgps", "heldout", "external", "judge", "runner")) + (
    "scripts/agent_eval_grade.py", "docs/superpowers/evaluations/2026-11-10-v1.9.1-m0.5-thresholds.md")


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def checked_json(raw, expected, label):
    if sha(raw) != expected:
        raise ValueError(f"{label} digest mismatch")
    return json.loads(raw)


def check_position(source, slot, pin):
    name = slot["name"]
    if name != f"{slot['task_id']}.r{slot['repeat']}" or pin["id"] != name or pin["directory"] != f"{DEV}/{name}":
        raise ValueError("position identity mismatch")
    folder = source / pin["directory"]
    record = checked_json((folder / "record.json").read_bytes(), pin["record_sha256"], name)
    if (any(record[k] != slot[k] for k in ("name", "task_id", "repeat", "seed", "mode", "data_sha256", "prompt_sha256"))
            or (record["mode"], record["suite"], record["transport"]) != ("ask", "dev", "headless")
            or sha(record["prompt"].encode()) != slot["prompt_sha256"]):
        raise ValueError(f"{name} frozen task input mismatch")
    permissions = (folder / "project/workbench/agent-permissions.json").read_bytes()
    if json.loads(permissions) != DENY:
        raise ValueError(f"{name} permission mismatch")
    group = "ask-r3" if slot["task_id"] == "binary_logit.open" else "ask-r1"
    csv_path = Path("m5-v191-9301f4ef-dev") / group / "tasks" / name / "binary_logit.csv"
    with (source / csv_path).open("rb") as stream:
        csv_sha = hashlib.file_digest(stream, "sha256").hexdigest()
    if csv_sha != slot["data_sha256"]:
        raise ValueError(f"{name} registered CSV digest mismatch")
    tapes = [p for p in (folder / "provider_tape.jsonl", folder / "provider_tape.jsonl.gz") if p.is_file()]
    if len(tapes) != 1:
        raise ValueError(f"{name} requires exactly one tape")
    tape, = tapes
    digest = hashlib.sha256()
    requests = 0
    tape_bytes = 0
    with (gzip.open(tape, "rb") if tape.suffix == ".gz" else tape.open("rb")) as stream:
        for line in stream:
            digest.update(line)
            tape_bytes += len(line)
            requests += 1
    if digest.hexdigest() != pin["tape_sha256"] or requests != pin["requests"]:
        raise ValueError(f"{name} tape identity or count mismatch")
    # Budget raw writes even when the archived source tape is compressed.
    logical_bytes = tape_bytes + sum(p.stat().st_size for p in folder.rglob("*")
                                    if p != tape and p.is_file() and not p.is_symlink())
    return {**slot, "csv": csv_path.as_posix(), "csv_sha256": csv_sha,
            "record_directory": pin["directory"], "record_sha256": pin["record_sha256"],
            "tape_sha256": pin["tape_sha256"], "permissions_sha256": sha(permissions),
            "historical_logical_bytes": logical_bytes, "historical_requests": requests, "proposed_request_cap": CAP}


def build_plan(candidate, source):
    if not re.fullmatch(r"[0-9a-f]{7,40}", candidate):
        raise ValueError("supply a candidate commit SHA")
    candidate = git("rev-parse", "--verify", f"{candidate}^{{commit}}").decode().strip()
    driver = git("rev-parse", "HEAD").decode().strip()
    path = Path(__file__).resolve()
    driver_sha = sha(path.read_bytes())
    if sha(git("show", f"{driver}:{path.relative_to(ROOT)}")) != driver_sha:
        raise ValueError("planner must match its committed driver identity")
    manifest = checked_json(git("show", f"{candidate}:{MANIFEST}"), MANIFEST_SHA, "A01 manifest")
    pins = {p["id"]: p for p in manifest["positions"]}
    meta = checked_json((source / Path(DEV).parent / "meta.json").read_bytes(), META_SHA, "five-Ask metadata")
    rules = {}
    for rule in RULES:
        rules[rule] = sha(git("show", f"{BASELINE}:{rule}"))
        if sha(git("show", f"{candidate}:{rule}")) != rules[rule]:
            raise ValueError(f"candidate changed frozen rule {rule}")
    rows = [check_position(source, slot, pins[slot["name"]]) for slot in meta["slots"]]
    # As in A02 preflight: 2x the historical per-request footprint at cap,
    # then 3x for seeds, recovery and offline failure replay. Recheck before dispatch.
    estimated_bytes = sum(6 * (r["historical_logical_bytes"] * CAP // r["historical_requests"] + 1) for r in rows)
    return {"schema": "five-ask-offline-pair-plan/v1", "status": "proposed_only",
            "authorized_new_requests": 0, "provider_requests_made": 0,
            "baseline_product_commit": BASELINE, "proposed_product_commit": candidate,
            "offline_planner_commit": driver, "offline_planner_sha256": driver_sha,
            "live_driver_commit": None, "source_root": str(source.resolve()),
            "metadata_sha256": META_SHA, "manifest_sha256": MANIFEST_SHA, "frozen_rules_sha256": rules,
            "provider_route": meta["route"], "model": meta["model"], "reasoning_effort": meta["reasoning_effort"],
            "permissions": DENY, "positions": rows,
            "provisional_disk_estimate_bytes": estimated_bytes, "minimum_free_bytes_after_estimate": 5_000_000_000, "proposed_total_request_cap": CAP * len(rows),
            "historical_min_start_interval_s": meta["min_start_interval_s"],
            "historical_wall_excludes_pacing": meta["max_wall_excludes_pacing"],
            "metrics": ["requests per task", "requests before first plan (median <= 2)",
                        "wall time with comparable pacing", "frozen score", "premature completion", "approval errors"],
            "remaining_gates": ["approve candidate product and five-position scope",
                                "implement and verify candidate runtime, repeat identity and frozen scorer offline",
                                "bind exact live driver, concurrency, pace, disk estimate and free account",
                                "obtain separate live authorization for caps and scope; stop on unknown usage"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate", required=True)
    parser.add_argument("--source", type=Path, default=ROOT.parent / "workbench-v1.9.1/local/agent-eval")
    args = parser.parse_args()
    print(json.dumps(build_plan(args.candidate, args.source), indent=2, ensure_ascii=False))


if __name__ == "__main__":
    main()

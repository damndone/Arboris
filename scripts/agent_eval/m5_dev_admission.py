"""Describe the formal development cohort and check its exact launch receipt."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import shlex

PLAN_SHA256 = "27110238a5ef0c02bcbf15ac9f020304e259489584ce405dc7b40e4ce7bd5222"
MAX_REQUESTS = 11_880
START_FREE_BYTES = 25 * 1024**3
MODES = ("ask", "auto")
ROOT = Path(__file__).resolve().parents[2]
V192_ROUND = Path("local/agent-eval/v192-d03-m5-dev-01")
V192_HANDOFF = "docs/superpowers/handoffs/2026-11-20-v1.9.2-codex-tasks.json"


def plan_sha256(slots):
    return hashlib.sha256((json.dumps(slots, separators=(",", ":")) + "\n").encode()).hexdigest()


def frozen_slots(tasks):
    cases = set(Path(__file__).with_name("pass3-cases.txt").read_text(encoding="utf-8").splitlines())
    ids = sorted(task.id for task in tasks)
    slots = [dict(suite="dev", task_id=task_id, mode=mode, repeat=repeat)
             for mode in MODES for task_id in ids for repeat in range(1, 4 if task_id in cases else 2)]
    if plan_sha256(slots) != PLAN_SHA256:
        raise ValueError("M5 development inventory differs from the preregistered plan")
    return slots, cases


def scope(candidate, out, slots):
    from .budget import NVIDIA_BASE_URL, NVIDIA_MODEL, NVIDIA_PROVIDER_ID

    if not re.fullmatch(r"[a-f0-9]{40}", candidate):
        raise ValueError("M5 requires a full Git candidate SHA")
    return {"schema": "agent-m5-dev-approval/v1", "candidate_sha": candidate, "run_root": str(out),
            "plan_sha256": PLAN_SHA256, "slot_count": len(slots), "grader": "v2",
            "provider_id": NVIDIA_PROVIDER_ID, "base_url": NVIDIA_BASE_URL, "model": NVIDIA_MODEL,
            "reasoning_effort": "high", "max_output_tokens": 32768, "max_requests": MAX_REQUESTS,
            "min_start_interval_s": 2, "max_http_inflight": 1, "paid_budget": 0,
            "authorized_data": "development fixtures and their generated artifacts",
            "denied_operation_classes": ["external", "high"], "max_nudges": 8, "max_wall_s": 1800,
            "unknown_usage_policy": "stop", "recovery": "no additional harness retries"}


def _verify_d01_freeze(candidate):
    import handoff_check as checker

    if ROOT.name != "workbench-v1.9.2":
        raise ValueError("v1.9.2 D01 requires the frozen integration checkout")
    common = Path(checker.git("rev-parse", "--path-format=absolute", "--git-common-dir", root=ROOT).strip())
    integration = common.parent / ".worktrees/workbench-v1.9.2"
    if ROOT != integration or checker.git("rev-parse", "HEAD", root=ROOT).strip() != candidate:
        raise ValueError("v1.9.2 D01 requires the exact frozen integration checkout")
    ledger = json.loads((ROOT / V192_HANDOFF).read_text())
    task = next(item for item in ledger["tasks"] if item["id"] == "D01")
    for spec in task["done_when"]:
        if spec["kind"] != "log":
            continue
        path = checker._log_path(ledger, "D01", spec["name"], ROOT)
        if not path.is_file():
            raise ValueError(f"D01 freeze evidence missing: {spec['name']}")
        with path.open(encoding="utf-8", errors="replace") as stream:
            if stream.readline().strip() != f"commit={candidate}":
                raise ValueError(f"D01 freeze SHA mismatch: {spec['name']}")
            if spec["name"] == "host-gate":
                stream.readline()
                header = stream.readline().strip()
                if not header.startswith("cmd="):
                    raise ValueError("missing D01 host-gate command")
                cmd = json.loads(header[4:])
                if isinstance(cmd, list) and len(cmd) == 3 and cmd[:2] in (["sh", "-c"], ["bash", "-c"]):
                    cmd = shlex.split(cmd[2], comments=True)
                if isinstance(cmd, list) and cmd[:1] in (["bash"], ["/bin/bash"]):
                    cmd = cmd[1:]
                if cmd not in (["scripts/gate.sh", "--full"], ["./scripts/gate.sh", "--full"]):
                    raise ValueError("D01 host-gate log must record scripts/gate.sh --full")
        problems = checker._check_log(ledger, "D01", spec, ROOT, V192_HANDOFF)
        if problems:
            raise ValueError("; ".join(problems))


def _verify_v192_storage(policy, expected, out, free_bytes):
    from perf_evidence import MIN_FREE_BYTES

    if (out != ROOT / V192_ROUND or out.resolve() != out
            or not isinstance(policy, dict)
            or set(policy) != {"policy", "freeze_sha", "projected_growth_bytes", "staging_bytes", "estimate_basis"}
            or policy["policy"] != "v1.9.2-d03-single-round" or policy["freeze_sha"] != expected["candidate_sha"]
            or not isinstance(policy["estimate_basis"], str) or not policy["estimate_basis"].strip()):
        raise ValueError("invalid v1.9.2 D03 single-round storage exception")
    growth, staging = policy["projected_growth_bytes"], policy["staging_bytes"]
    if any(type(value) is not int or value <= 0 for value in (growth, staging)):
        raise ValueError("projected growth and staging must be positive byte counts")
    required = MIN_FREE_BYTES + growth + staging
    if free_bytes < required:
        raise ValueError(f"projected growth and staging need {required} available bytes with the 5 GB floor")
    _verify_d01_freeze(policy["freeze_sha"])
    return {"policy": policy, "observed_free_bytes": free_bytes, "required_free_bytes": required,
            "minimum_free_bytes_after_estimate": MIN_FREE_BYTES}


def verify_receipt(path, expected, *, clean, out, free_bytes):
    """After successful exception admission, retain the measured disk budget in the run schedule."""
    try:
        with path.open("rb") as stream:
            receipt = json.loads(stream.read(8193))
        if not isinstance(receipt, dict):
            raise ValueError
        approval = receipt.pop("approval_ref", None)
        exception_requested = "storage_exception" in receipt
        policy = receipt.pop("storage_exception", None)
        approved = {**expected, "launch": True}
        if (not isinstance(approval, str) or not approval.strip()
                or json.dumps(receipt, sort_keys=True) != json.dumps(approved, sort_keys=True)):
            raise ValueError
    except (OSError, ValueError) as exc:
        raise ValueError("M5 development approval receipt must match the exact frozen scope and authorize launch") from exc
    if not clean or os.path.lexists(out) or not out.parent.is_dir():
        raise ValueError("M5 development requires a clean candidate and a fresh output root with an existing parent")
    if exception_requested:
        expected["storage_admission"] = _verify_v192_storage(policy, expected, out, free_bytes)
    elif free_bytes < START_FREE_BYTES:
        raise ValueError("M5 development needs at least 25 GiB available at launch")
    return approval

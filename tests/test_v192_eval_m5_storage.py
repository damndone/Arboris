import json

import pytest

from agent_eval import m5_dev_admission as admission


def test_explicit_storage_exception_is_bound_to_one_freeze_and_root(tmp_path, monkeypatch):
    monkeypatch.setattr(admission, "ROOT", tmp_path)
    out = tmp_path / "local/agent-eval/v192-d03-m5-dev-01"
    out.parent.mkdir(parents=True)
    candidate = "1" * 40
    receipt = tmp_path / "approval.json"
    disk = {"policy": "v1.9.2-d03-single-round", "freeze_sha": candidate,
            "projected_growth_bytes": 123456789, "staging_bytes": 23456789,
            "estimate_basis": "observed historical task output plus compaction scratch"}

    def verify(fields, *, path=out, free=10_000_000_000, clean=True):
        expected = admission.scope(candidate, path, [None] * 198)
        receipt.write_text(json.dumps({**expected, "approval_ref": "test", "launch": True, **fields}))
        approval = admission.verify_receipt(receipt, expected, clean=clean, out=path, free_bytes=free)
        if "storage_exception" in fields:
            assert expected["storage_admission"]["observed_free_bytes"] == free
        return approval

    with pytest.raises(ValueError, match="25 GiB"):
        verify({})
    assert verify({}, free=25 * 1024**3) == "test"
    with pytest.raises(ValueError, match="freeze|D01"):
        verify({"storage_exception": disk})
    monkeypatch.setattr(admission, "_verify_d01_freeze", lambda candidate: None)
    required = 5_000_000_000 + disk["projected_growth_bytes"] + disk["staging_bytes"]
    with pytest.raises(ValueError, match="projected"):
        verify({"storage_exception": disk}, free=required - 1)
    assert verify({"storage_exception": disk}, free=required) == "test"
    assert not out.exists()

    for changes in ({"freeze_sha": "2" * 40}, {"policy": "v1.9.3"}, {"projected_growth_bytes": True},
                    {"staging_bytes": 0}, {"estimate_basis": " "}, {"minimum_free_bytes": 1}):
        with pytest.raises(ValueError):
            verify({"storage_exception": {**disk, **changes}})
    for extra in ({"max_requests": 1}, {"grader": "other"}, {"launch": False}, {"storage_exception": None}):
        with pytest.raises(ValueError):
            verify({"storage_exception": disk, **extra})
    with pytest.raises(ValueError):
        verify({"storage_exception": disk}, path=out.with_name("second-round"))
    with pytest.raises(ValueError):
        verify({"storage_exception": disk}, clean=False)
    out.mkdir()
    with pytest.raises(ValueError):
        verify({"storage_exception": disk})


def test_exception_on_formal_entry_keeps_per_task_floor(tmp_path, monkeypatch):
    from pathlib import Path
    import sys
    from types import SimpleNamespace

    import agent_eval_run as runner
    from agent_eval import budget

    candidate = "a" * 40
    out = tmp_path / admission.V192_ROUND
    out.parent.mkdir(parents=True)
    monkeypatch.setattr(admission, "ROOT", tmp_path)
    monkeypatch.setattr(admission, "_verify_d01_freeze", lambda sha: None)
    monkeypatch.setattr(runner, "_git", lambda *args: candidate if args[:2] == ("rev-parse", "HEAD") else "")
    monkeypatch.setattr(runner, "_hold_machine_awake", lambda: None)
    monkeypatch.setattr(runner, "load_llm_config", lambda: SimpleNamespace(
        provider_id=budget.NVIDIA_PROVIDER_ID, base_url=budget.NVIDIA_BASE_URL, model=budget.NVIDIA_MODEL,
        api_key="offline", data_location="remote", reasoning_effort="high", reasoning_efforts=("none", "high"),
        is_configured=lambda: True))
    monkeypatch.setenv("WORKBENCH_REASONING_EFFORT", "high")
    monkeypatch.setattr(runner, "create_project", lambda *args: pytest.fail("low disk started a task"))
    slots, _ = admission.frozen_slots(runner.dev_tasks())
    receipt = tmp_path / "receipt.json"
    policy = {"policy": "v1.9.2-d03-single-round", "freeze_sha": candidate, "projected_growth_bytes": 10**9,
              "staging_bytes": 10**8, "estimate_basis": "mocked measured development-round growth and staging"}
    receipt.write_text(json.dumps({**admission.scope(candidate, out, slots), "approval_ref": "offline",
                                   "launch": True, "storage_exception": policy}))
    monkeypatch.setattr(sys, "argv", ["agent_eval_run.py", "--out", str(out), "--m5-dev-approval-receipt", str(receipt)])
    exceeded = 5_000_000_000 + policy["projected_growth_bytes"] + policy["staging_bytes"] - 1
    monkeypatch.setattr(runner.shutil, "disk_usage", lambda p: SimpleNamespace(
        free=exceeded if Path(p) == out.parent else 10_000_000_000))
    with pytest.raises(SystemExit, match="2"):
        runner.main()
    assert not out.exists()
    monkeypatch.setattr(runner.shutil, "disk_usage", lambda p: SimpleNamespace(
        free=4_999_999_999 if Path(p) == out else 10_000_000_000))
    assert runner.main() == 86
    schedule = json.loads((out / "schedule.json").read_bytes())
    assert schedule["storage_admission"]["observed_free_bytes"] == 10_000_000_000
    assert schedule["storage_admission"]["policy"] == policy
    assert len(schedule["slots"]) == 198 and schedule["max_requests"] == admission.MAX_REQUESTS
    ledger = json.loads((out / "budget.json").read_bytes())
    assert ledger["requests"] == 0 and "storage" in ledger["reason"]


def test_exception_requires_each_d01_log_on_the_exact_freeze(tmp_path, monkeypatch):
    from pathlib import Path

    import handoff_check as checker

    candidate = "a" * 40
    ledger = json.loads((admission.ROOT / admission.V192_HANDOFF).read_bytes())
    root = tmp_path / ".worktrees/workbench-v1.9.2"
    manifest = root / admission.V192_HANDOFF
    manifest.parent.mkdir(parents=True)
    manifest.write_text(json.dumps(ledger))
    monkeypatch.setattr(admission, "ROOT", root)

    def git(*args, root):
        if "--git-common-dir" in args:
            return str(tmp_path / ".git")
        if args == ("rev-parse", "HEAD"):
            return candidate
        if args[:2] == ("merge-base", "--is-ancestor") or args[:2] == ("diff", "--name-only"):
            return ""
        pytest.fail(f"unexpected Git command {args}")

    monkeypatch.setattr(checker, "git", git)
    for spec in next(task for task in ledger["tasks"] if task["id"] == "D01")["done_when"]:
        if spec["kind"] == "log":
            log = checker._log_path(ledger, "D01", spec["name"], root)
            log.parent.mkdir(parents=True, exist_ok=True)
            command = json.dumps(["sh", "-c", spec["suggested_command"]])
            log.write_text(f'commit={candidate}\ntree_clean=true\ncmd={command}\n9 passed\nTests 9 passed\n'
                           '0 violations\nmanifest_sha256\nexit=0\n')
    host = checker._log_path(ledger, "D01", "host-gate", root)
    valid = host.read_text()
    admission._verify_d01_freeze(candidate)
    for bad in (valid.replace(candidate, "b"*40), valid.replace("exit=0", "exit=1"),
                valid.replace("tree_clean=true", "tree_clean=false"), valid.replace("scripts/gate.sh --full", "true")):
        host.write_text(bad)
        with pytest.raises(ValueError):
            admission._verify_d01_freeze(candidate)
    host.rename(Path(str(host) + ".retained"))
    with pytest.raises(ValueError, match="host-gate"):
        admission._verify_d01_freeze(candidate)

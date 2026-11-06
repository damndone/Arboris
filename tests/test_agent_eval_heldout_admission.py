"""Exercise held-out admission with synthetic bytes and no provider or case imports."""
from concurrent.futures import ThreadPoolExecutor
import builtins
import hashlib
import importlib.util
import json
from pathlib import Path
import stat
import sys
from types import ModuleType

import pytest


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
CANDIDATE = "a" * 40


@pytest.fixture
def runner(monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    sealed_cases = ModuleType("agent_eval.heldout")
    sealed_cases.heldout_tasks = lambda: pytest.fail("held-out task construction was reached")
    monkeypatch.setitem(sys.modules, "agent_eval.heldout", sealed_cases)
    spec = importlib.util.spec_from_file_location("offline_heldout_runner_test", SCRIPTS / "agent_eval_run.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert "heldout_tasks" not in vars(module), "the evaluation runner still imports held-out cases"
    original_import = builtins.__import__

    def protected_import(name, *args, **kwargs):
        if name == "agent_eval.heldout":
            pytest.fail("the held-out task module was imported")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", protected_import)
    monkeypatch.setattr(module, "_hold_machine_awake", lambda: None)
    monkeypatch.setattr(module, "load_llm_config", lambda: pytest.fail("provider configuration was reached"))
    return module


@pytest.fixture
def sealed_source(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    assert importlib.util.find_spec("agent_eval.heldout_admission") is not None, "missing held-out seal helper"
    from agent_eval import heldout_admission as admission

    canonical = tmp_path / "canonical"
    common_dir = canonical / ".git"
    common_dir.mkdir(parents=True)
    (canonical / ".worktrees/workbench-v1.9.1").mkdir(parents=True)
    source = b"synthetic held-out manifest placeholder, not a case\n"
    source_sha = hashlib.sha256(source).hexdigest()
    monkeypatch.setattr(admission, "SOURCE_SHA256", source_sha)
    roots = [tmp_path / "candidate-a", tmp_path / "candidate-b"]
    for root in roots:
        path = root / "scripts/agent_eval/heldout.py"
        path.parent.mkdir(parents=True)
        path.write_bytes(source)

    def git(root, *args):
        return {
            ("rev-parse", "--show-toplevel"): str(root),
            ("rev-parse", "HEAD"): CANDIDATE,
            ("rev-parse", "--path-format=absolute", "--git-common-dir"): str(common_dir),
            ("status", "--porcelain", "--untracked-files=all"): "",
        }[args]

    monkeypatch.setattr(admission, "_git", git)
    return admission, roots


def _invoke(monkeypatch, runner, out, *options):
    monkeypatch.setattr(sys, "argv", ["agent_eval_run.py", "--suite", "heldout", "--out", str(out), *options])
    return runner.main()


def _approval(admission, root, out, path, **changes):
    proposed = admission.describe(root, out)
    receipt = {
        "schema": "agent-heldout-approval/v1",
        "release": proposed["release"],
        "candidate_sha": proposed["candidate_sha"],
        "run_root": proposed["run_root"],
        "heldout_source_sha256": proposed["heldout_source_sha256"],
        "allocation_sha256": proposed["allocation_sha256"],
        "task_count": proposed["task_count"],
        "historical_exposure_review": "verified_unexposed",
        "approval_ref": "synthetic test receipt only",
        **changes,
    }
    path.write_text(json.dumps(receipt), encoding="utf-8")
    return path


def test_ordinary_heldout_invocation_stops_before_config_or_output(runner, tmp_path, monkeypatch, capsys):
    out = tmp_path / "unused"
    with pytest.raises(SystemExit) as refused:
        _invoke(monkeypatch, runner, out)
    assert refused.value.code == 2 and "--heldout-approval-receipt" in capsys.readouterr().err
    assert not out.exists()


def test_dry_check_reports_fixed_ordinal_allocation_without_consuming(runner, sealed_source, tmp_path, monkeypatch, capsys):
    admission, (root, _) = sealed_source
    out = tmp_path / "unused"
    monkeypatch.setattr(runner, "ROOT", root)
    assert _invoke(monkeypatch, runner, out, "--check-heldout-admission") == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan["status"] == "approval_required"
    assert plan["task_count"] == 21 and plan["mode_counts"] == {"ask": 10, "auto": 11}
    assert [(slot["ordinal"], slot["mode"]) for slot in plan["allocation"]] == [
        (ordinal, "auto" if ordinal % 2 else "ask") for ordinal in range(1, 22)
    ]
    assert not out.exists() and not Path(plan["consumption_marker"]).exists()


def test_verified_receipt_is_read_only_and_cannot_bypass_live_cost_gate(runner, sealed_source, tmp_path, monkeypatch, capsys):
    admission, (root, _) = sealed_source
    out = tmp_path / "unused"
    receipt = _approval(admission, root, out, tmp_path / "synthetic-approval.json")
    monkeypatch.setattr(runner, "ROOT", root)
    options = ("--heldout-approval-receipt", str(receipt))
    assert _invoke(monkeypatch, runner, out, *options, "--check-heldout-admission") == 0
    assert json.loads(capsys.readouterr().out)["status"] == "seal_verified"
    with pytest.raises(SystemExit) as refused:
        _invoke(monkeypatch, runner, out, *options, "--free-route-ledger", str(tmp_path / "unguarded.json"))
    assert refused.value.code == 2 and "separate M5 live provider and cost authorization" in capsys.readouterr().err
    plan = admission.describe(root, out)
    assert not out.exists() and not Path(plan["consumption_marker"]).exists()
    assert not (tmp_path / "unguarded.json").exists()


@pytest.mark.parametrize("changes", [
    {"candidate_sha": "b" * 40}, {"run_root": "/elsewhere"}, {"heldout_source_sha256": "b" * 64},
    {"allocation_sha256": "b" * 64}, {"task_count": 42}, {"approval_ref": ""},
    {"historical_exposure_review": "unknown"}, {"extra": True},
])
def test_receipt_must_match_exact_frozen_scope(sealed_source, tmp_path, changes):
    admission, (root, _) = sealed_source
    out = tmp_path / "unused"
    receipt = _approval(admission, root, out, tmp_path / "synthetic-approval.json", **changes)
    with pytest.raises(admission.HeldoutAdmissionError):
        admission.verify(receipt, repository_root=root, run_root=out)
    assert not out.exists()


def test_source_drift_refuses_even_if_receipt_exists(sealed_source, tmp_path):
    admission, (root, _) = sealed_source
    out = tmp_path / "unused"
    receipt = _approval(admission, root, out, tmp_path / "synthetic-approval.json")
    (root / "scripts/agent_eval/heldout.py").write_bytes(b"changed synthetic source")
    with pytest.raises(admission.HeldoutAdmissionError, match="source SHA-256"):
        admission.verify(receipt, repository_root=root, run_root=out)


@pytest.mark.parametrize("options", [("--repeat", "2"), ("--tasks", "only-one"), ("--mode", "ask"),
    ("--transport", "http"), ("--replay-round", "/tmp/prior"), ("--allow-low-space-this-round",)])
def test_partial_repeat_replay_or_mode_override_is_rejected(runner, tmp_path, monkeypatch, capsys, options):
    with pytest.raises(SystemExit) as refused:
        _invoke(monkeypatch, runner, tmp_path / "unused", "--check-heldout-admission", *options)
    assert refused.value.code == 2 and "fixed 21-task allocation" in capsys.readouterr().err


def test_one_atomic_marker_covers_two_linked_checkout_and_output_roots(sealed_source, tmp_path):
    admission, roots = sealed_source
    outs = [tmp_path / "run-a", tmp_path / "run-b"]
    receipts = [_approval(admission, root, out, tmp_path / f"synthetic-{index}.json")
                for index, (root, out) in enumerate(zip(roots, outs, strict=True))]

    def claim(index):
        try:
            return admission.consume(receipts[index], repository_root=roots[index], run_root=outs[index])
        except admission.HeldoutAdmissionError as exc:
            return str(exc)

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(claim, range(2)))
    [marker] = [value for value in results if isinstance(value, Path)]
    [failure] = [value for value in results if isinstance(value, str)]
    assert "already consumed" in failure
    assert marker == (tmp_path / "canonical/.worktrees/workbench-v1.9.1/local/agent-eval/heldout-v1.9.1-consumed.json")
    assert not (tmp_path / "canonical/local").exists()
    assert json.loads(marker.read_text(encoding="utf-8"))["candidate_sha"] == CANDIDATE
    assert all(not out.exists() for out in outs)
    assert "already consumed" in claim(0)  # no automatic resume, even in the winning output root


def test_admission_requires_existing_release_worktree(sealed_source, tmp_path):
    admission, (root, _) = sealed_source
    authoritative = tmp_path / "canonical/.worktrees/workbench-v1.9.1"
    authoritative.rmdir()
    with pytest.raises(admission.HeldoutAdmissionError, match="canonical v1.9.1 worktree is unavailable"):
        admission.describe(root, tmp_path / "unused")
    assert not authoritative.exists()


@pytest.mark.parametrize("foreign_checkout", [True, False])
def test_release_worktree_must_have_exact_top_level_and_shared_git_common_dir(sealed_source, tmp_path, monkeypatch, foreign_checkout):
    admission, (root, _) = sealed_source
    authoritative = tmp_path / "canonical/.worktrees/workbench-v1.9.1"
    foreign = tmp_path / "another-clone/.git"
    foreign.mkdir(parents=True)
    git = admission._git

    def redirect(checkout, *args):
        if checkout == authoritative:
            if foreign_checkout and args == ("rev-parse", "--path-format=absolute", "--git-common-dir"):
                return str(foreign)
            if not foreign_checkout and args == ("rev-parse", "--show-toplevel"):
                return str(tmp_path / "canonical")
        return git(checkout, *args)

    monkeypatch.setattr(admission, "_git", redirect)
    with pytest.raises(admission.HeldoutAdmissionError, match="canonical v1.9.1 worktree does not belong"):
        admission.describe(root, tmp_path / "unused")


def test_existing_empty_marker_blocks_activation_after_partial_failure(sealed_source, tmp_path):
    admission, (root, _) = sealed_source
    out = tmp_path / "unused"
    receipt = _approval(admission, root, out, tmp_path / "synthetic-approval.json")
    marker = Path(admission.describe(root, out)["consumption_marker"])
    marker.parent.mkdir(parents=True)
    marker.touch()
    with pytest.raises(admission.HeldoutAdmissionError, match="already consumed"):
        admission.consume(receipt, repository_root=root, run_root=out)
    assert marker.read_bytes() == b""


def test_failed_marker_flush_keeps_the_cohort_consumed(sealed_source, tmp_path, monkeypatch):
    admission, (root, _) = sealed_source
    out = tmp_path / "unused"
    receipt = _approval(admission, root, out, tmp_path / "synthetic-approval.json")
    sync = admission.os.fsync

    def fail_file_only(fd):
        if stat.S_ISREG(admission.os.fstat(fd).st_mode):
            raise OSError("synthetic marker flush failure")
        sync(fd)

    monkeypatch.setattr(admission.os, "fsync", fail_file_only)
    with pytest.raises(admission.HeldoutAdmissionError, match="Preserve any marker"):
        admission.consume(receipt, repository_root=root, run_root=out)
    with pytest.raises(admission.HeldoutAdmissionError, match="already consumed"):
        admission.consume(receipt, repository_root=root, run_root=out)
    assert not out.exists()


def test_receipt_cannot_consume_into_an_existing_run_root(sealed_source, tmp_path):
    admission, (root, _) = sealed_source
    out = tmp_path / "occupied"
    receipt = _approval(admission, root, out, tmp_path / "synthetic-approval.json")
    out.mkdir()
    with pytest.raises(admission.HeldoutAdmissionError, match="unused run root"):
        admission.consume(receipt, repository_root=root, run_root=out)
    plan = admission.describe(root, out)
    assert not Path(plan["consumption_marker"]).exists()

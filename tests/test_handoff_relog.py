"""Freeze evidence is pinned to a clean commit, resumable, and leaves host gates to the host."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
LEDGER = Path("docs/superpowers/handoffs/2026-11-20-v1.9.2-codex-tasks.json")


def git(root, *args):
    return subprocess.check_output(["git", *args], cwd=root, text=True).strip()


@pytest.fixture
def checkout(tmp_path):
    git(tmp_path, "init", "-q")
    git(tmp_path, "config", "user.name", "Test")
    git(tmp_path, "config", "user.email", "test@example.invalid")
    (tmp_path / ".gitignore").write_text("/local/\n__pycache__/\n")
    (tmp_path / "scripts").mkdir()
    shutil.copy(ROOT / "scripts/handoff_check.py", tmp_path / "scripts")
    shutil.copy(ROOT / "scripts/handoff_relog.py", tmp_path / "scripts")
    (tmp_path / LEDGER.parent).mkdir(parents=True)
    specs = [
        {"kind": "log", "name": "first", "suggested_command": "echo run >> local/calls; echo recorded",
         "must_match": "^recorded$"},
        {"kind": "log", "name": "second", "suggested_command": "test -f local/ready && echo complete",
         "must_match": "^complete$"},
        {"kind": "log", "name": "host-gate", "suggested_command": "touch local/host-was-run"},
        {"kind": "log", "name": "last", "suggested_command":
         "if test -f local/edit-during-run; then echo changed >> scripts/handoff_check.py; fi; echo last"},
    ]
    (tmp_path / LEDGER).write_text(json.dumps({"handoff_id": "fixture", "evidence_only_paths": ["docs/*"],
        "tasks": [{"id": "D01", "done_when": specs}], "progress": {}}))
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-qm", "original ledger")
    return tmp_path


def relog(root, sha):
    return subprocess.run([sys.executable, "scripts/handoff_relog.py", "--freeze-sha", sha],
                          cwd=root, text=True, capture_output=True)


def test_batch_keeps_failed_evidence_and_resumes_without_running_host_gate(checkout):
    sha = git(checkout, "rev-parse", "HEAD")
    first = relog(checkout, sha)
    local = checkout / "local"
    logs = local / "handoff/fixture/D01"
    assert first.returncode != 0 and (logs / "first.log").is_file(), first.stderr
    failed = (logs / "second.log").read_bytes()
    assert failed.rstrip().endswith(b"exit=1")
    (local / "ready").touch()

    retry = relog(checkout, sha)
    assert retry.returncode == 0, retry.stderr
    assert (local / "calls").read_text().splitlines() == ["run"]
    assert (logs / "second.log").read_text().rstrip().endswith("exit=0")
    assert any(path.read_bytes() == failed for path in local.rglob("*.log"))
    assert "host-gate" in retry.stdout and not (local / "host-was-run").exists()
    assert not (logs / "host-gate.log").exists()


def test_wrong_sha_dirty_checkout_and_modified_definitions_stop_before_any_command(checkout):
    sha = git(checkout, "rev-parse", "HEAD")
    assert "freeze" in relog(checkout, "0" * 40).stderr.lower()
    ledger = checkout / LEDGER
    contents = json.loads(ledger.read_text())
    contents["tasks"][0]["done_when"][0]["suggested_command"] = "touch local/edited"
    ledger.write_text(json.dumps(contents))
    assert "clean" in relog(checkout, sha).stderr.lower()
    git(checkout, "commit", "-qam", "modified definition")
    result = relog(checkout, git(checkout, "rev-parse", "HEAD"))
    assert result.returncode and "definition" in result.stderr.lower()
    assert not (checkout / "local/calls").exists()
    assert not (checkout / "local/edited").exists()


def test_command_that_changes_checkout_keeps_evidence_out_of_the_accepted_log_path(checkout):
    local = checkout / "local"
    local.mkdir()
    (local / "ready").touch()
    (local / "edit-during-run").touch()
    result = relog(checkout, git(checkout, "rev-parse", "HEAD"))
    assert result.returncode and "clean" in result.stderr.lower()
    logs = local / "handoff/fixture/D01"
    assert not (logs / "last.log").exists()
    assert any(path.read_text().rstrip().endswith("exit=0") for path in logs.glob("*/last.log"))

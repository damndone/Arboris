"""One verification per tree state: reused when it passed, refused when the tree moved during the run."""
from __future__ import annotations

from importlib import util
import json
from pathlib import Path
import subprocess

import pytest

spec = util.spec_from_file_location("verify_batch", Path(__file__).parents[1] / "scripts/verify_batch.py")
verify_batch = util.module_from_spec(spec)
spec.loader.exec_module(verify_batch)

FAKE = """#!/bin/sh
case "$1" in
  scripts/storage_guard.py) [ "$2" = "--estimate-gb" ] && exit "${GUARD_EXIT:-0}"; exit 0 ;;
  scripts/agent_eval/replay_check.py) echo "newly_refused: 0"; echo replay >> calls; exit "${REPLAY_EXIT:-0}" ;;
  scripts/test_shards.py) echo suite >> calls; [ -n "$EDIT" ] && echo edited >> tests/t.py; echo "6 shards"; exit "${SUITE_EXIT:-0}" ;;
esac
exit 9
"""


@pytest.fixture
def tree(tmp_path, monkeypatch):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/t.py").write_text("x = 1\n")
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    subprocess.run(["git", "-c", "user.email=a@b", "-c", "user.name=t", "commit", "-qm", "base"], cwd=tmp_path,
                   check=True)
    fake = tmp_path / "fakepy"
    fake.write_text(FAKE)
    fake.chmod(0o755)
    (tmp_path / ".git/info/exclude").write_text("fakepy\ncalls\nresults/\n")
    monkeypatch.chdir(tmp_path)
    return tmp_path, str(fake)


def _calls(root):
    return (root / "calls").read_text().split() if (root / "calls").exists() else []


def test_the_state_follows_every_uncommitted_byte(tree):
    root, _ = tree
    before = verify_batch.tree_state(root)
    (root / "tests/new.py").write_text("a")
    untracked = verify_batch.tree_state(root)
    (root / "tests/new.py").write_text("b")
    assert len({before, untracked, verify_batch.tree_state(root)}) == 3


def test_a_passing_state_is_verified_once(tree, capsys):
    root, fake = tree
    assert verify_batch.verify(fake, 6, root=root, results=root / "results") == 0
    assert _calls(root) == ["suite", "replay"]
    assert verify_batch.verify(fake, 6, root=root, results=root / "results") == 0
    assert _calls(root) == ["suite", "replay"] and "already verified" in capsys.readouterr().out


def test_a_tree_edited_during_the_run_is_refused_and_not_recorded(tree, monkeypatch, capsys):
    root, fake = tree
    monkeypatch.setenv("EDIT", "1")
    assert verify_batch.verify(fake, 6, root=root, results=root / "results") == 1
    assert "tree changed during the run" in capsys.readouterr().out
    assert not list((root / "results").glob("*.json"))


@pytest.mark.parametrize("variable", ["GUARD_EXIT", "REPLAY_EXIT"])
def test_a_failed_guard_runs_nothing_and_a_failed_check_is_not_recorded(tree, monkeypatch, variable):
    root, fake = tree
    monkeypatch.setenv(variable, "1")
    assert verify_batch.verify(fake, 6, root=root, results=root / "results") == 1
    assert _calls(root) == ([] if variable == "GUARD_EXIT" else ["suite", "replay"])
    assert not list((root / "results").glob("*.json"))
    if variable == "REPLAY_EXIT":
        [summary] = (root / "results").glob("*/summary.json")
        assert json.loads(summary.read_text())["checks"]["replay"]["exit"] == 1


def test_a_failed_suite_stops_before_the_replay(tree, monkeypatch):
    root, fake = tree
    monkeypatch.setenv("SUITE_EXIT", "1")
    assert verify_batch.verify(fake, 6, root=root, results=root / "results") == 1
    assert _calls(root) == ["suite"]

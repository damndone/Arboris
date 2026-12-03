"""scripts/rules_sync.py: a checkout whose AGENTS.md is behind main is refused, frozen baselines are not."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import rules_sync  # noqa: E402


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@example.invalid")
    _git(repo, "config", "user.name", "t")
    (repo / "AGENTS.md").write_text("rules v1\n")
    _git(repo, "add", "AGENTS.md")
    _git(repo, "commit", "-q", "-m", "rules v1")
    return repo


def _advance_main_rules(repo: Path) -> None:
    _git(repo, "checkout", "-q", "main")
    (repo / "AGENTS.md").write_text("rules v2\n")
    _git(repo, "commit", "-q", "-am", "rules v2")


def test_a_branch_that_contains_main_rules_passes(tmp_path):
    repo = _repo(tmp_path)
    _git(repo, "checkout", "-q", "-b", "feature")
    assert rules_sync.behind_main(repo) is None


def test_a_branch_behind_main_rules_is_refused_with_the_merge_fix(tmp_path):
    repo = _repo(tmp_path)
    _git(repo, "branch", "feature")
    _advance_main_rules(repo)
    _git(repo, "checkout", "-q", "feature")
    message = rules_sync.behind_main(repo)
    assert message is not None and "git merge main" in message


def test_a_branch_with_the_same_rules_text_passes_after_a_squash(tmp_path):
    repo = _repo(tmp_path)
    _git(repo, "branch", "feature")
    _advance_main_rules(repo)
    _git(repo, "checkout", "-q", "feature")
    (repo / "AGENTS.md").write_text("rules v2\n")
    assert rules_sync.behind_main(repo) is None


def test_a_checkout_at_a_release_or_retired_worktree_tag_is_a_frozen_baseline(tmp_path):
    repo = _repo(tmp_path)
    _git(repo, "tag", "v1.0.0")
    _git(repo, "tag", "archive/worktree/workbench-v1.0.0")
    _advance_main_rules(repo)
    _git(repo, "checkout", "-q", "v1.0.0")
    assert rules_sync.behind_main(repo) is None


def test_a_directory_outside_git_is_not_checked(tmp_path):
    assert rules_sync.behind_main(tmp_path) is None

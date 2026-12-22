"""The project folder can be renamed or moved: live scripts and commands find it from Git, never by a fixed path."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))

import check_dev_env  # noqa: E402
import rules_sync  # noqa: E402

DEPENDENCIES = (".venv", "frontend/node_modules")
RUNBOOK = "docs/manual/developer/04-instruction-audit.md"
MOVES = [
    ("项目规划", "Arboris"),
    ("Arboris", "项目 规划 2"),
    ("Arboris", "archive drive/研究/Arboris copy"),
]


def _git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def _link(checkout: Path, worktree: Path | str, cwd: Path) -> subprocess.CompletedProcess:
    return subprocess.run(["bash", str(checkout / "scripts/link-shared-deps.sh"), str(worktree)],
                          cwd=cwd, capture_output=True, text=True, check=False)


def _project(root: Path) -> Path:
    """A main checkout with shared dependencies and one linked worktree."""
    (root / "scripts").mkdir(parents=True)
    _git(root, "init", "-q", "-b", "main")
    _git(root, "config", "user.email", "t@example.invalid")
    _git(root, "config", "user.name", "t")
    shutil.copy(REPO / "scripts/link-shared-deps.sh", root / "scripts")
    (root / "scripts/storage_guard.py").write_text(
        "import json, pathlib, sys\nprint(json.dumps([str(pathlib.Path(__file__).resolve()), *sys.argv[1:]]))\n")
    (root / "AGENTS.md").write_text("rules\n")
    (root / ".gitignore").write_text(".venv\nnode_modules\n.worktrees/\n")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "base")
    for name in DEPENDENCIES:
        (root / name).mkdir(parents=True)
        (root / name / "marker").write_text("shared")
    worktree = root / ".worktrees/feature 功能"
    _git(root, "worktree", "add", "-q", "-b", "feature", str(worktree))
    linked = _link(root, worktree, root)
    assert linked.returncode == 0, linked.stderr
    return worktree


def _dependencies_work(root: Path, worktree: Path) -> None:
    for name in DEPENDENCIES:
        assert not os.path.isabs(os.readlink(worktree / name))
        assert (worktree / name).resolve() == (root / name).resolve()
        assert (worktree / name / "marker").read_text() == "shared"


def _guard_command(document: str) -> str:
    text = (REPO / document).read_text(encoding="utf-8").replace("\\\n", " ")
    [command] = re.findall(r'python3 "\$\(git rev-parse[^`\n]*--run COMMAND', text)
    return re.sub(r"--estimate-gb (<N>|N)", "--estimate-gb 1", command)


@pytest.mark.parametrize("before, after", MOVES)
def test_a_renamed_or_moved_project_keeps_its_worktrees_links_rules_and_guard(tmp_path, before, after):
    old, new = tmp_path / before, tmp_path / after
    relative = _project(old).relative_to(old)
    new.parent.mkdir(parents=True, exist_ok=True)
    old.rename(new)
    worktree = new / relative

    _dependencies_work(new, worktree)
    _git(new, "worktree", "repair", str(worktree))
    assert _git(worktree, "status", "--porcelain") == ""
    assert Path(_git(worktree, "rev-parse", "--show-toplevel")).resolve() == worktree.resolve()
    assert "prunable" not in _git(new, "worktree", "list", "--porcelain")
    assert check_dev_env.main_checkout(worktree) == new.resolve()
    assert rules_sync.behind_main(worktree) is None
    relinked = _link(worktree, ".", worktree)
    assert relinked.returncode == 0, relinked.stderr
    _dependencies_work(new, worktree)

    for document in ("AGENTS.md", RUNBOOK):
        ran = subprocess.run(["bash", "-c", _guard_command(document)], cwd=worktree, capture_output=True, text=True)
        assert ran.returncode == 0, ran.stderr
        guard, *arguments = json.loads(ran.stdout)
        assert Path(guard) == (new / "scripts/storage_guard.py").resolve()
        assert Path(arguments[1]).resolve() == worktree.resolve()


def test_a_moved_worktree_is_relinked_by_the_script(tmp_path):
    root = tmp_path / "Arboris"
    worktree = _project(root)
    moved = root / ".worktrees/lanes/feature 2"
    moved.parent.mkdir()
    _git(root, "worktree", "move", str(worktree), str(moved))
    assert not (moved / ".venv").exists()
    assert _link(root, moved, root).returncode == 0
    _dependencies_work(root, moved)


def test_a_worktree_reached_through_a_symlink_gets_working_links(tmp_path):
    root = tmp_path / "disk/deep/Arboris"
    worktree = _project(root)
    alias = tmp_path / "alias"
    alias.symlink_to(worktree)
    linked = _link(root, alias, root)
    assert linked.returncode == 0, linked.stderr
    _dependencies_work(root, worktree)


def test_live_scripts_and_instructions_name_no_home_directory():
    documents = [REPO / "AGENTS.md", *(REPO / "docs/manual/developer").glob("*.md")]
    tracked = _git(REPO, "ls-files", "-z", "scripts").split("\0")
    scripts = [REPO / name for name in tracked if name.endswith((".py", ".sh"))]
    assert scripts
    found = [f"{path.relative_to(REPO)}:{number}" for path in [*documents, *scripts] if path.is_file()
             for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
             if re.search(r"/(?:Users|home)/[^/\s]+/", line)]
    assert not found, ("Locate the project with `git rev-parse --path-format=absolute --git-common-dir` "
                       "or a relative path, so a renamed folder keeps working: " + ", ".join(found))

"""The frozen-baseline launcher changes only the runner's task admission, in memory, and only for a pinned runner."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from agent_eval import frozen_baseline  # noqa: E402

CHECK = next(iter(frozen_baseline.FROZEN_RUNNERS.values()))
FROZEN_TREE = Path(__file__).resolve().parents[1].parent / "eval-v191-frozen"


def stand_in_runner(tmp_path):
    path = tmp_path / "agent_eval_run.py"
    path.write_text(
        "import sys, types\n"
        "args = types.SimpleNamespace(nvidia_free_round='dev8')\n"
        "selected = set(sys.argv[1].split(','))\n"
        "class Parser:\n"
        "    def error(self, message):\n"
        "        print('REFUSED')\n"
        "        sys.exit(2)\n"
        "parser = Parser()\n"
        "def admit():\n"
        f"{CHECK}"
        "        parser.error('refused')\n"
        "    print('ADMITTED', __file__)\n"
        "admit()\n", encoding="utf-8")
    return path


def run_bootstrap(path, tasks):
    admitted = [list(frozen_baseline.DEV8_TASKS), sorted(frozen_baseline.PANELS["dev18-ask"].tasks)]
    return subprocess.run([sys.executable, "-c", frozen_baseline.BOOTSTRAP, str(path), CHECK, json.dumps(admitted),
                           tasks], capture_output=True, text=True)


@pytest.mark.parametrize(("tasks", "admitted"), [
    ("leverage.open,survival.open", True),
    ("iv_weak.goal", True),
    ("iv_weak.goal,leverage.open", False),
    ("binary_logit.goal", False),
])
def test_only_the_admission_changes_and_the_runner_keeps_its_own_path(tmp_path, tasks, admitted):
    path = stand_in_runner(tmp_path)
    before = path.read_bytes()
    result = run_bootstrap(path, tasks)
    if admitted:
        assert result.returncode == 0 and result.stdout.split() == ["ADMITTED", str(path)]
    else:
        assert result.returncode == 2 and result.stdout.strip() == "REFUSED"
    assert path.read_bytes() == before


def test_a_runner_without_the_pinned_check_is_not_run(tmp_path):
    path = tmp_path / "agent_eval_run.py"
    path.write_text("print('RAN')\n", encoding="utf-8")
    result = run_bootstrap(path, "leverage.open")
    assert result.returncode != 0 and "RAN" not in result.stdout


def test_an_unpinned_runner_is_refused_before_anything_runs(tmp_path):
    (tmp_path / "scripts").mkdir()
    (tmp_path / frozen_baseline.RUNNER).write_text("print('RAN')\n", encoding="utf-8")
    with pytest.raises(SystemExit, match="not a pinned frozen runner; nothing ran"):
        frozen_baseline.frozen_admission_check(tmp_path)


@pytest.mark.skipif(not (FROZEN_TREE / frozen_baseline.RUNNER).is_file(), reason="frozen v1.9.1 checkout not present")
def test_the_pinned_v191_runner_contains_the_check_once_and_compiles_patched():
    check = frozen_baseline.frozen_admission_check(FROZEN_TREE)
    source = (FROZEN_TREE / frozen_baseline.RUNNER).read_text(encoding="utf-8")
    assert source.count(check) == 1
    compile(source.replace(check, "    if False:\n"), str(FROZEN_TREE / frozen_baseline.RUNNER), "exec")


def test_repeats_get_numbered_directories_and_a_single_run_keeps_the_task_directory(tmp_path):
    assert frozen_baseline.run_dirs(tmp_path, ["a.open"], 1) == [("a.open", tmp_path / "a.open")]
    assert frozen_baseline.run_dirs(tmp_path, ["a.open", "b.open"], 2) == [
        ("a.open", tmp_path / "a.open.1"), ("a.open", tmp_path / "a.open.2"),
        ("b.open", tmp_path / "b.open.1"), ("b.open", tmp_path / "b.open.2")]


def test_a_panel_round_refuses_repeats(tmp_path, monkeypatch):
    monkeypatch.setattr(frozen_baseline, "frozen_admission_check", lambda tree: CHECK)
    monkeypatch.setattr(sys, "argv", ["frozen_baseline", "--tree", str(tmp_path), "--panel", "dev18-ask",
                                      "--panel-round", "r", "--llm-config", str(tmp_path / "c.json"),
                                      "--reason", "x", "--compare-round", "none", "--repeats", "2"])
    with pytest.raises(SystemExit, match="exploratory"):
        frozen_baseline.main()

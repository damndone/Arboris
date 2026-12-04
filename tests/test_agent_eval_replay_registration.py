"""A replay registers each task with the round registry, as every round must."""
import subprocess
import sys
from argparse import Namespace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/agent_eval"))

import replay_round  # noqa: E402


def test_each_replayed_task_carries_the_reason_and_compared_round(monkeypatch, tmp_path):
    seen = []
    monkeypatch.setattr(replay_round.subprocess, "run",
                        lambda command, **kwargs: seen.append(command) or subprocess.CompletedProcess(command, 0))
    registration = replay_round.registration_arguments(Namespace(reason="checks added", compare_round="r1", repeat_reason=""))
    replay_round._replay_one("qrdata.1", tmp_path / "round", tmp_path / "out", registration)
    assert seen[0][-4:] == ["--reason", "checks added", "--compare-round", "r1"]


def test_a_replay_without_a_reason_is_refused_before_any_task():
    result = subprocess.run([sys.executable, str(ROOT / "scripts/agent_eval/replay_round.py"), "round", "out"],
                            capture_output=True, text=True)
    assert result.returncode == 2 and "--reason" in result.stderr


def test_a_repeat_reason_travels_with_the_replay():
    registration = replay_round.registration_arguments(Namespace(reason="r", compare_round="", repeat_reason="lost"))
    assert registration == ["--reason", "r", "--repeat-reason", "lost"]

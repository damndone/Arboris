"""scripts/agent_eval/round_registry.py: a round states why it runs before it starts."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from agent_eval import round_registry  # noqa: E402

REASON = "prompt change to the IV planner can move iv_weak.goal"
ENTRY = {"out": "local/agent-eval/r1", "product_tree": {"backend": "a"}, "product_diff": "d", "tasks": ["iv_weak.goal"],
         "mode": "ask", "suite": "dev", "model": "nvidia", "replay_round": None, "route": "nvidia-free"}


def _register(tmp_path, entry=ENTRY, **options):
    arguments = {"reason": REASON, "compare_round": "none", **options}
    return round_registry.register(tmp_path, entry, **arguments)


def test_a_round_with_a_reason_and_a_compared_round_is_journaled(tmp_path):
    record = _register(tmp_path)
    lines = (tmp_path / round_registry.REGISTRY).read_text().splitlines()
    assert [json.loads(line)["reason"] for line in lines] == [REASON]
    assert record["compare_round"] == "none"


@pytest.mark.parametrize("options, fix", [
    ({"reason": "rerun"}, "--reason"),
    ({"compare_round": ""}, "--compare-round"),
])
def test_a_round_without_its_justification_is_refused(tmp_path, options, fix):
    with pytest.raises(round_registry.RegistrationRefused, match=fix):
        _register(tmp_path, **options)
    assert not (tmp_path / round_registry.REGISTRY).exists()


def test_an_identical_repeat_needs_a_repeat_reason(tmp_path):
    _register(tmp_path)
    with pytest.raises(round_registry.RegistrationRefused, match="--repeat-reason"):
        _register(tmp_path)
    _register(tmp_path, repeat_reason="provider returned 503 on half the tasks; need the other half")


def test_a_changed_product_is_not_a_repeat(tmp_path):
    _register(tmp_path)
    _register(tmp_path, entry={**ENTRY, "product_diff": "e"})


def test_a_paid_round_needs_the_users_words(tmp_path):
    with pytest.raises(round_registry.RegistrationRefused, match="--paid-approval"):
        _register(tmp_path, entry={**ENTRY, "route": "paid"})
    _register(tmp_path, entry={**ENTRY, "route": "paid"}, paid_approval="2026-12-03 user: use DeepSeek for this round")


@pytest.mark.parametrize("arguments, route", [
    ({"replay_round": Path("r")}, "replay"),
    ({"round_budget_cny": "1"}, "paid"),
    ({"nvidia_free_ledger": Path("l")}, "nvidia-free"),
    ({}, "configured"),
])
def test_route_of_names_the_provider_route(arguments, route):
    defaults = {"replay_round": None, "round_budget_cny": None, "nvidia_free_ledger": None, "free_route_ledger": None}
    assert round_registry.route_of(argparse.Namespace(**{**defaults, **arguments})) == route

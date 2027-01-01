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


EXPLORATORY = "locate the first refused call on iv_weak.goal before writing the fix"


def _register(tmp_path, entry=ENTRY, **options):
    arguments = {"reason": REASON, "compare_round": "none", "exploratory_reason": EXPLORATORY, **options}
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


def _finish(tmp_path, out=ENTRY["out"], group=""):
    record = tmp_path / out / group / "tasks" / "iv_weak.goal.r1" / "record.json"
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text("{}")


def test_an_identical_repeat_needs_a_repeat_reason(tmp_path):
    _register(tmp_path)
    _finish(tmp_path)
    with pytest.raises(round_registry.RegistrationRefused, match="--repeat-reason"):
        _register(tmp_path)
    _register(tmp_path, repeat_reason="provider returned 503 on half the tasks; need the other half")


def test_a_finished_task_in_a_mode_group_counts_as_a_result(tmp_path):
    _register(tmp_path)
    _finish(tmp_path, group="ask")
    with pytest.raises(round_registry.RegistrationRefused, match="--repeat-reason"):
        _register(tmp_path)


def test_an_attempt_stopped_before_any_task_finished_does_not_block_its_rerun(tmp_path):
    _register(tmp_path)
    (tmp_path / ENTRY["out"] / "tasks" / "iv_weak.goal.r1").mkdir(parents=True)
    _register(tmp_path)
    _finish(tmp_path)
    with pytest.raises(round_registry.RegistrationRefused, match="--repeat-reason"):
        _register(tmp_path)


def test_an_absolute_output_path_is_checked_where_it_is(tmp_path):
    out = tmp_path / "elsewhere"
    entry = {**ENTRY, "out": str(out)}
    _register(tmp_path, entry=entry)
    _register(tmp_path, entry=entry)
    _finish(tmp_path, out=str(out))
    with pytest.raises(round_registry.RegistrationRefused, match="--repeat-reason"):
        _register(tmp_path, entry=entry)


def test_an_entry_without_an_output_path_still_counts_as_a_result(tmp_path):
    entry = {**ENTRY, "out": ""}
    _register(tmp_path, entry=entry)
    with pytest.raises(round_registry.RegistrationRefused, match="--repeat-reason"):
        _register(tmp_path, entry=entry)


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


PANEL_ENTRY = {**ENTRY, "tasks": ["qrdata.368"], "suite": "external", "label": "v192-qr55-a"}


def test_a_live_round_outside_a_panel_must_say_it_is_exploratory(tmp_path):
    with pytest.raises(round_registry.RegistrationRefused, match="--panel"):
        _register(tmp_path, exploratory_reason="")
    record = _register(tmp_path)
    assert (record["exploratory"], record["panel"]) == (True, None)


def test_replay_and_heldout_rounds_need_no_panel(tmp_path):
    replay = _register(tmp_path, entry={**ENTRY, "route": "replay"}, exploratory_reason="")
    heldout = _register(tmp_path, entry={**ENTRY, "suite": "heldout"}, exploratory_reason="")
    assert not replay["exploratory"] and not heldout["exploratory"]


def test_a_panel_round_is_journaled_under_its_panel_and_round_label(tmp_path):
    record = _register(tmp_path, entry={**PANEL_ENTRY, "mode": "ask"}, panel="qr-certified-ask", exploratory_reason="")
    assert (record["panel"], record["panel_round"], record["exploratory"]) == ("qr-certified-ask", "v192-qr55-a", False)


@pytest.mark.parametrize("entry, fix", [
    ({**PANEL_ENTRY, "mode": "ask", "tasks": ["qrdata.999"]}, "does not contain"),
    ({**PANEL_ENTRY, "mode": "auto"}, "mode ask"),
    ({**PANEL_ENTRY, "mode": "ask", "label": ""}, "--panel-round"),
])
def test_a_round_that_does_not_fit_its_panel_is_refused(tmp_path, entry, fix):
    with pytest.raises(round_registry.RegistrationRefused, match=fix):
        _register(tmp_path, entry=entry, panel="qr-certified-ask", exploratory_reason="")
    with pytest.raises(round_registry.RegistrationRefused, match="unknown panel"):
        _register(tmp_path, entry=entry, panel="qr5", exploratory_reason="")


def test_panel_coverage_and_tuned_tasks_come_from_the_registry(tmp_path):
    from agent_eval import retest_panels
    for task in retest_panels.QR_CERTIFIED[:-1]:
        _register(tmp_path, entry={**PANEL_ENTRY, "mode": "ask", "tasks": [task]}, panel="qr-certified-ask",
                  exploratory_reason="")
    _register(tmp_path, entry={**ENTRY, "tasks": ["qrdata.368"]})
    registry = tmp_path / round_registry.REGISTRY
    partial = retest_panels.coverage(registry, "qr-certified-ask", "v192-qr55-a")
    assert (partial["complete"], partial["missing"]) == (False, [retest_panels.QR_CERTIFIED[-1]])
    _register(tmp_path, entry={**PANEL_ENTRY, "mode": "ask", "tasks": [retest_panels.QR_CERTIFIED[-1]]}, panel="qr-certified-ask",
              exploratory_reason="")
    assert retest_panels.coverage(registry, "qr-certified-ask", "v192-qr55-a")["complete"]
    assert retest_panels.tuned_tasks(registry) == ["qrdata.368"]


def test_a_panel_round_spanning_two_products_is_not_complete(tmp_path):
    from agent_eval import retest_panels
    for index, task in enumerate(retest_panels.QR_CERTIFIED):
        _register(tmp_path, entry={**PANEL_ENTRY, "mode": "ask", "tasks": [task],
                                   "product_tree": {"backend": "a" if index else "b"}},
                  panel="qr-certified-ask", exploratory_reason="")
    result = retest_panels.coverage(tmp_path / round_registry.REGISTRY, "qr-certified-ask", "v192-qr55-a")
    assert (result["missing"], result["product_trees"], result["complete"]) == ([], 2, False)


def test_the_panels_match_the_frozen_task_lists():
    from agent_eval import retest_panels
    pass3 = (Path(__file__).resolve().parents[1] / "scripts/agent_eval/pass3-cases.txt").read_text().split()
    assert sorted(retest_panels.DEV18) == sorted(pass3)
    assert len(set(retest_panels.QR55)) == 55
    verdicts = json.loads((Path(__file__).parents[1] / "evaluations/v1.9.2/qr55-certification/verdicts.json").read_bytes())
    assert set(retest_panels.QR_CERTIFIED) == {key for key, value in verdicts.items() if value["certified"]}
    assert len(retest_panels.QR_CERTIFIED) == 29
    assert all(panel.tasks and panel.baseline and panel.cadence for panel in retest_panels.PANELS.values())


def test_a_new_untracked_product_file_changes_the_round_identity(tmp_path):
    import subprocess
    product_diff = round_registry.product_diff
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "backend").mkdir()
    (tmp_path / "backend" / "kept.py").write_text("a = 1\n")
    subprocess.run(["git", "-C", str(tmp_path), "add", "."], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "x"], check=True)
    clean = product_diff(tmp_path)
    (tmp_path / "backend" / "new_check.py").write_text("RULE = 1\n")
    first = product_diff(tmp_path)
    (tmp_path / "backend" / "new_check.py").write_text("RULE = 2\n")
    assert len({clean, first, product_diff(tmp_path)}) == 3


def test_legacy_coverage_is_read_only_and_exploration_cannot_dispatch_excluded_tasks(tmp_path):
    from agent_eval.retest_panels import QR55, QR_CERTIFIED, coverage
    registry = tmp_path / round_registry.REGISTRY
    registry.parent.mkdir(parents=True)
    registry.write_text(json.dumps(dict(panel="qr55-ask", panel_round="prior", tasks=QR55)))
    assert coverage(registry, "qr55-ask", "prior")["complete"]
    with pytest.raises(round_registry.RegistrationRefused, match="certified"):
        _register(tmp_path, entry=PANEL_ENTRY, panel="qr55-ask")
    for name in set(QR55) - set(QR_CERTIFIED):
        with pytest.raises(round_registry.RegistrationRefused, match="certified"):
            _register(tmp_path, entry={**PANEL_ENTRY, "tasks": [name]})

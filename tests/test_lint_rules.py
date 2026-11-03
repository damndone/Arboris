"""The project lint rules hold, and each rule still catches the defect it came from."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import lint_rules  # noqa: E402


def test_the_repository_has_no_lint_violations():
    assert [str(violation) for violation in lint_rules.run()] == []


def test_every_rule_names_the_defect_it_came_from():
    assert all(rule.origin.strip() and rule.rule_id for rule in lint_rules.RULES)
    assert len({rule.rule_id for rule in lint_rules.RULES}) == len(lint_rules.RULES)


def _fake_root(tmp_path: Path, runner_source: str, gitignore: str = "node_modules\n") -> Path:
    runner = tmp_path / "backend/workbench/econometrics/runner.py"
    runner.parent.mkdir(parents=True)
    runner.write_text(runner_source)
    (tmp_path / ".gitignore").write_text(gitignore)
    return tmp_path


@pytest.mark.parametrize("source, flagged", [
    ("def _fit_ols_formula(f, d):\n    return smf.ols(formula=f, data=d).fit()\n", False),
    ("def run_ols(f, d):\n    return smf.ols(formula=f, data=d).fit()\n", True),
    ("def run_ols(f, d, w):\n    return smf.wls(formula=f, data=d, weights=w).fit()\n", True),
])
def test_an_ols_fit_outside_the_omission_path_is_flagged(tmp_path, source, flagged):
    found = list(lint_rules.ols_fits_go_through_the_omission_path(_fake_root(tmp_path, source)))
    assert bool(found) is flagged


def test_a_trailing_slash_on_node_modules_is_flagged(tmp_path):
    root = _fake_root(tmp_path, "", gitignore="dist\nnode_modules/\n")
    [violation] = lint_rules.gitignore_names_node_modules_without_a_trailing_slash(root)
    assert violation.line == 2


def test_an_ols_call_without_a_dataset_snapshot_is_flagged(tmp_path):
    root = _fake_root(tmp_path, "")
    caller = root / "backend/workbench/caller.py"
    caller.write_text("a = run_ols(frame, 'y', ['x'], True, 'm')\n"
                      "b = _orch().run_ols(frame, y='y', x=['x'], robust=True, model_id='m', dataset_snapshot={})\n")
    [violation] = lint_rules.ols_calls_pass_a_dataset_snapshot(root)
    assert (violation.path, violation.line) == ("backend/workbench/caller.py", 1)

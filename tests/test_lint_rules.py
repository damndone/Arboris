"""The project lint rules hold, and each rule still catches the defect it came from."""

from __future__ import annotations

import json
import sys
import subprocess
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import lint_rules  # noqa: E402


def test_handoff_identifiers_must_fit_the_commit_subject_parser(tmp_path):
    ledger = tmp_path / "docs/superpowers/handoffs/wave-tasks.json"
    ledger.parent.mkdir(parents=True)
    ledger.write_text(json.dumps({"tasks": [{"id": name} for name in ["A27", "AA1", "1A", "X2"]]}))
    rule = next(rule for rule in lint_rules.RULES if rule.rule_id == "handoff-task-id")
    problems = list(rule.check(tmp_path))
    assert len(problems) == 2 and all("A27" in problem.message for problem in problems), (
        "Use one uppercase letter followed by digits before freezing a task ledger")


def test_candidate_lint_checks_git_trailers_only_in_the_incoming_range(tmp_path):
    def git(*args):
        return subprocess.check_output(["git", "-c", "user.name=Test Author", "-c",
            "user.email=test@example.invalid", "-c", "commit.gpgsign=false", *args],
            cwd=tmp_path, text=True).strip()

    git("init", "--quiet")
    git("commit", "--allow-empty", "-qm", "Baseline without a trailer")
    base = git("rev-parse", "HEAD")
    git("commit", "--allow-empty", "-qm", "Subject mentions Co-Authored-By without a trailer")
    missing = git("rev-parse", "HEAD")
    git("commit", "--allow-empty", "-qm", "Signed lane work", "-m",
        "Co-Authored-By: Second Author <second@example.invalid>")
    assert lint_rules.unattributed_lane_commits(tmp_path, base, "HEAD") == [missing]
    assert lint_rules.unattributed_lane_commits(tmp_path, missing, "HEAD") == []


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


def test_a_direct_row_set_read_is_flagged_outside_the_derivation(tmp_path):
    root = _fake_root(tmp_path, "")
    reader = root / "backend/workbench/reader.py"
    reader.write_text("a = sample['row_set']\nb = sample.get('row_set')\nc = sample.get('row_order')\n")
    found = list(lint_rules.analysis_sample_row_set_is_derived(root))
    assert [(violation.path, violation.line) for violation in found] == [
        ("backend/workbench/reader.py", 1), ("backend/workbench/reader.py", 2)]


def test_a_linearmodels_formula_call_is_flagged_outside_its_fallbacks(tmp_path):
    root = _fake_root(tmp_path, "")
    (root / "backend/workbench/econometrics").mkdir(parents=True, exist_ok=True)
    module = root / "backend/workbench/econometrics/panel_iv.py"
    module.write_text("def run_iv_2sls():\n    return iv.IV2SLS.from_formula(f, data=d)\n"
                      "def other():\n    return panel.PanelOLS.from_formula(f, data=d)\n"
                      "def manova():\n    return MANOVA.from_formula(f, data=d)\n")
    [violation] = lint_rules.linearmodels_fits_skip_formulaic_when_they_can(root)
    assert (violation.path, violation.line) == ("backend/workbench/econometrics/panel_iv.py", 4)


def test_a_restricted_import_names_the_public_interface_to_use(tmp_path):
    root = _fake_root(tmp_path, "")
    agent = root / "backend/workbench/agent"
    agent.mkdir(parents=True)
    (agent / "model.py").write_text("from workbench.llm.client import LLMUpstreamError\n")
    (agent / "relative.py").write_text("import json\nfrom ..llm.client import LLMRequestBudgetExceeded\n")
    (agent / "absolute.py").write_text("import workbench.llm.client\n")
    (agent / "parent.py").write_text("from workbench.llm import client\n")
    (agent / "fine.py").write_text("from .model import LLMRequestBudgetExceeded\nfrom workbench.llm.config import LLMConfig\n")
    found = list(lint_rules.imports_respect_layer_boundaries(root))
    assert [(v.path, v.line) for v in found] == [
        ("backend/workbench/agent/absolute.py", 1), ("backend/workbench/agent/parent.py", 1),
        ("backend/workbench/agent/relative.py", 2)]
    assert all("workbench.agent.model" in v.message for v in found)


def test_every_restricted_import_says_what_to_use_and_where_it_came_from():
    for boundary in lint_rules.RESTRICTED_IMPORTS:
        assert boundary.message.strip() and boundary.origin.strip()
        assert all(path.startswith(boundary.files) for path in boundary.allow)


def test_context_tools_redirect_run_file_reads_to_the_compiler(tmp_path):
    agent = tmp_path / "backend/workbench/agent"
    tools = agent / "context_tools_support"
    tools.mkdir(parents=True)
    (agent / "context_compiler.py").write_text("path = root / 'artifacts_index.json'\n")
    (tools / "reader.py").write_text(
        "index = read_json(root / 'artifacts_index.json')\n"
        "profile = read_json(root / 'staged/data_profile.json')\n"
        "manifest = read_context_run_manifest(root)\n"
    )

    violations = list(lint_rules.agent_context_run_files_use_the_compiler(tmp_path))
    assert [item.line for item in violations] == [1, 2]
    assert "context_compiler.read_context_artifact_index" in violations[0].message
    assert "context_compiler.read_context_data_profile" in violations[1].message


def test_monkeypatch_stub_signature_catches_the_old_pair_ranks_stub(tmp_path):
    root = _fake_root(tmp_path, "")
    (root / "backend/workbench/native_math.py").write_text(
        "def _pair_ranks(a, b, keys, cache, check_cancel): pass\n"
    )
    tests = root / "tests"
    tests.mkdir()
    (tests / "test_default_path_speedups.py").write_text(
        "from workbench import native_math\n"
        "def test_stats(monkeypatch):\n"
        "    def corrected(a, b, keys, cache, check_cancel): pass\n"
        "    monkeypatch.setattr(native_math, '_pair_ranks', corrected)\n"
        "    monkeypatch.setattr(native_math, '_pair_ranks', lambda *args: None)\n"
        "    monkeypatch.setattr(native_math, '_pair_ranks', lambda matrix, keys, cache, check_cancel: None)\n"
        "    def stale(matrix, keys, cache, check_cancel): pass\n"
        "    monkeypatch.setattr(native_math, '_pair_ranks', stale)\n"
    )

    rule = next((item for item in lint_rules.RULES if item.rule_id == "monkeypatch-stub-signature"), None)
    assert rule is not None
    found = list(rule.check(root))
    assert [violation.line for violation in found] == [6, 8]
    assert all("workbench.native_math._pair_ranks" in violation.message for violation in found)


def test_private_cross_package_import_only_allows_the_frozen_occurrence(tmp_path):
    root = _fake_root(tmp_path, "")
    caller = root / "backend/workbench/http/caller.py"
    caller.parent.mkdir()
    caller.write_text(
        "from workbench.repository.run_repository import _read_manifest\n"
        "from ..repository.run_repository import _read_manifest as _again\n"
        "from ..repository.run_repository import read_manifest\n"
        "from .internal import _helper\n"
    )
    baseline = root / "scripts/lint_baselines/private_imports.json"
    baseline.parent.mkdir(parents=True)
    baseline.write_text(
        '{"backend/workbench/http/caller.py": {"workbench.repository.run_repository._read_manifest": 1}}\n'
    )

    rule = next((item for item in lint_rules.RULES if item.rule_id == "private-cross-package-imports"), None)
    assert rule is not None
    [violation] = rule.check(root)
    assert violation.line == 2
    assert "export a public name from workbench.repository.run_repository" in violation.message


def test_progressive_registration_cannot_grow_the_first_request_unconditionally(tmp_path):
    path = tmp_path / "backend/workbench/agent/progressive.py"
    path.parent.mkdir(parents=True)
    rule = next(r for r in lint_rules.RULES if r.rule_id == "bounded-discovery-tools")
    source = (lint_rules.ROOT / path.relative_to(tmp_path)).read_text()
    path.write_text(source)
    assert list(rule.check(tmp_path)) == []
    path.write_text(source.replace("STARTER = ", "STARTER = {'another_export'} | "))
    [violation] = rule.check(tmp_path)
    assert "inspect_request_details" in violation.message


def test_agents_md_pin_flags_a_policy_edit(tmp_path):
    target = tmp_path / "AGENTS.md"
    target.write_bytes((lint_rules.ROOT / "AGENTS.md").read_bytes())

    rule = next((item for item in lint_rules.RULES if item.rule_id == "agents-md-pinned"), None)
    assert rule is not None
    assert list(rule.check(tmp_path)) == []
    with target.open("ab") as stream:
        stream.write(b"\nAnother rule\n")
    [violation] = rule.check(tmp_path)
    assert violation.path == "AGENTS.md"
    assert "user approval" in violation.message


def test_handoff_uses_the_project_worktree_and_portable_inputs(tmp_path):
    root = tmp_path / "project"
    folder = root / "docs/superpowers/handoffs"
    folder.mkdir(parents=True)
    ledger = folder / "learning-tasks.json"
    check = root / "scripts/check_learning.py"
    check.parent.mkdir()
    check.touch()
    plan = folder / "learning.md"
    plan.touch()
    data = {"worktree": ".worktrees/arboris-learning", "readme": plan.relative_to(root).as_posix(),
            "handoff_resources": {"check": "scripts/check_learning.py"}}
    ledger.write_text(json.dumps(data))
    assert not list(lint_rules.project_handoff_paths(root))
    for path in ("/home/user/.codex/worktrees/learning", ".claude/worktrees/learning",
                 ".worktrees/../learning", ".worktrees", "C:\\Users\\user\\learning"):
        ledger.write_text(json.dumps(dict(data, worktree=path)))
        [failure] = lint_rules.project_handoff_paths(root)
        assert ".worktrees/" in failure.message


def test_an_archived_handoff_stays_valid_through_a_link_inside_the_project(tmp_path):
    root = tmp_path / "研究 项目"
    folder = root / "docs/superpowers/handoffs"
    archive = root / "docs/superpowers/archive/handoff"
    folder.mkdir(parents=True)
    archive.mkdir(parents=True)
    (archive / "plan.md").touch()
    (folder / "plan.md").symlink_to("../archive/handoff/plan.md")
    (folder / "old-tasks.json").write_text(json.dumps({"worktree": ".worktrees/retired", "tasks": [],
                                                       "readme": "docs/superpowers/handoffs/plan.md"}))
    assert not list(lint_rules.project_handoff_paths(root))
    (folder / "copy-tasks.json").symlink_to("old-tasks.json")
    [failure] = lint_rules.project_handoff_paths(root)
    assert "task ledger itself" in failure.message


def test_handoff_rejects_private_missing_and_escaping_resources(tmp_path):
    root = tmp_path / "project"
    folder = root / "docs/superpowers/handoffs"
    folder.mkdir(parents=True)
    outside = tmp_path / "private.py"
    outside.touch()
    (root / "alias.py").symlink_to(outside)
    ledger = folder / "learning-tasks.json"
    for path in ("~/private.py", str(outside), "../private.py", "alias.py", "scripts/missing.py"):
        ledger.write_text(json.dumps({"handoff_resources": {"check": path}}))
        [failure] = lint_rules.project_handoff_paths(root)
        assert "handoff_resources.check" in failure.message
        assert "repository-relative" in failure.message


def test_new_performance_project_roots_must_use_the_retention_owner(tmp_path):
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "perf_1m.py").write_text(
        "from workbench.projects import create_project as raw_project\n"
        "from workbench import projects\n"
        "from perf_evidence import create_active_project\n"
        "def family_run(out):\n"
        "    return raw_project(out, 'benchmark')\n"
        "def interactive(out):\n"
        "    raw_project(out, 'timestamped-project')\n"
        "    projects.create_project(out, 'duplicate')\n"
        "def managed(active):\n"
        "    return create_active_project(active)\n"
    )
    (scripts / "perf_new.py").write_text(
        "import workbench.projects as projects\n"
        "def another_run(out):\n"
        "    return projects.create_project(out, 'new-project')\n"
    )
    rule = next((rule for rule in lint_rules.RULES if rule.rule_id == "perf-project-retention-owner"), None)
    assert rule is not None
    violations = list(rule.check(tmp_path))
    assert [(item.path, item.line) for item in violations] == [
        ("scripts/perf_1m.py", 7), ("scripts/perf_1m.py", 8), ("scripts/perf_new.py", 3),
    ]
    assert all("perf_evidence.create_active_project" in item.message
               and "perf_evidence.finalize_active" in item.message for item in violations)


def test_release_loop_evidence_rejects_unmeasured_success():
    pending = {stage: {"status": "pending", "reason": "awaiting measurement"}
               for stage in ("recovery", "replay", "agent", "resources", "coordination")}
    assert list(lint_rules.loop_evidence_errors(pending)) == []
    for stage in pending:
        incomplete = {**pending, stage: {"status": "verified", "evidence": "report"}}
        assert list(lint_rules.loop_evidence_errors(incomplete)) == [
            f"{stage}: claim does not satisfy the release objective"]


def test_paired_agent_claim_requires_observed_requests_and_elapsed_times():
    pending = {stage: {"status": "pending", "reason": "awaiting measurement"}
               for stage in ("recovery", "replay", "resources", "coordination")}
    measured = {"status": "verified", "evidence": "paired-report", "measurement": "paired_live",
                "ask_positions": 5, "median_preplan_requests": 2, "early_completions": 0,
                "approval_errors": 0, "accuracy_delta": 0, "paired_correct": [[True, True]] * 5,
                "paired_requests": [[4, 2]] * 5, "paired_elapsed_seconds": [[30, 20]] * 5}
    assert list(lint_rules.loop_evidence_errors({**pending, "agent": measured})) == []
    for key in ("paired_requests", "paired_elapsed_seconds"):
        for missing in (None, [], {}):
            claim = {**measured, key: missing}
            assert list(lint_rules.loop_evidence_errors({**pending, "agent": claim})) == [
                "agent: claim does not satisfy the release objective"]


def test_paired_live_claim_requires_two_measurements_for_every_position():
    stages = {k: {"status": "pending", "reason": "awaiting measurement"}
              for k in ("recovery", "replay", "resources", "coordination")}
    names = ["a", "b", "c", "d", "e"]
    row = dict(status="verified", evidence="report", measurement="paired_live", ask_positions=5,
               median_preplan_requests=2, early_completions=0, approval_errors=0, accuracy_delta=0,
               paired_requests={k: [4, 2] for k in names}, paired_correct={k: [False, False] for k in names},
               paired_elapsed_seconds={k: [30.5, 20] for k in reversed(names)})
    def errors(**changes):
        return list(lint_rules.loop_evidence_errors({**stages, "agent": {**row, **changes}}))
    assert not errors()
    assert errors(paired_elapsed_seconds={"x": [30, 20], **{k: [30, 20] for k in names[1:]}})
    for values in ([[4, 2]], [[1]] * 5, [[True, 2]] * 5, [[-1, 2]] * 5, [[1.5, 2]] * 5):
        assert errors(paired_requests=values, paired_elapsed_seconds=[[30, 20]] * 5)
    assert errors(paired_elapsed_seconds={k: [30, float("nan")] for k in names})


def test_compaction_lint_rejects_conditional_and_late_journal(tmp_path):
    source = tmp_path / "scripts/agent_eval/compact_rounds.py"
    source.parent.mkdir(parents=True)
    source.write_text(
        "def replace_verified():\n"
        "    if approved:\n"
        "        note(journal, status='verified_before_replace')\n"
        "    os.replace(stage, path)\n"
        "def compact_tape():\n"
        "    path.unlink()\n"
        "    note(journal, status='verified_before_replace')\n"
        "def stage():\n"
        "    with tempfile.TemporaryDirectory() as folder:\n"
        "        pass\n"
    )
    errors = list(lint_rules.compaction_guards_precede_mutation(tmp_path))
    assert sorted(error.line for error in errors) == [4, 6, 9]


def test_resource_loop_requires_observed_counters_and_quiet_host():
    pending = {stage: {"status": "pending", "reason": "waiting for measurements"}
               for stage in ("recovery", "replay", "agent", "coordination")}
    row = {"status": "verified", "evidence": {"path": "result.json"}, "baseline_samples": 5,
           "alternating_pairs": 5, "noise_ratio": 0.01, "elapsed_ratio": 1.0, "rss_ratio": 1.0,
           "run_bytes_ratio": 1.0, "engine": "linearmodels", "build": "build digest",
           "input_sha256": "a" * 64, "swap": 0, "quiet_host": True, "undecided_reruns": 0,
           "allocation_peak": 1024, "written_bytes": 512,
           "bootstrap_ci": {"seconds": [0.9, 1.01], "rss_bytes": [1, 1.03], "run_bytes": [1, 1]}}
    assert not list(lint_rules.loop_evidence_errors({**pending, "resources": row}))
    for changes in ({"allocation_peak": None}, {"written_bytes": -1}, {"quiet_host": "false"},
                    {"swap": None}, {"input_sha256": "unknown"}, {"bootstrap_ci": {}},
                    {"bootstrap_ci": {**row["bootstrap_ci"], "rss_bytes": [1.1, 0.9]}}):
        assert list(lint_rules.loop_evidence_errors({**pending, "resources": {**row, **changes}}))


def test_recovery_claim_requires_measured_count_and_confirmed_unknown_handling():
    pending = {stage: {"status": "pending", "reason": "awaiting measurement"}
               for stage in ("replay", "agent", "resources", "coordination")}
    row = dict(status="verified", evidence="drill.json",
               interruptions=["before_send", "after_send", "after_receipt"],
               duplicate_completed_requests=0, unknown_accounted=True, unknown_stops_admission=True)
    assert not list(lint_rules.loop_evidence_errors({**pending, "recovery": row}))
    for change in ({"duplicate_completed_requests": False}, {"duplicate_completed_requests": 0.0},
                   {"unknown_accounted": "false"}, {"unknown_stops_admission": "false"}):
        assert list(lint_rules.loop_evidence_errors({**pending, "recovery": {**row, **change}}))


def test_verified_paired_accuracy_uses_the_graded_result_of_each_arm():
    stages = {key: {"status": "pending", "reason": "awaiting measurement"}
              for key in ("recovery", "replay", "resources", "coordination")}
    row = dict(status="verified", evidence="paired-report", measurement="paired_live", ask_positions=5,
               median_preplan_requests=2, early_completions=0, approval_errors=0,
               paired_requests=[[10, 5]] * 5, paired_elapsed_seconds=[[30, 20]] * 5, accuracy_delta=0.2)
    outcomes = [[False, True], [True, True], [True, False], [False, True], [False, False]]
    def errors(**changes):
        return list(lint_rules.loop_evidence_errors({**stages, "agent": {**row, **changes}}))
    assert not errors(paired_correct=outcomes)
    assert errors()
    assert errors(paired_correct=[[None, None]] * 5)
    assert errors(paired_correct=[*outcomes[:-1], [None, False]])
    assert errors(paired_correct=[[True, False]] * 5, accuracy_delta=0)
    assert errors(paired_correct=outcomes, accuracy_delta=0)


def test_agent_decisions_cannot_dispatch_on_a_benchmark_position(tmp_path):
    path = tmp_path / "backend/workbench/agent/select_method.py"
    path.parent.mkdir(parents=True)
    path.write_text('"""The original replay was QRData.368."""\n'
                    'def method(study):\n'
                    '    if study.position == "qrdata.368.r1": return "ols"\n'
                    '    return study.registered_design\n')
    violations = list(lint_rules.agent_code_ignores_evaluation_positions(tmp_path))
    assert [(v.path, v.line) for v in violations] == [("backend/workbench/agent/select_method.py", 3)]


@pytest.mark.parametrize("name, source, expected", [
    ("a.py", "#!/usr/bin/env python3\nimport os  # noqa: F401\nx = 1  # why\n# block\ndef f():\n    \"\"\"Doc.\"\"\"\n", [3, 4]),
    ("a.py", "s = '# not a comment'\n", []),
    ("a.ts", "// @ts-expect-error\nconst a = 1; // why\n/** doc */\nconst u = 'http://x';\n/* block */\n", [2, 5]),
    ("a.tsx", "const r = /\\/\\//g;\nconst t = `a ${'//'} b`;\nconst j = <a href=\"//x\">x</a>;\n", []),
    ("a.rs", "/// doc\n//! crate doc\nfn f<'a>(x: &'a str) -> char { 'x' } // why\nlet s = r#\"// no\"#;\n", [3]),
    ("a.cpp", "auto s = R\"(// no)\";\nint n = 1'000; // why\n", [2]),
    ("a.sh", "#!/bin/bash\n# shellcheck disable=SC2086\n# why\necho '#'\n", [3]),
])
def test_comment_scanner_finds_only_explanatory_comments(tmp_path, name, source, expected):
    import source_comments
    path = tmp_path / name
    path.write_text(source)
    assert source_comments.comment_lines(path) == expected


def _comment_root(tmp_path: Path, source: str, baseline: dict) -> Path:
    module = tmp_path / "backend/m.py"
    module.parent.mkdir(parents=True)
    module.write_text(source)
    (tmp_path / "scripts/lint_baselines").mkdir(parents=True)
    (tmp_path / "scripts/lint_baselines/comments.json").write_text(json.dumps(baseline))
    return tmp_path


def test_a_new_comment_beyond_the_baseline_is_flagged_with_the_fix(tmp_path):
    root = _comment_root(tmp_path, "a = 1  # old\nb = 2  # new\n", {"backend/m.py": 1})
    found = list(lint_rules.code_has_no_explanatory_comments(root))
    assert [(violation.path, violation.line) for violation in found] == [("backend/m.py", 2)]
    assert "clearer name" in found[0].message and "add a test" in found[0].message


def test_a_removed_comment_asks_to_tighten_the_baseline_and_the_tool_only_lowers_it(tmp_path):
    root = _comment_root(tmp_path, "a = 1\n", {"backend/m.py": 1})
    assert "--tighten-comment-baseline" in next(lint_rules.code_has_no_explanatory_comments(root)).message
    assert lint_rules.tighten_comment_baseline(root) == 1
    assert json.loads((root / "scripts/lint_baselines/comments.json").read_text()) == {}
    assert list(lint_rules.code_has_no_explanatory_comments(root)) == []


def test_comment_scan_skips_ignored_outputs_but_sees_new_files(tmp_path):
    import subprocess

    import source_comments
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    (tmp_path / ".gitignore").write_text("tests/runs/\n")
    for name in ("tests/runs/out.py", "tests/new_test.py"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text("x = 1  # why\n")
    assert [path.relative_to(tmp_path).as_posix() for path in source_comments.source_files(tmp_path)] == [
        "tests/new_test.py"]


def test_an_edited_frozen_evaluation_file_is_flagged(tmp_path):
    for name in lint_rules._FROZEN_EVALUATION_FILES:
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((lint_rules.ROOT / name).read_bytes())
    assert list(lint_rules.frozen_evaluation_files_are_pinned(tmp_path)) == []
    runner = tmp_path / "scripts/agent_eval/runner.py"
    runner.write_text(runner.read_text() + "\nCOMPLETION_MARKERS = ()\n")
    [violation] = lint_rules.frozen_evaluation_files_are_pinned(tmp_path)
    assert violation.path == "scripts/agent_eval/runner.py" and "frozen grader" in violation.message


@pytest.mark.parametrize("source, flagged", [
    ('import json\nSOURCE = "nvidia_free"\nif __name__ == "__main__":\n    print(SOURCE)\n', True),
    ('from agent_eval.round_registry import register\nSOURCE = "nvidia_free"\n'
     'if __name__ == "__main__":\n    register\n', False),
    ('SOURCE = "nvidia_free"\n', False),
    ('if __name__ == "__main__":\n    print("offline replay")\n', False),
])
def test_a_live_round_entrypoint_without_registration_is_flagged(tmp_path, source, flagged):
    driver = tmp_path / "scripts/agent_eval_v192_pilot.py"
    driver.parent.mkdir(parents=True)
    driver.write_text(source)
    found = list(lint_rules.live_evaluation_entrypoints_register_their_rounds(tmp_path))
    assert bool(found) is flagged
    assert all("--exploratory-reason" in violation.message for violation in found)


@pytest.mark.parametrize("python, typescript, expected", [
    ('def f(c):\n    """QRData 368 showed the gap."""\n    return c == "treated"\n', 'const a = "treated";\n', []),
    ('def f(c):\n    return c == "poa" or task == "qrdata.368"\n', "", ["backend/workbench/agent/x.py"]),
    ('X = {"owns_home": 1}\n', "", ["backend/workbench/agent/x.py"]),
    ('X = "binary_logit.goal.r1"\n', "", ["backend/workbench/agent/x.py"]),
    ("", "const q = 'QR368';\n", ["frontend/src/a.ts"]),
])
def test_product_code_naming_an_evaluation_task_is_flagged(tmp_path, python, typescript, expected):
    module = tmp_path / "backend/workbench/agent/x.py"
    module.parent.mkdir(parents=True)
    module.write_text(python)
    script = tmp_path / "frontend/src/a.ts"
    script.parent.mkdir(parents=True)
    script.write_text(typescript)
    (tmp_path / "frontend/src/a.test.ts").write_text("const fixture = 'qrdata.368';\n")
    found = list(lint_rules.product_code_names_no_evaluation_task(tmp_path))
    assert sorted({violation.path for violation in found}) == expected
    assert all("general rule" in violation.message for violation in found)


def test_the_evaluation_column_list_names_only_frozen_scenario_columns():
    from agent_eval.dgps import SCENARIOS
    columns = {column for scenario in SCENARIOS.values() for column in scenario.frame(1).columns}
    assert lint_rules._EVALUATION_COLUMNS <= columns


def test_an_agent_cut_that_never_measures_what_it_cut_is_found():
    import ast

    from lint_rules import _unstated_cuts

    unstated = ast.parse("def f(names):\n    return ', '.join(names[:20])\n")
    stated = ast.parse("def f(names):\n    return names[:20], max(0, len(names) - 20)\n")
    text = ast.parse("def f(error):\n    return str(error)[:300]\n")
    assert list(_unstated_cuts(unstated)) == [2]
    assert list(_unstated_cuts(stated)) == [] and list(_unstated_cuts(text)) == []


def test_head_and_listed_say_how_many_were_left_out():
    from workbench.agent.bounds import head, listed

    assert head(range(5), 3) == ([0, 1, 2], 2) and head([1], 3) == ([1], 0)
    assert listed(["a", "b", "c"], 2) == "a, b and 1 more" and listed(["a"], 2) == "a"


def test_a_call_of_an_import_the_function_rebinds_is_found():
    import ast

    from lint_rules import _calls_of_rebound_imports

    rebound = ast.parse("from bounds import head\ndef f(facts):\n    head = facts['head']\n    return head([1], 1)\n")
    renamed = ast.parse("from bounds import head\ndef f(facts):\n    run = facts['head']\n    return head([run], 1)\n")
    argument = ast.parse("import inspect\ndef f(inspect):\n    return inspect()\n")
    assert list(_calls_of_rebound_imports(rebound)) == [(4, "head")]
    assert list(_calls_of_rebound_imports(renamed)) == []
    assert list(_calls_of_rebound_imports(argument)) == [(3, "inspect")]


def test_replay_retention_runs_after_exit_even_if_the_worker_failed(tmp_path):
    path = tmp_path / "scripts/agent_eval/replay_round.py"
    path.parent.mkdir(parents=True)
    worker = "def _replay_one(folder):\n    with log():\n        exit_code = subprocess.run(cmd).returncode\n"
    share = "replay_retention.share_closed_inputs(folder, inputs)"
    compact = "    compact_rounds.compact(folder, set())\n"
    for body in (compact, compact + "    " + share, f"    if not exit_code: {share}\n" + compact):
        path.write_text(worker + body)
        [error] = lint_rules.replay_input_retention(tmp_path)
        assert "share_closed_inputs" in error.message
    path.write_text(worker + "    " + share + "\n" + compact)
    assert not list(lint_rules.replay_input_retention(tmp_path))


def test_completion_does_not_expand_numeric_samples_into_lists(tmp_path):
    path = tmp_path / "backend/workbench/agent/completion_rows.py"
    path.parent.mkdir(parents=True)
    path.write_text("rows = frame.dropna().to_numpy(dtype=float).tolist()\n")
    [error] = lint_rules.sample_buffer_retention(tmp_path)
    assert "native comparison" in error.message
    path.write_text("rows = frame.dropna().to_numpy(dtype=float)\n")
    assert not list(lint_rules.sample_buffer_retention(tmp_path))


def test_verified_uploads_and_replay_seeds_are_passed_as_files(tmp_path):
    for relative, expression in (
        ("backend/workbench/services/rerun_service.py", "verify_upload(root, sha)"),
        ("backend/workbench/orchestrator/__init__.py", "input_files[0]"),
        ("scripts/agent_eval_run.py", "dataset"),
    ):
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"payload = {expression}.read_bytes()\n")
        [error] = lint_rules.sample_buffer_retention(tmp_path)
        assert "registered_upload" in error.message
        path.write_text(f"payload = {expression}\nmanifest = small_manifest.read_bytes()\n")
    assert not list(lint_rules.sample_buffer_retention(tmp_path))


def test_evaluation_imports_keep_renamed_consumers_and_detect_retired_symbols(tmp_path):
    driver = tmp_path / "scripts/agent_eval"
    owner = tmp_path / "backend/workbench"
    driver.mkdir(parents=True)
    owner.mkdir(parents=True)
    (owner / "store.py").write_text("from reader import existing\n")
    (driver / "offline.py").write_text("from workbench.store import existing as read, _retired\n")
    issue, = lint_rules.evaluation_imports_resolve(tmp_path)
    assert issue.rule == "evaluation-imports" and "restore workbench.store._retired" in issue.message


@pytest.mark.parametrize("owner", ("agent/p7_pack_adapters", "services/pack_adapters"))
def test_adapter_imports_follow_real_uses_and_keep_public_exports(tmp_path, owner):
    adapters = tmp_path / "backend/workbench" / owner
    adapters.mkdir(parents=True)
    (adapters / "__init__.py").write_text("from .runner import execute\n")
    (adapters / "runner.py").write_text(
        "from __future__ import annotations\n"
        "from contracts import Outcome as Unused, Spec as Input\n"
        "import helper as public\n"
        "__all__ = ['public']\n"
        "def execute(data: Input): return data\n"
    )
    issue, = lint_rules.adapter_imports_are_used(tmp_path)
    assert issue.rule == "unused-adapter-import" and issue.line == 2
    assert "remove the unused import Unused" in issue.message


def test_private_facade_imports_and_duplicate_async_orchestration_are_visible(tmp_path):
    agent = tmp_path / "backend/workbench/agent"
    adapters = agent / "p7_pack_adapters"
    adapters.mkdir(parents=True)
    (adapters / "__init__.py").write_text("from .runner import execute, _unused, __all__\n")
    issue, = lint_rules.adapter_imports_are_used(tmp_path)
    assert "_unused" in issue.message
    (agent / "orchestration_tools.py").write_text("class Runner:\n" + "".join(
        f"    async def {name}(self):\n        state = await self.read()\n        return state\n"
        for name in ("first", "second")))
    assert len(list(lint_rules.duplicate_operation_bodies(tmp_path))) == 1


def test_data_operations_share_implementations_and_research_adapters_use_imports(tmp_path):
    base = tmp_path / "backend/workbench"
    operations = base / "data_operations"
    operations.mkdir(parents=True)
    (base / "research_tools.py").write_text("import unused\n")
    assert len(list(lint_rules.adapter_imports_are_used(tmp_path))) == 1
    cast = operations / "convert.py"
    common = "def one(spec):\n    key = spec.identity()\n    return key.value\n"
    cast.write_text(common + common.replace("one", "many"))
    issue, = lint_rules.duplicate_operation_bodies(tmp_path)
    assert "one and many" in issue.message
    cast.write_text(common + "def many(spec): return one(spec)\n")
    assert not list(lint_rules.duplicate_operation_bodies(tmp_path))
    for name in ("services/operation_catalog.py", "services/workflow_runtime.py", "contracts/workflow/validation.py",
                 "agent/plan_updates.py", "agent/operation_submissions.py"):
        other = base / name
        other.parent.mkdir(parents=True, exist_ok=True)
        other.write_text(common.replace("one", "duplicate"))
        issue, = lint_rules.duplicate_operation_bodies(tmp_path)
        assert "Share" in issue.message, "Scan both sides after relocating an operation."
        other.write_text("def many(spec): return one(spec)\n")
    assert not list(lint_rules.duplicate_operation_bodies(tmp_path))


def test_provider_reports_must_stream_tapes(tmp_path):
    report = tmp_path / "scripts/agent_eval/prefix_stability.py"
    report.parent.mkdir(parents=True)
    for expression in ("path.read_text()", "gzip.open(path).read()", "stream.readlines()", "path.read_bytes()"):
        report.write_text(expression)
        error, = lint_rules.provider_reports_stream(tmp_path)
        assert "iterate" in error.message
    report.write_text("for line in stream: json.loads(line)")
    assert not list(lint_rules.provider_reports_stream(tmp_path))
    (report.parent / "recorder.py").write_text("gzip.decompress(compacted.read_bytes())")
    issue, = lint_rules.provider_reports_stream(tmp_path)
    assert "iterate" in issue.message
    worker = tmp_path / "scripts/perf_agent_turn_replay.py"
    worker.write_text("dataset.write_bytes(source.read_bytes())\nleft = len(tape.queue)\n")
    assert len(list(lint_rules.provider_reports_stream(tmp_path))) == 3


def test_a_protocol_literal_outside_its_owner_names_the_producer(tmp_path):
    from lint_rules import protocol_literals_have_one_owner

    (tmp_path / "backend/workbench").mkdir(parents=True)
    (tmp_path / "backend/workbench/egress.py").write_text('PROTOCOL = "initial-plan-facts/v1"\n')
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests/test_fixture.py").write_text(
        'def test_shape():\n    """Builds an initial-plan-facts/v1 message."""\n'
        '    return {"context": {"protocol_version": "initial-plan-facts/v1"}}\n')
    [violation] = protocol_literals_have_one_owner(tmp_path)
    assert (violation.path, violation.line) == ("tests/test_fixture.py", 3)
    assert "facts_message" in violation.message and "INITIAL_PLAN_FACTS_PROTOCOL" in violation.message



@pytest.mark.parametrize("module", [
    "agent/reader.py", "contracts/workflow/graph.py", "services/workflow_requests.py",
    "postestimation/workflow_steps.py",
])
def test_a_new_text_only_refusal_beyond_the_baseline_names_refuse(tmp_path, module):
    from lint_rules import _REFUSAL_BASELINE, agent_refusals_offer_an_action

    reader = tmp_path / "backend/workbench" / module
    reader.parent.mkdir(parents=True)
    reader.write_text(
        "def read(x):\n"
        "    if x:\n        raise ToolVisibleError('old reason')\n"
        "    raise refuse(ToolVisibleError, 'new reason', field='f', choices=['a'])\n")
    (tmp_path / _REFUSAL_BASELINE).parent.mkdir(parents=True)
    (tmp_path / _REFUSAL_BASELINE).write_text(json.dumps({reader.relative_to(tmp_path).as_posix(): 1}))
    assert list(agent_refusals_offer_an_action(tmp_path)) == []
    reader.write_text("def read():\n    raise OperationValidationError('another reason')\n"
                                     "def other():\n    raise ToolVisibleError('reason')\n")
    [violation] = agent_refusals_offer_an_action(tmp_path)
    assert (violation.line, "refuse(" in violation.message) == (4, True)
    reader.write_text("def read():\n    return 1\n")
    [stale] = agent_refusals_offer_an_action(tmp_path)
    assert "--tighten-refusal-baseline" in stale.message


def test_a_new_comparison_with_a_declared_family_name_beyond_the_baseline_asks_for_a_property(tmp_path):
    from lint_rules import _FAMILY_BASELINE, agent_code_does_not_branch_on_family_names

    contracts = tmp_path / "backend/workbench/contracts/model"
    contracts.mkdir(parents=True)
    (contracts / "family.py").write_text("LOGIT = ModelFamilyContract(family='logit')\n"
                                         "IV = ModelFamilyContract(family='iv_2sls')\n")
    agent = tmp_path / "backend/workbench/agent"
    agent.mkdir(parents=True)
    (agent / "reader.py").write_text("def read(model):\n    return model['model_type'] == 'logit'\n")
    (tmp_path / _FAMILY_BASELINE).parent.mkdir(parents=True)
    (tmp_path / _FAMILY_BASELINE).write_text('{"backend/workbench/agent/reader.py": 1}')
    assert list(agent_code_does_not_branch_on_family_names(tmp_path)) == []
    (agent / "reader.py").write_text(
        "def read(model, diagnostics):\n"
        "    weak = diagnostics.get('iv_2sls', {})\n"
        "    if model['model_type'] in {'logit', 'probit'}:\n        return weak\n"
        "    return model['model_type'] != 'iv_2sls'\n")
    [violation] = agent_code_does_not_branch_on_family_names(tmp_path)
    assert (violation.line, "ModelFamilyContract" in violation.message) == (5, True)
    (agent / "reader.py").write_text("def read(model):\n    return model['serves_probability']\n")
    [stale] = agent_code_does_not_branch_on_family_names(tmp_path)
    assert "--tighten-family-baseline" in stale.message


def test_scientific_module_count_covers_new_files_and_cannot_be_raised(tmp_path):
    def git(*command):
        subprocess.run(["git", *command], cwd=tmp_path, check=True)

    git("init", "-q")
    baseline = tmp_path / "scripts/lint_baselines/scientific_files.json"
    baseline.parent.mkdir(parents=True)
    baseline.write_text('{"scientific_files": 1}')
    git("add", "scripts")
    git("-c", "user.name=test", "-c", "user.email=test@example.org", "-c", "commit.gpgsign=false",
        "commit", "-qm", "freeze")
    backend = tmp_path / "backend"
    backend.mkdir()
    (backend / "one.py").write_text("import pandas as pd, numpy\nfrom scipy.stats import norm")
    second = backend / "two.py"
    second.write_text("from . import numpy")
    check = lint_rules.scientific_files_only_decrease
    assert not list(check(tmp_path))
    for source in ("def fit():\n    import statsmodels.api", "importlib.import_module('arch')",
                   "from importlib import import_module as load\nload('sklearn.linear_model')",
                   "__import__('linearmodels')", "from pyreadstat import read_dta"):
        second.write_text(source)
        assert "native code" in next(check(tmp_path)).message
    baseline.write_text('{"scientific_files": 2}')
    assert "only shrink" in next(check(tmp_path)).message
    baseline.write_text('{"scientific_files": 1}')
    for path in backend.glob("*.py"):
        path.write_text("import math")
    assert "lower" in next(check(tmp_path)).message

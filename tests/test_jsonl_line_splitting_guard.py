"""JSON Lines must be split at newlines, never with ``str.splitlines()``.

``json.dumps(..., ensure_ascii=False)`` leaves U+2028, U+2029 and U+0085 raw
inside strings, and ``str.splitlines()`` splits there, so one such character in
a message made a whole session log unreadable (found 2026-11-03). This guard
finds ``json.loads`` on items of a ``.splitlines()`` loop. Existing readers are
listed with their count so they can be fixed one by one; none may be added.
"""
from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "backend" / "workbench"

# Readers found when the guard was added; remove an entry when its reader is fixed.
LEGACY_SPLITLINES_JSONL_READERS = {
    "agent/business_identity.py": 1,
    "agent/events.py": 2,
    "agent/model_replay.py": 1,
    "agent/plans.py": 1,
    "agent/proposals.py": 1,
    "analysis_ledger.py": 2,
    "capability_factory/binding_registry.py": 1,
    "capability_factory/dependency_store.py": 1,
    "development_control/events.py": 1,
    "development_control/promotion.py": 1,
    "development_control/retrospective.py": 1,
    "domain_memory/candidate_store.py": 1,
    "domain_memory/conflicts.py": 1,
    "domain_memory/project_index_store.py": 1,
    "domain_memory/review_scheduler.py": 1,
    "domain_memory/store.py": 1,
    "jsonl_store.py": 1,
    "qa/notebook_acceptance_evidence.py": 1,
    "qa/p7_acceptance.py": 1,
    "research_specifications.py": 1,
    "services/run_deletion.py": 2,
}


def _is_splitlines(node: ast.AST) -> bool:
    return isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "splitlines"


def _splits_lines(node: ast.AST, split_names: set[str]) -> bool:
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "enumerate" and node.args:
        node = node.args[0]
    return _is_splitlines(node) or (isinstance(node, ast.Name) and node.id in split_names)


def _loads_json(node: ast.AST) -> bool:
    return any(isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute) and call.func.attr == "loads"
               and isinstance(call.func.value, ast.Name) and call.func.value.id == "json"
               for call in ast.walk(node))


def _offences(tree: ast.AST) -> int:
    # ``lines = text.splitlines()`` and a later loop over ``lines`` count too.
    split_names = {target.id for node in ast.walk(tree) if isinstance(node, ast.Assign) and _is_splitlines(node.value)
                   for target in node.targets if isinstance(target, ast.Name)}
    count = 0
    for node in ast.walk(tree):
        if (isinstance(node, ast.For) and _splits_lines(node.iter, split_names)
                and any(_loads_json(item) for item in node.body)):
            count += 1
        elif isinstance(node, (ast.ListComp, ast.GeneratorExp, ast.SetComp, ast.DictComp)):
            if any(_splits_lines(generator.iter, split_names) for generator in node.generators) and _loads_json(node):
                count += 1
    return count


def _found() -> dict[str, int]:
    found = {}
    for path in sorted(ROOT.rglob("*.py")):
        count = _offences(ast.parse(path.read_text(encoding="utf-8")))
        if count:
            found[str(path.relative_to(ROOT))] = count
    return found


def test_no_new_jsonl_reader_splits_at_unicode_line_separators():
    found = _found()
    added = {path: count for path, count in found.items() if count > LEGACY_SPLITLINES_JSONL_READERS.get(path, 0)}
    assert not added, f"split JSON Lines with data.split(b'\\n'), not str.splitlines(): {added}"


def test_the_legacy_list_shrinks_when_a_reader_is_fixed():
    found = _found()
    stale = {path: count for path, count in LEGACY_SPLITLINES_JSONL_READERS.items() if found.get(path, 0) < count}
    assert not stale, f"update LEGACY_SPLITLINES_JSONL_READERS: {stale}"


def test_the_guard_sees_the_session_log_pattern():
    sample = "for line in data.decode('utf-8').splitlines():\n    index(json.loads(line))\n"
    assert _offences(ast.parse(sample)) == 1
    assert _offences(ast.parse("rows = [json.loads(x) for x in raw.splitlines() if x]\n")) == 1
    assert _offences(ast.parse("lines = raw.splitlines()\nfor i, line in enumerate(lines):\n    json.loads(line)\n")) == 1
    assert _offences(ast.parse("for line in data.split(b'\\n'):\n    json.loads(line)\n")) == 0

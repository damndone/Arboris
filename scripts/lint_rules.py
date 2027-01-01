"""Project lint rules: one per defect that a syntactic pattern can catch again.

Each rule names the defect it came from. A defect that no syntactic pattern can
catch gets a regression test instead. Run: `.venv/bin/python scripts/lint_rules.py`;
`tests/test_lint_rules.py` runs the same rules in the suite.
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import math
import re
import subprocess
import symtable
import sys
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from functools import cache
from pathlib import Path, PureWindowsPath

import source_comments

ROOT = Path(__file__).resolve().parents[1]


@dataclass(frozen=True)
class Violation:
    rule: str
    path: str
    line: int
    message: str

    def __str__(self) -> str:
        return f"{self.path}:{self.line}: [{self.rule}] {self.message}"


@dataclass(frozen=True)
class Rule:
    rule_id: str
    origin: str
    check: Callable[[Path], Iterator[Violation]]


def _relative(path: Path, root: Path) -> str:
    return str(path.relative_to(root))


def _formula_fit_calls(tree: ast.AST) -> Iterator[tuple[ast.Call, str | None]]:
    enclosing: list[str] = []

    def visit(node: ast.AST) -> Iterator[tuple[ast.Call, str | None]]:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            enclosing.append(node.name)
            for child in ast.iter_child_nodes(node):
                yield from visit(child)
            enclosing.pop()
            return
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr in {"ols", "wls"} and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "smf"):
            yield node, enclosing[-1] if enclosing else None
        for child in ast.iter_child_nodes(node):
            yield from visit(child)

    yield from visit(tree)


def ols_fits_go_through_the_omission_path(root: Path) -> Iterator[Violation]:
    runner = root / "backend/workbench/econometrics/runner.py"
    for call, function in _formula_fit_calls(ast.parse(runner.read_text(encoding="utf-8"))):
        if function != "_fit_ols_formula":
            yield Violation("ols-fit-through-omission", _relative(runner, root), call.lineno,
                            "fit OLS/WLS through _fit_ols_formula, so a rank-deficient design omits its "
                            "unidentified terms instead of reporting pseudo-inverse numbers")


def gitignore_names_node_modules_without_a_trailing_slash(root: Path) -> Iterator[Violation]:
    gitignore = root / ".gitignore"
    for number, line in enumerate(gitignore.read_text(encoding="utf-8").splitlines(), start=1):
        if line.strip() in {"node_modules/", "/node_modules/"}:
            yield Violation("gitignore-node-modules-symlink", _relative(gitignore, root), number,
                            "write node_modules without a trailing slash: the slash matches only directories, "
                            "so the symlinked node_modules in worktrees is not ignored")


def ols_calls_pass_a_dataset_snapshot(root: Path) -> Iterator[Violation]:
    for path in sorted((root / "backend").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            name = node.func.attr if isinstance(node.func, ast.Attribute) else getattr(node.func, "id", None)
            if name == "run_ols" and not any(keyword.arg == "dataset_snapshot" for keyword in node.keywords):
                yield Violation("ols-call-dataset-snapshot", _relative(path, root), node.lineno,
                                "pass dataset_snapshot to run_ols: without it the fit fingerprints every cell of the "
                                "whole frame, unused columns included")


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


def splitlines_jsonl_readers(tree: ast.AST) -> Iterator[ast.AST]:
    """Loops and comprehensions that ``json.loads`` items of a ``.splitlines()`` result."""
    # ``lines = text.splitlines()`` and a later loop over ``lines`` count too.
    split_names = {target.id for node in ast.walk(tree) if isinstance(node, ast.Assign) and _is_splitlines(node.value)
                   for target in node.targets if isinstance(target, ast.Name)}
    for node in ast.walk(tree):
        if (isinstance(node, ast.For) and _splits_lines(node.iter, split_names)
                and any(_loads_json(item) for item in node.body)):
            yield node
        elif isinstance(node, (ast.ListComp, ast.GeneratorExp, ast.SetComp, ast.DictComp)):
            if any(_splits_lines(generator.iter, split_names) for generator in node.generators) and _loads_json(node):
                yield node


#: AGENTS.md: scripts/devline_memory.py is legacy migration evidence, not to be rewritten.
_JSONL_RULE_EXEMPT = frozenset({"scripts/devline_memory.py"})


def jsonl_is_split_at_newlines_only(root: Path) -> Iterator[Violation]:
    for folder in ("backend", "scripts"):
        for path in sorted((root / folder).rglob("*.py")):
            if _relative(path, root) in _JSONL_RULE_EXEMPT:
                continue
            for node in splitlines_jsonl_readers(ast.parse(path.read_text(encoding="utf-8"))):
                yield Violation("jsonl-split-at-newline", _relative(path, root), node.lineno,
                                "split JSON Lines with workbench.jsonl_store.jsonl_lines, not str.splitlines(): "
                                "it also splits at U+2028/U+2029/U+0085, which json.dumps(ensure_ascii=False) "
                                "leaves raw inside strings")


#: The one reader that derives the set, and the archive tool that packs results saved before v1.9.1.
_ROW_SET_READERS = frozenset({"backend/workbench/econometrics/ols_contract.py", "scripts/pack_ols_result.py"})


def _reads_row_set(node: ast.AST) -> bool:
    if isinstance(node, ast.Subscript):
        key = node.slice
        return isinstance(key, ast.Constant) and key.value == "row_set"
    return (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "get"
            and bool(node.args) and isinstance(node.args[0], ast.Constant) and node.args[0].value == "row_set")


def analysis_sample_row_set_is_derived(root: Path) -> Iterator[Violation]:
    for folder in ("backend", "scripts"):
        for path in sorted((root / folder).rglob("*.py")):
            if _relative(path, root) in _ROW_SET_READERS:
                continue
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if _reads_row_set(node):
                    yield Violation("analysis-sample-row-set-derived", _relative(path, root), node.lineno,
                                    "read the analysis rows through ols_contract.analysis_sample_row_set: results "
                                    "written since v1.9.1 store only row_order")


# Where a formula-free model is tried first and the formula is the fallback.
_FORMULA_FALLBACKS = frozenset({("backend/workbench/econometrics/panel_design.py", "panel_ols_model"),
                                ("backend/workbench/econometrics/panel_iv.py", "run_iv_2sls")})


def _linearmodels_formula_calls(tree: ast.AST) -> Iterator[tuple[ast.Call, str | None]]:
    enclosing: list[str] = []

    def visit(node: ast.AST) -> Iterator[tuple[ast.Call, str | None]]:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            enclosing.append(node.name)
            for child in ast.iter_child_nodes(node):
                yield from visit(child)
            enclosing.pop()
            return
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "from_formula"
                and isinstance(node.func.value, (ast.Attribute, ast.Name))
                and getattr(node.func.value, "attr", getattr(node.func.value, "id", "")) in {"PanelOLS", "IV2SLS"}):
            yield node, enclosing[-1] if enclosing else None
        for child in ast.iter_child_nodes(node):
            yield from visit(child)

    yield from visit(tree)


def linearmodels_fits_skip_formulaic_when_they_can(root: Path) -> Iterator[Violation]:
    for path in sorted((root / "backend/workbench/econometrics").rglob("*.py")):
        relative = _relative(path, root)
        for call, function in _linearmodels_formula_calls(ast.parse(path.read_text(encoding="utf-8"))):
            if (relative, function) not in _FORMULA_FALLBACKS:
                yield Violation("linearmodels-formula-fallback-only", relative, call.lineno,
                                "build PanelOLS through panel_design.panel_ols_model and IV2SLS through the "
                                "formula-free branch of run_iv_2sls; formulaic leaves a copy of the data in "
                                "reference cycles")


@dataclass(frozen=True)
class RestrictedImport:
    """One cross-layer boundary, written like ESLint's ``no-restricted-imports``.

    ``message`` says which public interface to use instead, so the error is the fix.
    """
    files: str
    module: str
    allow: tuple[str, ...]
    message: str
    origin: str


RESTRICTED_IMPORTS: tuple[RestrictedImport, ...] = (
    RestrictedImport(
        files="backend/workbench/agent/", module="workbench.llm.client",
        allow=("backend/workbench/agent/model.py",),
        message="import provider names (LLMRequestBudgetExceeded, LLMUpstreamError, ...) from workbench.agent.model, "
                "the agent layer's provider adapter; only agent/model.py imports workbench.llm.client",
        origin="fa70e117 (2026-11-13): agent/step_observation.py imported LLMRequestBudgetExceeded from llm.client "
               "while turn_loop imported the same class from agent.model"),
)


def _module_name(path: Path, root: Path) -> str:
    parts = path.relative_to(root / "backend").with_suffix("").parts
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def _import_from_module(node: ast.ImportFrom, package: str) -> str:
    if not node.level:
        return node.module or ""
    parts = package.split(".")
    base = parts[:len(parts) - (node.level - 1)]
    return ".".join(base + ([node.module] if node.module else []))


def _imported_modules(tree: ast.AST, module: str, is_package: bool) -> Iterator[tuple[int, str]]:
    package = module if is_package else module.rpartition(".")[0]
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node.lineno, alias.name
        elif isinstance(node, ast.ImportFrom):
            source = _import_from_module(node, package)
            yield node.lineno, source
            for alias in node.names:
                yield node.lineno, f"{source}.{alias.name}"


def imports_respect_layer_boundaries(root: Path) -> Iterator[Violation]:
    for boundary in RESTRICTED_IMPORTS:
        for path in sorted((root / boundary.files).rglob("*.py")):
            relative = _relative(path, root)
            if relative in boundary.allow:
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            seen = set()
            for line, name in _imported_modules(tree, _module_name(path, root), path.name == "__init__.py"):
                if (name == boundary.module or name.startswith(boundary.module + ".")) and line not in seen:
                    seen.add(line)
                    yield Violation("restricted-imports", relative, line,
                                    f"{boundary.module} is not imported here: {boundary.message}")


_CONTEXT_FILE_READERS = {
    "artifacts_index.json": "read_context_artifact_index",
    "data_profile.json": "read_context_data_profile",
    "run_manifest.json": "read_context_run_manifest",
}


def agent_context_run_files_use_the_compiler(root: Path) -> Iterator[Violation]:
    folder = root / "backend/workbench/agent/context_tools_support"
    for path in sorted(folder.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
                continue
            filename = Path(node.value).name
            if (reader := _CONTEXT_FILE_READERS.get(filename)) is not None:
                message = f"read {filename} through workbench.agent.context_compiler.{reader}"
                if filename == "artifacts_index.json":
                    message += "; use has_context_artifact_index to test index presence before a legacy fallback"
                yield Violation(
                    "agent-context-run-file-owner", _relative(path, root), node.lineno,
                    message,
                )


def _scope_nodes(scope: ast.AST) -> Iterator[ast.AST]:
    for node in ast.iter_child_nodes(scope):
        yield node
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            yield from _scope_nodes(node)


def _dotted_name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute) and (base := _dotted_name(node.value)):
        return f"{base}.{node.attr}"
    return ""


def _absolute_imports(nodes: list[ast.AST]) -> dict[str, str]:
    imports = {}
    for node in nodes:
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".", 1)[0]
                imports[alias.asname or top] = alias.name if alias.asname else top
        elif isinstance(node, ast.ImportFrom) and not node.level and node.module:
            for alias in node.names:
                imports[alias.asname or alias.name] = f"{node.module}.{alias.name}"
    return imports


# The retention helper owns its call. Existing workers accept a fresh output root.
_PERF_PROJECT_FACTORIES = {
    "perf_1m.py": "family_run",
    "perf_agent_turn_replay.py": "run",
    "perf_evidence.py": "create_active_project",
    "perf_fast_iv_cancel.py": "worker",
    "perf_native_io.py": "worker",
}


def _performance_project_calls(scope: ast.AST, inherited_imports: dict[str, str]) -> Iterator[tuple[ast.AST, int]]:
    nodes = list(_scope_nodes(scope))
    imports = inherited_imports | _absolute_imports(nodes)
    for node in nodes:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            yield from _performance_project_calls(node, imports)
        if isinstance(node, ast.Call):
            alias, _, rest = _dotted_name(node.func).partition(".")
            target = ".".join(part for part in (imports.get(alias, ""), rest) if part)
            if target == "workbench.projects.create_project":
                yield scope, node.lineno


def performance_projects_use_retention_owner(root: Path) -> Iterator[Violation]:
    for path in sorted((root / "scripts").glob("perf_*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        owner = _PERF_PROJECT_FACTORIES.get(path.name)
        for scope, line in _performance_project_calls(tree, {}):
            if isinstance(scope, ast.FunctionDef) and scope in tree.body and scope.name == owner:
                owner = None  # One existing creation call per owner.
                continue
            yield Violation(
                "perf-project-retention-owner", _relative(path, root), line,
                "Create projects through perf_evidence.create_active_project in one campaign active tree. "
                "Keep worker logs with perf_evidence.retain_worker_logs and call perf_evidence.finalize_active "
                "to verify and journal each observation before starting another.",
            )


def replay_input_retention(root: Path) -> Iterator[Violation]:
    path = root / "scripts/agent_eval/replay_round.py"
    if not path.exists():
        return
    tree = ast.parse(path.read_text(encoding="utf-8"))
    worker = next((n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_replay_one"), None)
    calls = []
    for statement in worker.body if worker else ():
        if isinstance(statement, (ast.Return, ast.Raise)):
            break
        statements = statement.body if isinstance(statement, ast.With) else [statement]
        for line in statements:
            value = getattr(line, "value", None)
            if isinstance(value, ast.Attribute) and value.attr == "returncode":
                value = value.value
            if isinstance(value, ast.Call):
                name = _dotted_name(value.func)
                if name == "subprocess.run" or (value.args and _dotted_name(value.args[0]) == "folder"):
                    calls.append(name)
    for expected in ("subprocess.run", "replay_retention.share_closed_inputs", "compact_rounds.compact"):
        if expected not in calls:
            yield Violation("replay-input-retention", _relative(path, root), worker.lineno if worker else 1,
                            "After subprocess.run call replay_retention.share_closed_inputs(folder, inputs) "
                            "before compact_rounds.compact(folder, ...). Keep both outside success-only branches.")
            return
        calls = calls[calls.index(expected) + 1:]


def provider_reports_stream(root: Path) -> Iterator[Violation]:
    worker = root / "scripts/perf_agent_turn_replay.py"
    if worker.is_file():
        for node in ast.walk(ast.parse(worker.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Attribute) and _dotted_name(node) == "tape.queue":
                yield Violation("provider-report-stream", _relative(worker, root), node.lineno,
                                "use tape.finish_replay() for the final count outside hash-pinned positions")
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and (
                    _dotted_name(node.func) == "gzip.decompress" or
                    node.func.attr == "write_bytes" and any(isinstance(arg, ast.Attribute) and arg.attr == "read_bytes"
                                                           for arg in ast.walk(node))):
                yield Violation("provider-report-stream", _relative(worker, root), node.lineno,
                                "reference the registered dataset directly and map replies with _seed_replay")
    for name in ("prefix_stability.py", "dispatch_timing.py", "recorder.py", "tape_rows.py"):
        path = root / "scripts/agent_eval" / name
        if not path.is_file():
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and (
                node.func.attr in {"read_text", "read_bytes", "readlines"} or
                node.func.attr == "read" and not node.args and not node.keywords
            ):
                yield Violation("provider-report-stream", _relative(path, root), node.lineno,
                                "iterate JSONL and gzip streams one record at a time with tape_rows.rows(path)")


def sample_buffer_retention(root: Path) -> Iterator[Violation]:
    workbench = root / "backend/workbench"
    paths = [root / "scripts/agent_eval_run.py", workbench / "ingestion.py", workbench / "cli_commands.py",
             workbench / "lineage/upload_store.py", workbench / "orchestrator/__init__.py",
             workbench / "agent/orchestration_proposals.py", workbench / "http/data_operation_routes.py",
             workbench / "http/rerun_routes.py", workbench / "services/draft_service.py",
             workbench / "services/rerun_service.py", workbench / "services/run_service.py"]
    inputs = {"verify_upload", "resolve_upload", "input_files", "upload_file", "upload_path",
              "registered_upload", "dataset", "source", "source_path", "saved_path", "data"}
    for path in paths:
        if not path.is_file():
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute) or node.func.attr != "read_bytes":
                continue
            if any((isinstance(part, ast.Name) and part.id in inputs)
                   or (isinstance(part, ast.Attribute) and part.attr in inputs)
                   for part in ast.walk(node.func.value)):
                yield Violation("sample-buffer-retention", _relative(path, root), node.lineno,
                                "Pass upload_file or registered_upload to dispatch. Use sha256_file or "
                                "copy_upload for input snapshots without reading the entire file into Python.")
    for path in (root / "backend/workbench/agent").glob("completion*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                continue
            if node.func.attr == "tolist" and any(isinstance(part, ast.Attribute) and part.attr == "to_numpy"
                                                  for part in ast.walk(node.func.value)):
                yield Violation("sample-buffer-retention", _relative(path, root), node.lineno,
                                "Pass the numeric sample buffer to a native comparison instead of materializing "
                                "Python row lists during completion checks.")


def _monkeypatch_stubs(scope, inherited_imports, inherited_stubs):
    nodes = list(_scope_nodes(scope))
    imports = inherited_imports | _absolute_imports(nodes)
    stubs = inherited_stubs | {node.name: node.args for node in nodes
                              if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}

    for node in nodes:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            yield from _monkeypatch_stubs(node, imports, stubs)
        if not isinstance(node, ast.Call) or len(node.args) != 3 or _dotted_name(node.func) != "monkeypatch.setattr":
            continue
        owner, attribute, replacement = node.args
        if not isinstance(attribute, ast.Constant) or not isinstance(attribute.value, str):
            continue
        alias, _, rest = _dotted_name(owner).partition(".")
        module = ".".join(part for part in (imports.get(alias, ""), rest) if part)
        if not module.startswith("workbench."):
            continue
        stub = replacement.args if isinstance(replacement, ast.Lambda) else stubs.get(_dotted_name(replacement))
        if stub is not None:
            yield node.lineno, module, attribute.value, stub


def _positional_count(args: ast.arguments) -> int:
    return len(args.posonlyargs) + len(args.args)


def monkeypatch_stub_signatures_match(root: Path) -> Iterator[Violation]:
    @cache
    def functions(module: str) -> dict[str, ast.arguments]:
        base = root / "backend" / Path(*module.split("."))
        for path in (base.with_suffix(".py"), base / "__init__.py"):
            if path.is_file():
                tree = ast.parse(path.read_text(encoding="utf-8"))
                return {node.name: node.args for node in _scope_nodes(tree)
                        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
        return {}

    for path in sorted((root / "tests").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for line, module, name, stub in _monkeypatch_stubs(tree, {}, {}):
            target = functions(module).get(name)
            if target is None or stub.vararg is not None or target.vararg is not None:
                continue
            actual, expected = _positional_count(stub), _positional_count(target)
            if actual != expected:
                yield Violation("monkeypatch-stub-signature", _relative(path, root), line,
                                f"match the signature of {module}.{name}: the replacement has {actual} "
                                f"positional parameters, but the function declares {expected}")


_PRIVATE_IMPORT_BASELINE = "scripts/lint_baselines/private_imports.json"


def _private_import_occurrences(root: Path) -> Iterator[tuple[str, int, str, str]]:
    for path in sorted((root / "backend/workbench").rglob("*.py")):
        module = _module_name(path, root)
        source_layer = module.split(".")[1:2]
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for line, qualified in _imported_modules(tree, module, path.name == "__init__.py"):
            imported_from, _, name = qualified.rpartition(".")
            if (qualified.startswith("workbench.") and qualified.split(".")[1:2] != source_layer
                    and name.startswith("_") and not name.startswith("__")):
                yield _relative(path, root), line, qualified, imported_from


def _private_import_baseline_increases(root: Path, baseline: dict) -> Iterator[str]:
    if not (root / ".git").exists():
        return
    commits = subprocess.check_output(
        ["git", "log", "-2", "--format=%H", "--", _PRIVATE_IMPORT_BASELINE], cwd=root, text=True,
    ).split()
    for commit in commits:
        previous = json.loads(subprocess.check_output(
            ["git", "show", f"{commit}:{_PRIVATE_IMPORT_BASELINE}"], cwd=root, text=True,
        ))
        for path, imports in baseline.items():
            for name, count in imports.items():
                if count > previous.get(path, {}).get(name, 0):
                    yield f"{path} imports {name}"


def private_cross_package_imports_stay_in_baseline(root: Path) -> Iterator[Violation]:
    path = root / _PRIVATE_IMPORT_BASELINE
    baseline = json.loads(path.read_text(encoding="utf-8"))
    for entry in sorted(set(_private_import_baseline_increases(root, baseline))):
        yield Violation("private-cross-package-imports", _PRIVATE_IMPORT_BASELINE, 1,
                        f"the baseline can only shrink ({entry}); export and use a public name")
    seen: Counter[tuple[str, str]] = Counter()
    for caller, line, qualified, module in _private_import_occurrences(root):
        key = (caller, qualified)
        seen[key] += 1
        if seen[key] > baseline.get(caller, {}).get(qualified, 0):
            yield Violation("private-cross-package-imports", caller, line,
                            f"{qualified} is private; export a public name from {module} and import it")


_COMMENT_BASELINE = "scripts/lint_baselines/comments.json"


def _comment_counts(root: Path) -> dict[str, list[int]]:
    counts = {}
    for path in source_comments.source_files(root):
        if lines := source_comments.comment_lines(path):
            counts[_relative(path, root)] = lines
    return counts


def _count_baseline_increases(root: Path, filename: str, baseline: dict[str, int]) -> Iterator[str]:
    if not (root / ".git").exists():
        return
    for commit in subprocess.check_output(
            ["git", "log", "-2", "--format=%H", "--", filename], cwd=root, text=True).split():
        previous = json.loads(subprocess.check_output(
            ["git", "show", f"{commit}:{filename}"], cwd=root, text=True))
        for path, count in baseline.items():
            if count > previous.get(path, 0):
                yield path


def scientific_files_only_decrease(root: Path) -> Iterator[Violation]:
    from rust_migration_metrics import backend_files, scientific_imports

    rule = "scientific-files"
    filename = "scripts/lint_baselines/scientific_files.json"
    path = root / filename
    baseline = json.loads(path.read_text()) if path.is_file() else {}
    limit = baseline.get("scientific_files")
    if (type(limit) is not int or limit < 0 or len(baseline) != 1
            or any(_count_baseline_increases(root, filename, baseline))):
        yield Violation(rule, filename, 1, "restore the scientific file count ceiling; it can only shrink")
        return
    actual = sum(1 for _ in scientific_imports(backend_files(root, source_comments.source_files(root))))
    if actual != limit:
        fix = ("reuse existing bindings or move computation to native code" if actual > limit
               else "lower the scientific_files baseline to the new count")
        yield Violation(rule, filename, 1, f"{actual} scientific backend modules, baseline {limit}; {fix}")


def code_has_no_explanatory_comments(root: Path) -> Iterator[Violation]:
    baseline_path = root / _COMMENT_BASELINE
    baseline = json.loads(baseline_path.read_text(encoding="utf-8")) if baseline_path.is_file() else {}
    for path in sorted(set(_count_baseline_increases(root, _COMMENT_BASELINE, baseline))):
        yield Violation("no-comments", _COMMENT_BASELINE, 1,
                        f"the comment baseline only shrinks ({path} went up); remove the new comments instead")
    counts = _comment_counts(root)
    for path, lines in counts.items():
        allowed = baseline.get(path, 0)
        if len(lines) > allowed:
            yield Violation("no-comments", path, lines[allowed],
                            f"{len(lines)} comments, baseline {allowed}: delete the comment; if the code needs it, "
                            "give the variable or function a clearer name, or add a test that shows the behaviour "
                            "(docstrings, doc comments and tool directives are allowed)")
    stale = sorted(path for path, allowed in baseline.items() if len(counts.get(path, ())) < allowed)
    if stale:
        yield Violation("no-comments", _COMMENT_BASELINE, 1,
                        f"{len(stale)} files have fewer comments than the baseline (first: {stale[0]}); run "
                        "`python3 scripts/lint_rules.py --tighten-comment-baseline` to lower it")


def tighten_comment_baseline(root: Path = ROOT) -> int:
    path = root / _COMMENT_BASELINE
    baseline = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    counts = _comment_counts(root)
    tightened = {name: min(allowed, len(counts.get(name, ()))) for name, allowed in baseline.items()}
    tightened = {name: count for name, count in sorted(tightened.items()) if count}
    path.write_text(json.dumps(tightened, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return sum(baseline.values()) - sum(tightened.values())


_CUT_BASELINE = "scripts/lint_baselines/agent_cuts.json"
_TEXT_CALLS = frozenset({"str", "dumps", "strip", "rstrip", "lstrip", "join", "repr", "hexdigest", "casefold", "lower"})


def _is_text(node: ast.AST) -> bool:
    if isinstance(node, (ast.JoinedStr, ast.Constant)):
        return True
    if isinstance(node, ast.Call):
        func = node.func
        name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else ""
        return name in _TEXT_CALLS
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _is_text(node.left) or _is_text(node.right)
    if isinstance(node, ast.BoolOp):
        return any(_is_text(value) for value in node.values)
    return False


def _unstated_cuts(tree: ast.AST) -> Iterator[int]:
    """Lines of X[:N] in a function that never takes len(X): the reader is not told what was left out."""

    scopes = [tree, *(node for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)))]
    seen: set[int] = set()
    for scope in reversed(scopes):
        nodes = list(_scope_nodes(scope)) if scope is not tree else list(ast.walk(tree))
        measured = {ast.dump(node.args[0]) for node in nodes
                    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "len"
                    and len(node.args) == 1}
        for node in nodes:
            if (not isinstance(node, ast.Subscript) or id(node) in seen or not isinstance(node.slice, ast.Slice)
                    or node.slice.upper is None or node.slice.step is not None
                    or not (node.slice.lower is None or (isinstance(node.slice.lower, ast.Constant)
                                                         and node.slice.lower.value == 0))
                    or (isinstance(node.slice.upper, ast.Constant) and not (isinstance(node.slice.upper.value, int)
                                                                            and node.slice.upper.value > 1))
                    or isinstance(node.slice.upper, ast.UnaryOp) or _is_text(node.value)):
                continue
            seen.add(id(node))
            if ast.dump(node.value) not in measured:
                yield node.lineno


def _cut_counts(root: Path) -> dict[str, list[int]]:
    counts = {}
    for path in sorted((root / "backend/workbench/agent").rglob("*.py")):
        if lines := sorted(_unstated_cuts(ast.parse(path.read_text(encoding="utf-8")))):
            counts[_relative(path, root)] = lines
    return counts


def agent_cuts_state_what_they_leave_out(root: Path) -> Iterator[Violation]:
    baseline_path = root / _CUT_BASELINE
    baseline = json.loads(baseline_path.read_text(encoding="utf-8")) if baseline_path.is_file() else {}
    counts = _cut_counts(root)
    for path, lines in counts.items():
        allowed = baseline.get(path, 0)
        if len(lines) > allowed:
            yield Violation("agent-cuts-state-omissions", path, lines[allowed],
                            f"{len(lines)} cuts that do not say what they leave out, baseline {allowed}: next to "
                            "X[:N] give len(X) - N as <field>_omitted (or 'N more') and name the tool that reads "
                            "them all; for text, cut it through str() or json.dumps()")
    stale = sorted(path for path, allowed in baseline.items() if len(counts.get(path, ())) < allowed)
    if stale:
        yield Violation("agent-cuts-state-omissions", _CUT_BASELINE, 1,
                        f"{len(stale)} files have fewer unstated cuts than the baseline (first: {stale[0]}); run "
                        "`python3 scripts/lint_rules.py --tighten-cut-baseline` to lower it")


def tighten_cut_baseline(root: Path = ROOT, *, create: bool = False) -> int:
    path = root / _CUT_BASELINE
    baseline = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    counts = _cut_counts(root)
    tightened = ({name: len(lines) for name, lines in counts.items()} if create else
                 {name: min(allowed, len(counts.get(name, ()))) for name, allowed in baseline.items()})
    tightened = {name: count for name, count in sorted(tightened.items()) if count}
    path.write_text(json.dumps(tightened, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return sum(baseline.values()) - sum(tightened.values())


_FAMILY_BASELINE = "scripts/lint_baselines/family_literals.json"
_FAMILY_SOURCES = ("backend/workbench/contracts/model/family.py", "backend/workbench/agent/completion.py")


def _declared_family_names(root: Path) -> frozenset[str]:
    names: set[str] = set()
    for relative in _FAMILY_SOURCES:
        path = root / relative
        if not path.is_file():
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.keyword) and node.arg == "family" and isinstance(node.value, ast.Constant):
                names.add(str(node.value.value))
            if (isinstance(node, ast.Assign) and any(isinstance(target, ast.Name) and target.id == "PLAYBOOKS"
                                                     for target in node.targets) and isinstance(node.value, ast.Dict)):
                for key, value in zip(node.value.keys, node.value.values):
                    names.update(item.value for item in ast.walk(ast.Tuple(elts=[key, value]))
                                 if isinstance(item, ast.Constant) and isinstance(item.value, str))
    return frozenset(name for name in names if name)


def _family_branches(tree: ast.AST, names: frozenset[str]) -> Iterator[int]:
    for node in ast.walk(tree):
        if not isinstance(node, ast.Compare):
            continue
        operands = [node.left, *node.comparators]
        if all(isinstance(operand, ast.Constant) for operand in operands):
            continue
        literals = [item for operand in operands
                    for item in (operand.elts if isinstance(operand, (ast.Set, ast.Tuple, ast.List)) else [operand])]
        if any(isinstance(item, ast.Constant) and item.value in names for item in literals):
            yield node.lineno


def _agent_and_workflow_sources(root: Path) -> Iterator[Path]:
    package = root / "backend/workbench"
    for pattern in ("agent/**/*.py", "contracts/workflow/**/*.py", "services/workflow_*.py", "services/workflow.py",
                    "services/workflow_runtime_parts/**/*.py", "services/extensions.py", "services/extension_runtime.py",
                    "services/operation_definitions.py", "services/operation_execution.py", "services/operation_schemas.py",
                    "services/operation_registry.py", "services/capability_contract.py", "repository/risk.py",
                    "repository/chains.py", "repository/notebooks.py", "repository/plans.py", "services/analysis_integrity.py",
                    "services/research_requirements.py", "services/model_evidence.py", "services/report_sources.py",
                    "services/network_capability.py", "postestimation/workflow_steps.py"):
        yield from sorted(package.glob(pattern))


def _family_counts(root: Path) -> dict[str, list[int]]:
    names = _declared_family_names(root)
    counts = {}
    for path in _agent_and_workflow_sources(root):
        if lines := sorted(_family_branches(ast.parse(path.read_text(encoding="utf-8")), names)):
            counts[_relative(path, root)] = lines
    return counts


def agent_code_does_not_branch_on_family_names(root: Path) -> Iterator[Violation]:
    baseline_path = root / _FAMILY_BASELINE
    baseline = json.loads(baseline_path.read_text(encoding="utf-8")) if baseline_path.is_file() else {}
    counts = _family_counts(root)
    for path, lines in counts.items():
        allowed = baseline.get(path, 0)
        if len(lines) > allowed:
            yield Violation("no-family-literal-branches", path, lines[allowed],
                            f"{len(lines)} comparisons with a model-family or playbook name, baseline {allowed}: "
                            "declare the property the branch needs on ModelFamilyContract (or the playbook "
                            "declaration) and read that property instead of the name")
    stale = sorted(path for path, allowed in baseline.items() if len(counts.get(path, ())) < allowed)
    if stale:
        yield Violation("no-family-literal-branches", _FAMILY_BASELINE, 1,
                        f"{len(stale)} files compare with fewer family names than the baseline (first: {stale[0]}); "
                        "run `python3 scripts/lint_rules.py --tighten-family-baseline` to lower it")


def tighten_family_baseline(root: Path = ROOT, *, create: bool = False) -> int:
    path = root / _FAMILY_BASELINE
    baseline = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    counts = _family_counts(root)
    tightened = ({name: len(lines) for name, lines in counts.items()} if create else
                 {name: min(allowed, len(counts.get(name, ()))) for name, allowed in baseline.items()})
    tightened = {name: count for name, count in sorted(tightened.items()) if count}
    path.write_text(json.dumps(tightened, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return sum(baseline.values()) - sum(tightened.values())


_REFUSAL_BASELINE = "scripts/lint_baselines/refusal_actions.json"
_REFUSAL_TYPES = frozenset({"ToolVisibleError", "OperationValidationError"})


def _text_only_refusals(tree: ast.AST) -> Iterator[int]:
    for node in ast.walk(tree):
        if (isinstance(node, ast.Raise) and isinstance(node.exc, ast.Call)
                and _dotted_name(node.exc.func).rpartition(".")[2] in _REFUSAL_TYPES):
            yield node.lineno


def _refusal_counts(root: Path) -> dict[str, list[int]]:
    counts = {}
    for path in _agent_and_workflow_sources(root):
        if lines := sorted(_text_only_refusals(ast.parse(path.read_text(encoding="utf-8")))):
            counts[_relative(path, root)] = lines
    return counts


def agent_refusals_offer_an_action(root: Path) -> Iterator[Violation]:
    baseline_path = root / _REFUSAL_BASELINE
    baseline = json.loads(baseline_path.read_text(encoding="utf-8")) if baseline_path.is_file() else {}
    counts = _refusal_counts(root)
    for path, lines in counts.items():
        allowed = baseline.get(path, 0)
        if len(lines) > allowed:
            yield Violation("refusals-offer-an-action", path, lines[allowed],
                            f"{len(lines)} refusals that state only a reason, baseline {allowed}: raise "
                            "workbench.refusals.refuse(ErrorType, message, ...) with the one next action the "
                            "server holds: corrected_arguments, corrected_changes, request_ref, next_call, choices with field, "
                            "or decide for a protection")
    stale = sorted(path for path, allowed in baseline.items() if len(counts.get(path, ())) < allowed)
    if stale:
        yield Violation("refusals-offer-an-action", _REFUSAL_BASELINE, 1,
                        f"{len(stale)} files have fewer text-only refusals than the baseline (first: {stale[0]}); run "
                        "`python3 scripts/lint_rules.py --tighten-refusal-baseline` to lower it")


def tighten_refusal_baseline(root: Path = ROOT, *, create: bool = False) -> int:
    path = root / _REFUSAL_BASELINE
    baseline = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    counts = _refusal_counts(root)
    tightened = ({name: len(lines) for name, lines in counts.items()} if create else
                 {name: min(allowed, len(counts.get(name, ()))) for name, allowed in baseline.items()})
    tightened = {name: count for name, count in sorted(tightened.items()) if count}
    path.write_text(json.dumps(tightened, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return sum(baseline.values()) - sum(tightened.values())


def _calls_of_rebound_imports(tree: ast.Module) -> Iterator[tuple[int, str]]:
    """Calls of a module-level import inside a function that also binds that name, so the call reaches the local."""

    imported = {alias.asname or alias.name.split(".")[0] for node in tree.body
                if isinstance(node, (ast.Import, ast.ImportFrom)) for alias in node.names}
    for function in ast.walk(tree):
        if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        nodes = list(_scope_nodes(function))
        arguments = function.args
        bound = {node.id for node in nodes if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store)}
        bound |= {argument.arg for argument in (*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs,
                                                 arguments.vararg, arguments.kwarg) if argument is not None}
        bound -= {name for node in nodes if isinstance(node, (ast.Global, ast.Nonlocal)) for name in node.names}
        for node in nodes:
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in imported & bound:
                yield node.lineno, node.func.id


def imported_names_are_not_rebound_where_called(root: Path) -> Iterator[Violation]:
    for path in sorted((root / "backend/workbench").rglob("*.py")):
        for line, name in _calls_of_rebound_imports(ast.parse(path.read_text(encoding="utf-8"))):
            yield Violation("import-rebound-before-call", _relative(path, root), line,
                            f"this function binds {name}, which the module imports, and calls {name}: the call "
                            f"reaches the local value; rename the local (for example {name}_value)")


_RESEARCH_MODULES = (
    "agent/p7_pack_adapters/*.py", "services/pack_adapters/*.py", "services/pack_registry.py", "research_*.py",
)


def duplicate_operation_bodies(root: Path) -> Iterator[Violation]:
    """Compare multi-statement implementations, leaving thin API wrappers alone."""
    base = root / "backend/workbench"
    patterns = ("data_operations/*.py", *_RESEARCH_MODULES,
                "agent/plan_preflight.py", "agent/plan_updates.py", "agent/operation_submissions.py", "agent/orchestration*.py",
                "agent/operation_records.py", "repository/operation_records.py", "mcp_server.py", "services/operation_catalog.py",
                "services/workflow_*.py", "contracts/workflow/*.py")
    seen = {}
    for path in sorted({path for pattern in patterns for path in base.glob(pattern)}):
        for fn in ast.walk(ast.parse(path.read_bytes())):
            if not isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) or fn.decorator_list:
                continue
            body = fn.body[1:] if ast.get_docstring(fn) is not None else fn.body
            if len(body) < 2 or not any(isinstance(s, (ast.Assign, ast.AnnAssign)) for s in body):
                continue
            key = tuple(ast.dump(s) for s in body)
            if key in seen:
                yield Violation("duplicate-operation-body", _relative(path, root), fn.lineno,
                                f"Share the implementation of {seen[key]} and {fn.name} behind their public wrappers")
            seen[key] = f"{_relative(path, root)}:{fn.name}"


def evaluation_imports_resolve(root: Path) -> Iterator[Violation]:
    """Check explicit module imports in offline drivers without loading the product or opening tapes."""
    symbols = {}
    for path in sorted((root / "scripts/agent_eval").glob("*.py")):
        for node in ast.parse(path.read_text(encoding="utf-8")).body:
            if not isinstance(node, ast.ImportFrom) or not (node.module or "").startswith("workbench."):
                continue
            owner = root.joinpath("backend", *node.module.split("."))
            if (owner / "__init__.py").is_file():
                continue
            module = owner.with_suffix(".py")
            if module not in symbols:
                symbols[module] = set()
                if module.is_file():
                    table = symtable.symtable(module.read_text(encoding="utf-8"), str(module), "exec")
                    symbols[module] = {s.get_name() for s in table.get_symbols() if s.is_local() or s.is_imported()}
            for alias in node.names:
                if alias.name != "*" and alias.name not in symbols[module]:
                    yield Violation("evaluation-imports", _relative(path, root), alias.lineno,
                                    f"restore {node.module}.{alias.name} for the evaluation driver before retiring it")


def adapter_imports_are_used(root: Path) -> Iterator[Violation]:
    """Keep public exports and reject unused implementation and private facade imports."""
    base = root / "backend/workbench"
    patterns = (*_RESEARCH_MODULES, "agent/completion*.py", "services/model_evidence.py", "services/report_sources.py",
                "agent/orchestration*.py", "agent/core_parts/finish.py", "data_operations/casts.py",
                "agent/operation_records.py", "repository/operation_records.py", "agent/plan_preflight.py", "mcp_server.py", "jsonl_store.py")
    for path in sorted(path for pattern in patterns for path in base.glob(pattern)):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        used = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}
        for export in tree.body:
            if isinstance(export, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "__all__" for t in export.targets):
                used.update(n.value for n in ast.walk(export.value) if isinstance(n, ast.Constant) and isinstance(n.value, str))
        for node in tree.body:
            if not isinstance(node, (ast.Import, ast.ImportFrom)) or getattr(node, "module", None) == "__future__":
                continue
            for alias in node.names:
                name = alias.asname or alias.name.split(".")[0]
                if path.name == "__init__.py" and (not name.startswith("_") or name == "__all__"):
                    continue
                if name != "*" and name not in used:
                    yield Violation("unused-adapter-import", _relative(path, root), alias.lineno,
                                    f"remove the unused import {name} or export it from the package facade")


_FROZEN_EVALUATION_FILES = {
    "scripts/agent_eval/tasks.py": "3fe9a27f0deee09b55dec0dfc5ac3cadcbdc93c65443a3451680d9942a12a1b1",
    "scripts/agent_eval/dgps.py": "2d9c3da2bd5dd25bbdb2003a4140009f1612922d5863806cc0fa31c0ee4937cb",
    "scripts/agent_eval/heldout.py": "d75733bc8a46854512f9a2523468caa0491047157e98daa3d1e5de5ab90a0425",
    "scripts/agent_eval/external.py": "e05502636d741f62b776bce690c410e925e252d31fbfac1ef40c068640e7ec88",
    "scripts/agent_eval/judge.py": "1905491037e102d577c4059934b6877006d689f22807e1c549557c7b9158846e",
    "scripts/agent_eval/runner.py": "6be4a757bac7f896a7fdda09ea56eecd8af3b81263fdeceb9b2f7e89fff29777",
    "scripts/agent_eval/retest_panels.py": "aece6dee99e29ab2e18cc2e6ea2882f140e5eecc93b39b7d87c07aaa91a4ffd4",
}


def frozen_evaluation_files_are_pinned(root: Path) -> Iterator[Violation]:
    for name, digest in _FROZEN_EVALUATION_FILES.items():
        path = root / name
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            yield Violation("frozen-evaluation-files", name, 1,
                            "frozen evaluation file changed: restore it; tasks, grading and retest panels change only "
                            "with the user's approval, recorded in decisions.md together with the new pin. To grade "
                            "differently, add a new driver that still reports the frozen grader's verdict separately")


_LIVE_ROUTE_MARKERS = ("nvidia_free", "nvidia-free-ledger", "NVIDIA_API_KEY", "QRJournal")


def _is_main_guard(node: ast.AST) -> bool:
    return (isinstance(node, ast.If) and isinstance(node.test, ast.Compare)
            and isinstance(node.test.left, ast.Name) and node.test.left.id == "__name__"
            and any(isinstance(item, ast.Constant) and item.value == "__main__" for item in node.test.comparators))


def _imports_round_registry(tree: ast.AST) -> bool:
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module and node.module.split(".")[-1] == "round_registry":
            return True
        if isinstance(node, ast.ImportFrom) and any(alias.name == "round_registry" for alias in node.names):
            return True
        if isinstance(node, ast.Import) and any(alias.name.split(".")[-1] == "round_registry" for alias in node.names):
            return True
    return False


def live_evaluation_entrypoints_register_their_rounds(root: Path) -> Iterator[Violation]:
    for path in sorted((root / "scripts").rglob("*.py")):
        source = path.read_text(encoding="utf-8")
        if path.name == "lint_rules.py" or not any(marker in source for marker in _LIVE_ROUTE_MARKERS):
            continue
        tree = ast.parse(source)
        if not any(_is_main_guard(node) for node in tree.body) or _imports_round_registry(tree):
            continue
        yield Violation("live-eval-registers-round", _relative(path, root), 1,
                        "a script that can start a live model round must register it first: call "
                        "agent_eval.round_registry.register with --reason, --compare-round and --panel (a fixed "
                        "retest panel) or --exploratory-reason, or run the panel through scripts/agent_eval_run.py")


_EVALUATION_TASK_ID = re.compile(r"(?i)\bqr ?data[ ._-]?\d{2,3}\b|\bQR ?\d{3}\b|\b[a-z_]+\.(?:open|specific|goal)\.r\d\b")
_EVALUATION_COLUMNS = frozenset({
    "ad_spend_index", "earnings_k", "employee_id", "income_k", "log_wage", "mother_educ", "near_college",
    "owns_home", "price_with_tax", "return_pct", "salary_k", "sales_index", "symptom_score", "tenure_years",
    "test_score", "weekly_hours",
})
_TS_STRING = re.compile(r"""(['"`])((?:(?!\1)[^\\\n])*)\1""")


def _python_code_strings(tree: ast.AST) -> Iterator[ast.Constant]:
    docstrings = {id(node.body[0].value) for node in ast.walk(tree)
                  if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
                  and node.body and isinstance(node.body[0], ast.Expr) and isinstance(node.body[0].value, ast.Constant)}
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings:
            yield node


def _names_an_evaluation_task(text: str) -> bool:
    return text in _EVALUATION_COLUMNS or bool(_EVALUATION_TASK_ID.search(text))


def product_code_names_no_evaluation_task(root: Path) -> Iterator[Violation]:
    message = ("product code names an evaluation task or one of its data columns: fix the general rule the task "
               "exposed (a declared property, a contract, a refusal) instead of the task; the origin may be named "
               "in a docstring")
    for path in sorted((root / "backend/workbench").rglob("*.py")):
        for node in _python_code_strings(ast.parse(path.read_text(encoding="utf-8"))):
            if _names_an_evaluation_task(node.value):
                yield Violation("no-evaluation-task-literals", _relative(path, root), node.lineno, message)
    frontend = root / "frontend/src"
    for path in sorted([*frontend.rglob("*.ts"), *frontend.rglob("*.tsx")]) if frontend.is_dir() else ():
        if ".test." in path.name or "__tests__" in path.parts:
            continue
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if any(_names_an_evaluation_task(match.group(2)) for match in _TS_STRING.finditer(line)):
                yield Violation("no-evaluation-task-literals", _relative(path, root), number, message)


_OWNED_LITERALS = {
    "initial-plan-facts/v1": ("backend/workbench/egress.py", "workbench.egress.INITIAL_PLAN_FACTS_PROTOCOL",
                              "workbench.agent.initial_plan_facts.facts_message"),
    "workbench.initial_plan_facts.v1": ("backend/workbench/egress.py", "workbench.egress.INITIAL_PLAN_FACTS_SCHEMA",
                                        "workbench.agent.initial_plan_facts.initial_plan_facts"),
}


def protocol_literals_have_one_owner(root: Path) -> Iterator[Violation]:
    for path in sorted([*(root / "backend/workbench").rglob("*.py"), *(root / "tests").rglob("*.py")]):
        relative = _relative(path, root)
        for node in _python_code_strings(ast.parse(path.read_text(encoding="utf-8"))):
            owner = _OWNED_LITERALS.get(node.value)
            if owner is None or relative == owner[0]:
                continue
            yield Violation("protocol-literals-have-one-owner", relative, node.lineno,
                            f"{node.value!r} is spelled only in {owner[0]}: import {owner[1]}, and build the "
                            f"message or fixture with {owner[2]} rather than writing its shape by hand")


_AGENTS_MD_SHA256 = "2c24e6692102f98c775027abb0d4d6b23cd2240a72388d4cde6b31d66a2b71e6"


def agents_md_is_pinned(root: Path) -> Iterator[Violation]:
    path = root / "AGENTS.md"
    if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != _AGENTS_MD_SHA256:
        yield Violation("agents-md-pinned", "AGENTS.md", 1,
                        "encode lessons as lint rules or tests; AGENTS.md changes require user approval "
                        "and an update to the pinned hash")


_LOOP_EVIDENCE = "docs/superpowers/evaluations/2026-11-21-v1.9.2-integration-loop.json"


def _paired_agent_measurements(row: dict) -> bool:
    requests = row.get("paired_requests")
    elapsed = row.get("paired_elapsed_seconds")
    correct = row.get("paired_correct")
    series = (requests, elapsed, correct)
    if all(isinstance(items, dict) for items in series):
        if requests.keys() != elapsed.keys() or requests.keys() != correct.keys():
            return False
        positions = [(requests[key], elapsed[key], correct[key]) for key in requests]
    elif all(isinstance(items, list) for items in series) and len(requests) == len(elapsed) == len(correct):
        positions = list(zip(requests, elapsed, correct))
    else:
        return False
    if len(positions) != row["ask_positions"]:
        return False
    change = 0
    for counts, times, outcomes in positions:
        if not all(isinstance(pair, list) and len(pair) == 2 for pair in (counts, times, outcomes)):
            return False
        if not all(type(value) is int and value >= 0 for value in counts):
            return False
        if not all(_observed_number(value) for value in times):
            return False
        if not all(type(value) is bool for value in outcomes):
            return False
        change += int(outcomes[1]) - int(outcomes[0])
    delta = row.get("accuracy_delta")
    return (type(delta) in (int, float) and -1 <= delta <= 1
            and math.isclose(delta, change / len(positions), rel_tol=0, abs_tol=1e-12))


def _observed_number(value) -> bool:
    return type(value) in (int, float) and value >= 0 and (type(value) is int or math.isfinite(value))


def _observed_counter(value) -> bool:
    if isinstance(value, dict):
        return (value.get("status") == "pass" and _observed_number(value.get("baseline_median"))
                and _observed_number(value.get("candidate_median")))
    return _observed_number(value)


def _observed_resource_inputs(row: dict) -> bool:
    intervals = row.get("bootstrap_ci")
    if not isinstance(intervals, dict):
        return False
    for name in ("seconds", "rss_bytes", "run_bytes"):
        ci = intervals.get(name)
        if not (isinstance(ci, list) and len(ci) == 2 and all(map(_observed_number, ci)) and ci[0] <= ci[1]):
            return False
    digest = row.get("input_sha256")
    return (row.get("quiet_host") is True and _observed_number(row.get("swap"))
            and bool(row.get("engine") and row.get("build"))
            and isinstance(digest, str) and len(digest) == 64 and all(c in "0123456789abcdef" for c in digest)
            and all(_observed_counter(row.get(key)) for key in ("allocation_peak", "written_bytes")))


def loop_evidence_errors(data: dict) -> Iterator[str]:
    """A pending result stays pending until its stage-specific evidence is available."""
    for stage in ("recovery", "replay", "agent", "resources", "coordination"):
        row = data.get(stage)
        if not isinstance(row, dict):
            yield f"{stage}: missing evidence or pending reason"
            continue
        if row.get("status") == "pending" and row.get("reason"):
            continue
        if row.get("status") != "verified" or not row.get("evidence"):
            yield f"{stage}: expected verified evidence or an explicit pending reason"
            continue
        try:
            if stage == "recovery":
                valid = (set(row["interruptions"]) == {"before_send", "after_send", "after_receipt"}
                         and type(row["duplicate_completed_requests"]) is int
                         and row["duplicate_completed_requests"] == 0
                         and row["unknown_accounted"] is True and row["unknown_stops_admission"] is True)
            elif stage == "replay":
                valid = (bool(row["replay_command"] and row["first_divergence"] and row["state_digest"])
                         and row["seconds_to_reproduce"] >= 0 and row["real_calls_for_fix"] >= 0)
            elif stage == "agent":
                valid = (row["measurement"] == "paired_live" and row["ask_positions"] == 5
                         and row["median_preplan_requests"] <= 2 and row["early_completions"] == 0
                         and row["approval_errors"] == 0 and row["accuracy_delta"] >= 0
                         and _paired_agent_measurements(row))
            elif stage == "resources":
                valid = (row["baseline_samples"] >= 5 and row["alternating_pairs"] >= 5
                         and 0 <= row["noise_ratio"] < 0.05
                         and all(0 <= row[key] <= 1.05 for key in ("elapsed_ratio", "rss_ratio", "run_bytes_ratio"))
                         and _observed_resource_inputs(row) and type(row["undecided_reruns"]) is int
                         and row["undecided_reruns"] >= 0)
            else:
                valid = all(row.get(key) for key in ("owner", "next_check", "affected_tasks", "authorization"))
                valid = valid and all(row[key] >= 0 for key in ("code_wait_s", "host_wait_s", "decision_wait_s"))
        except (KeyError, TypeError, ValueError):
            valid = False
        if not valid:
            yield f"{stage}: claim does not satisfy the release objective"


def loop_evidence_is_supported(root: Path) -> Iterator[Violation]:
    try:
        record = json.loads((root / _LOOP_EVIDENCE).read_text(encoding="utf-8"))
        errors = list(loop_evidence_errors(record)) if isinstance(record, dict) else ["expected an object"]
    except (OSError, ValueError) as exc:
        errors = [str(exc)]
    for error in errors:
        yield Violation("v192-loop-evidence", _LOOP_EVIDENCE, 1, error)


def compaction_guards_precede_mutation(root: Path) -> Iterator[Violation]:
    relative = "scripts/agent_eval/compact_rounds.py"
    tree = ast.parse((root / relative).read_text(encoding="utf-8"))
    functions = {node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)}
    for function in functions.values():
        for node in ast.walk(function):
            for field in ("body", "orelse", "finalbody"):
                guarded = False
                block = getattr(node, field, None)
                if not isinstance(block, list):
                    continue
                for statement in block:
                    if isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Call):
                        if ast.unparse(statement.value.func) == "require_staging_space":
                            guarded = True
                    if isinstance(statement, ast.With) and any(
                        isinstance(item.context_expr, ast.Call)
                        and ast.unparse(item.context_expr.func) == "tempfile.TemporaryDirectory"
                        for item in statement.items
                    ) and not guarded:
                        yield Violation("compaction-write-ahead", relative, statement.lineno,
                                        "reserve staging space before creating the temporary directory")
    for owner, operation in (("replace_verified", "os.replace"), ("compact_tape", "path.unlink")):
        body = functions[owner].body if owner in functions else []
        journalled = False
        found = False
        for statement in body:
            for call in ast.walk(statement):
                if isinstance(call, ast.Call) and ast.unparse(call.func) == operation:
                    found = True
                    if not journalled:
                        yield Violation("compaction-write-ahead", relative, call.lineno,
                                        "persist verified_before_replace before changing the original")
            if isinstance(statement, ast.Expr) and isinstance(statement.value, ast.Call):
                call = statement.value
                if ast.unparse(call.func) == "note" and any(
                    arg.arg == "status" and isinstance(arg.value, ast.Constant)
                    and arg.value.value == "verified_before_replace" for arg in call.keywords
                ):
                    journalled = True
        if not found:
            yield Violation("compaction-write-ahead", relative, 1,
                            f"review the verified mutation boundary for {owner}")


def agent_code_ignores_evaluation_positions(root: Path) -> Iterator[Violation]:
    """A named benchmark position belongs in evaluation evidence, never a live decision."""
    position = re.compile(r"\b(?:qrdata[.:-]\d+|[a-z][\w-]*\.(?:goal|open|specific)\.r\d+)\b", re.I)
    for package in ("agent", "analysis_loop", "orchestrator"):
        for path in (root / "backend/workbench" / package).rglob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            docstrings = {
                node.body[0].value for node in ast.walk(tree)
                if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef))
                and node.body and isinstance(node.body[0], ast.Expr)
            }
            for node in ast.walk(tree):
                if (isinstance(node, ast.Constant) and node not in docstrings
                        and isinstance(node.value, str) and position.search(node.value)):
                    yield Violation("agent-evaluation-position", _relative(path, root), node.lineno,
                                    "Use the scientific task and available evidence; keep benchmark IDs in evaluation code.")


def bounded_discovery_tools(root: Path) -> Iterator[Violation]:
    """Count the static tool IDs across overlapping starter sets without importing the backend."""
    name = "backend/workbench/agent/progressive.py"
    path = root / name
    if not path.is_file():
        return
    tools = set()
    for statement in ast.parse(path.read_text(encoding="utf-8")).body:
        if not isinstance(statement, ast.Assign) or not any(
                isinstance(t, ast.Name) and t.id in {"_REQUIRED", "_FOLLOW_UP", "STARTER"} for t in statement.targets):
            continue
        for item in ast.walk(statement.value):
            if isinstance(item, ast.Constant) and isinstance(item.value, str):
                tools.add(item.value)
            elif isinstance(item, ast.Name) and item.id == "DETAIL_TOOL":
                tools.add("inspect_request_details")
        if len(tools) > 12:
            yield Violation("bounded-discovery-tools", name, statement.lineno,
                            "Keep at most 12 starter tools. Defer additional tools through inspect_request_details "
                            "and check the serialized opening request in test_progressive_disclosure.py.")
            return


def _handoff_ledgers(root: Path) -> list[Path]:
    return sorted((root / "docs/superpowers/handoffs").glob("*-tasks.json"))


def handoff_task_ids(root: Path) -> Iterator[Violation]:
    for path in _handoff_ledgers(root):
        for task in json.loads(path.read_bytes())["tasks"]:
            name = task.get("id")
            if not isinstance(name, str) or not re.fullmatch(r"[A-Z]\d+", name):
                yield Violation("handoff-task-id", _relative(path, root), 1,
                                f"Replace {name!r} before freezing the ledger. Use one uppercase letter "
                                "and digits, e.g. A27, so handoff_check recognizes the commit subject.")


def _project_path(root: Path, value: object) -> Path | None:
    if not isinstance(value, str) or not value or value.startswith("~") or PureWindowsPath(value).anchor:
        return None
    relative = Path(value)
    if ".." in relative.parts or "\\" in value:
        return None
    try:
        target = (root / relative).resolve()
    except (OSError, RuntimeError, ValueError):
        return None
    return target if target.is_relative_to(root) else None


def project_handoff_paths(root: Path) -> Iterator[Violation]:
    """Check declared locations without requiring peer worktrees to exist on this machine."""
    root = root.resolve()
    for ledger in _handoff_ledgers(root):
        name = _relative(ledger, root)
        if ledger.is_symlink():
            yield Violation("project-handoff-paths", name, 1, "Keep the task ledger itself in the repository.")
            continue
        data = json.loads(ledger.read_bytes())
        if "worktree" in data:
            target = _project_path(root, data["worktree"])
            if target is None or root / ".worktrees" not in target.parents or target != root / data["worktree"]:
                yield Violation("project-handoff-paths", name, 1,
                                "Declare worktree as .worktrees/<name> relative to the primary checkout.")
        paths = {key: data[key] for key in ("readme", "contract_lock", "reference_handoff") if key in data}
        resources = data.get("handoff_resources", {})
        if isinstance(resources, dict):
            paths.update({f"handoff_resources.{key}": value for key, value in resources.items()})
        else:
            yield Violation("project-handoff-paths", name, 1, "Map handoff_resources to repository-relative files.")
        for field, value in paths.items():
            path = _project_path(root, value)
            if path is None or not path.is_file():
                yield Violation("project-handoff-paths", name, 1,
                                f"Use a repository-relative path to an existing project file for {field}.")


RULES: tuple[Rule, ...] = (
    Rule("scientific-files", "2026-12-13: keep Python scientific dependency growth bounded during migration",
         scientific_files_only_decrease),
    Rule("project-handoff-paths",
         "2026-12-16: a learning handoff depended on one agent's private worktree and check script",
         project_handoff_paths),
    Rule("handoff-task-id", "2026-12-12: double-letter task names failed handoff checks after registration",
         handoff_task_ids),
    Rule("bounded-discovery-tools",
         "2026-12-12: sending all 35 tool declarations before the first read consumed over 54 KB",
         bounded_discovery_tools),
    Rule("duplicate-operation-body", "Single and batch data casts independently computed the same execution identity",
         duplicate_operation_bodies),
    Rule("evaluation-imports", "A native journal migration removed the proposal readers still used by offline replay",
         evaluation_imports_resolve),
    Rule("unused-adapter-import",
         "2026-12-12: splitting pack adapters copied the same result contracts into unrelated execution modules",
         adapter_imports_are_used),
    Rule("agent-cuts-state-omissions",
         "2026-12-10 interface audit: 121 cuts in Agent-visible output said nothing about what they left out; "
         "QRData 171 read a 60-column list as the whole table and said r_heel_pain did not exist",
         agent_cuts_state_what_they_leave_out),
    Rule("no-family-literal-branches",
         "2026-12-18 audit: AGENTS.md section 3 forbade branching on model-family names in shared code, yet the "
         "Agent compared result families with names such as 'logit' and 'iv_2sls' 69 times in 25 files, 21 of them added in v1.9.2",
         agent_code_does_not_branch_on_family_names),
    Rule("refusals-offer-an-action",
         "v1.9.2 refusal inventory (2026-12-16): 15 of 1891 recorded refusals carried a request the Agent could "
         "resend; the rest stated a reason in prose and the Agent rebuilt the call by guessing",
         agent_refusals_offer_an_action),
    Rule("import-rebound-before-call",
         "2026-12-10 R4 merge: confirmed_fit_preview bound head to the conversation head run and then called "
         "bounds.head, so every confirmed refit receipt raised TypeError",
         imported_names_are_not_rebound_where_called),
    Rule("agent-evaluation-position",
         "2026-12-02: fixes after same-position replays must also apply to unseen scientific tasks",
         agent_code_ignores_evaluation_positions),
    Rule("compaction-write-ahead", "2026-11-22 disk recovery: evidence was replaced before journalling",
         compaction_guards_precede_mutation),
    Rule("v192-loop-evidence", "v1.9.2 user-approved recovery, replay, latency, measurement and coordination objectives",
         loop_evidence_is_supported),
    Rule("ols-fit-through-omission",
         "QRData 355 (6af0a0da round): a constant column was reported as an effect of 0.00 with standard error 0",
         ols_fits_go_through_the_omission_path),
    Rule("ols-call-dataset-snapshot",
         "v1.9.1 memory scan: the Agent's post-estimation refit and the auto-to-OLS fallback hashed every cell; "
         "1M rows with 30 unused columns added 1.6 GB and 31 s",
         ols_calls_pass_a_dataset_snapshot),
    Rule("gitignore-node-modules-symlink",
         "v1.6.5: node_modules/ in .gitignore missed the worktree symlinks and one merge broke every worktree",
         gitignore_names_node_modules_without_a_trailing_slash),
    Rule("provider-report-stream", "provider and replay summaries retained complete tapes while parsing",
         provider_reports_stream),
    Rule("jsonl-split-at-newline",
         "v1.9.1 agent pipeline (2026-11-03): one U+2028 in a message made a whole session log unreadable; "
         "21 more readers had the same split",
         jsonl_is_split_at_newlines_only),
    Rule("analysis-sample-row-set-derived",
         "v1.9.1 native-io merge (2026-11-06): development-build OLS results stored no analysis_sample.row_set "
         "(restored 2026-11-09 for v1.9.0 bytes); a direct reader gets nothing from those results",
         analysis_sample_row_set_is_derived),
    Rule("linearmodels-formula-fallback-only",
         "v1.9.1 footprint gate (2026-11-09): every PanelOLS/IV2SLS formula fit left formulaic's copy of the "
         "data in reference cycles (about 300 MiB for the 1M-row DID event study)",
         linearmodels_fits_skip_formulaic_when_they_can),
    Rule("restricted-imports",
         "2026-11-17: cross-layer imports, one table entry per boundary (RESTRICTED_IMPORTS), each with its origin",
         imports_respect_layer_boundaries),
    Rule("agent-context-run-file-owner",
         "v1.9.1 C4 structural audit found context tools opening run indexes and data profiles directly",
         agent_context_run_files_use_the_compiler),
    Rule("monkeypatch-stub-signature",
         "9516c643 changed native_math._pair_ranks(matrix, ...) to (a, b, ...); the stale statistics stub raised TypeError",
         monkeypatch_stub_signatures_match),
    Rule("private-cross-package-imports",
         "2026-11-17 structure audit: http imported repository.run_repository._read_manifest across packages",
         private_cross_package_imports_stay_in_baseline),
    Rule("replay-input-retention", "2026-12-11: closed replay tasks retained duplicate uploads below 5 MiB",
         replay_input_retention),
    Rule("sample-buffer-retention", "2026-12-11: influence checks made Python objects for every sample cell",
         sample_buffer_retention),
    Rule("perf-project-retention-owner",
         "v1.9.1 storage review: interactive million-row budgets kept a full timestamped project per invocation, "
         "and offline Agent A/B replay retained a separate full project per observation",
         performance_projects_use_retention_owner),
    Rule("agents-md-pinned",
         "2026-11-17 user instruction: encode lessons as executable checks, with explicit approval for AGENTS.md changes",
         agents_md_is_pinned),
    Rule("frozen-evaluation-files",
         "v1.9.2 (2026-12-03): a new driver graded two correct answers as incomplete_delivery, so no live result "
         "could be compared with v1.9.1; the six frozen files had no executable pin",
         frozen_evaluation_files_are_pinned),
    Rule("live-eval-registers-round",
         "v1.9.2 (2026-11-20 to 12-03): ten live rounds through four new drivers, none in ROUND_REGISTRY, "
         "on three questions",
         live_evaluation_entrypoints_register_their_rounds),
    Rule("no-evaluation-task-literals",
         "v1.9.2 (2026-12-04 review): the questions re-run live were the ones fixes were written against; product "
         "logic must not key on an evaluation task",
         product_code_names_no_evaluation_task),
    Rule("protocol-literals-have-one-owner",
         "v1.9.2 (2026-12-16, ef9c78851): the head reader and its test fixture both hand-wrote the facts message "
         "under a key the writer never used, so the defect passed every test for a release",
         protocol_literals_have_one_owner),
    Rule("no-comments",
         "2026-12-03 user decision: code explains itself through names and tests; comments are forbidden "
         "(existing ones are a baseline that only shrinks)",
         code_has_no_explanatory_comments),
)


def run(root: Path = ROOT) -> list[Violation]:
    return [violation for rule in RULES for violation in rule.check(root)]


def unattributed_lane_commits(root: Path, base: str, tip: str) -> list[str]:
    """Read the actual Git trailers on the commits proposed for fast-forward."""
    refs = [subprocess.check_output(
        ["git", "rev-parse", "--verify", "--end-of-options", ref + "^{commit}"],
        cwd=root, text=True,
    ).strip() for ref in (base, tip)]
    subprocess.run(["git", "merge-base", "--is-ancestor", *refs], cwd=root, check=True)
    records = subprocess.check_output(
        ["git", "log", "--format=%H%x09%(trailers:key=Co-Authored-By,valueonly,separator=%x20)",
         "..".join(refs)], cwd=root, text=True,
    )
    missing = []
    for line in records.splitlines():
        sha, _, trailer = line.partition("\t")
        if sha and not trailer.strip():
            missing.append(sha)
    return missing


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lane-range", nargs=2, metavar=("BASE", "TIP"),
                        help="check the handoff co-authorship trailers before a lane fast-forward")
    parser.add_argument("--tighten-comment-baseline", action="store_true")
    parser.add_argument("--tighten-cut-baseline", action="store_true")
    parser.add_argument("--tighten-refusal-baseline", action="store_true")
    parser.add_argument("--tighten-family-baseline", action="store_true")
    args = parser.parse_args()
    if args.lane_range:
        try:
            missing = unattributed_lane_commits(ROOT, *args.lane_range)
        except subprocess.CalledProcessError:
            parser.error("BASE and TIP must identify commits that allow a fast-forward")
        for sha in missing:
            print(f"{sha}: missing Co-Authored-By trailer")
        print(f"{len(missing)} incoming commit(s) missing a co-author trailer")
        sys.exit(bool(missing))
    if args.tighten_comment_baseline:
        print(f"comment baseline lowered by {tighten_comment_baseline()}")
        sys.exit(0)
    if args.tighten_refusal_baseline:
        print(f"refusal baseline lowered by {tighten_refusal_baseline()}")
        sys.exit(0)
    if args.tighten_family_baseline:
        print(f"family baseline lowered by {tighten_family_baseline()}")
        sys.exit(0)
    if args.tighten_cut_baseline:
        print(f"cut baseline lowered by {tighten_cut_baseline()}")
        sys.exit(0)
    found = run()
    for violation in found:
        print(violation)
    print(f"{len(RULES)} rules, {len(found)} violations")
    sys.exit(1 if found else 0)

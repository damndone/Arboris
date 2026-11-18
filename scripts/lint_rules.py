"""Project lint rules: one per defect that a syntactic pattern can catch again.

Each rule names the defect it came from. A defect that no syntactic pattern can
catch gets a regression test instead. Run: `.venv/bin/python scripts/lint_rules.py`;
`tests/test_lint_rules.py` runs the same rules in the suite.
"""

from __future__ import annotations

import ast
import sys
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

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


def _imported_modules(tree: ast.AST, module: str, is_package: bool) -> Iterator[tuple[int, str]]:
    package = module if is_package else module.rpartition(".")[0]
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node.lineno, alias.name
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = package.split(".")
                base = base[:len(base) - (node.level - 1)]
                source = ".".join(base + ([node.module] if node.module else []))
            else:
                source = node.module or ""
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


RULES: tuple[Rule, ...] = (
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
)


def run(root: Path = ROOT) -> list[Violation]:
    return [violation for rule in RULES for violation in rule.check(root)]


if __name__ == "__main__":
    found = run()
    for violation in found:
        print(violation)
    print(f"{len(RULES)} rules, {len(found)} violations")
    sys.exit(1 if found else 0)

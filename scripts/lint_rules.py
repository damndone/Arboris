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
)


def run(root: Path = ROOT) -> list[Violation]:
    return [violation for rule in RULES for violation in rule.check(root)]


if __name__ == "__main__":
    found = run()
    for violation in found:
        print(violation)
    print(f"{len(RULES)} rules, {len(found)} violations")
    sys.exit(1 if found else 0)

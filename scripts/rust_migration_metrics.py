"""Report the Rust roadmap's source and dispatch measures for this checkout."""
from __future__ import annotations

import argparse
import ast
from collections import Counter
import json
from pathlib import Path
import subprocess
import sys
import tomllib

from perf_v192_profile_inventory import python_imports
from source_comments import language_of, source_files


ROOT = Path(__file__).resolve().parents[1]
SCIENCE = frozenset("numpy pandas scipy statsmodels linearmodels arch sklearn pyreadstat".split())


def scientific_imports(paths):
    """Count a file once even if it imports several libraries or imports inside functions."""
    for path in paths:
        source = path.read_bytes()
        tree = ast.parse(source, filename=str(path))
        packages = set(python_imports(tree))
        if b"import_module" in source or b"__import__" in source:
            loaders = {"__import__", "import_module"}
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and node.module == "importlib":
                    loaders.update(a.asname or a.name for a in node.names if a.name == "import_module")
            for node in ast.walk(tree):
                if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in loaders
                        and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)):
                    packages.add(node.args[0].value.split(".")[0])
        if used := packages & SCIENCE:
            yield path, used


def backend_files(root, paths):
    return [p for p in paths if p.suffix == ".py" and p.is_relative_to(root / "backend")]


def engine_coverage():
    """Check unpinned dispatch separately from conditional and full family registrations."""
    import pandas as pd
    from workbench.contracts.model.family import MODEL_FAMILY_CONTRACTS
    from workbench.engine.context import DataHandle, ModelingContext
    from workbench.estimation_engine.versions import v2_fit_for
    from workbench.estimation_v2 import FITTERS, FITTER_RESOLVERS

    families = set(MODEL_FAMILY_CONTRACTS)
    sample = DataHandle.of(pd.DataFrame({"y": [1, 2, 1], "x": [0, 1, 2]}),
                           artifact_id="dispatch", provenance=())
    defaults = []
    for family in sorted(families):
        ctx = ModelingContext(sample, "y", ["x"], requested_model_type=family)
        if v2_fit_for(family, ctx) is not None:
            defaults.append(family)
    return {"family_contracts": len(families), "fully_registered_v2": sorted(families & FITTERS.keys()),
            "conditional_v2": sorted(families & FITTER_RESOLVERS.keys()),
            "unpinned_dispatch_v2": defaults, "unpinned_share": len(defaults) / len(families)}


def report(base):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=ROOT, text=True).strip()

    base = git("rev-parse", "--verify", "--end-of-options", base + "^{commit}")
    old = set(git("ls-tree", "-r", "-z", "--name-only", base, "--", "backend").split("\0"))
    paths = list(source_files(ROOT))
    backend = backend_files(ROOT, paths)
    used = dict(scientific_imports(backend))
    added = {p for p in backend if p.relative_to(ROOT).as_posix() not in old}
    lines = Counter(python=sum(len(p.read_bytes().splitlines()) for p in backend))
    for path in paths:
        if path.is_relative_to(ROOT / "native") and not path.stem.endswith("tests"):
            if (language := language_of(path)) in {"rust", "cpp"}:
                lines[language] += len(path.read_bytes().splitlines())
    package = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    return {
        "head": git("rev-parse", "HEAD"), "base": base, "dirty": bool(git("status", "--porcelain")),
        "backend_files": len(backend), "lines": dict(lines), "scientific_files": len(used),
        "by_library": Counter(name for names in used.values() for name in names),
        "added_backend_modules": sorted(str(p.relative_to(ROOT)) for p in added),
        "added_scientific_modules_to_review": sorted(str(p.relative_to(ROOT)) for p in added & used.keys()),
        "python_host": {"entry": package["scripts"]["workbench"], "requires": package["requires-python"]},
        "dispatch": engine_coverage(),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True, help="Earlier release tag or SHA used to identify new files")
    sys.path.insert(0, str(ROOT / "backend"))
    print(json.dumps(report(parser.parse_args().base), indent=2, sort_keys=True))

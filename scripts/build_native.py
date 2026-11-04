#!/usr/bin/env python3
"""Build every native module (each native/<module>/build.py, default output under local/).

A worktree, a merge or a release needs this once: without a build the product runs the Python
reference, which is correct but slower, and the native tests skip. `--check` builds nothing and
reports each module whose build is missing or whose sources changed since it was built.

    .venv/bin/python scripts/build_native.py
    .venv/bin/python scripts/build_native.py --check
"""
from __future__ import annotations

import argparse
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))
from workbench.native_build import NativeBuildError, default_output, verify_build


def modules() -> list[Path]:
    return sorted(path.parent for path in (ROOT / "native").glob("*/build.py"))


def output_directory(module: Path) -> Path | None:
    """Use the same output declaration as the module's builder."""
    return default_output(module)


def status(module: Path) -> str:
    out = output_directory(module)
    if out is None or not out.is_dir() or not any(out.iterdir()):
        return "missing"
    try:
        verify_build(module, out, check_toolchain=True)
    except (NativeBuildError, OSError) as error:
        return f"invalid: {error}"
    return "current"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    failures = 0
    for module in modules():
        if args.check:
            state = status(module)
            failures += state != "current"
            print(f"{module.name:20s} {state}")
            continue
        started = time.monotonic()
        result = subprocess.run([sys.executable, str(module / "build.py")], cwd=ROOT, capture_output=True, text=True)
        state = status(module) if result.returncode == 0 else "build command failed"
        outcome = "built and verified" if state == "current" else "FAILED"
        failures += state != "current"
        print(f"{module.name:20s} {outcome} in {time.monotonic() - started:.1f} s", flush=True)
        if result.returncode:
            print(result.stderr[-1500:], file=sys.stderr)
        elif state != "current":
            print(state, file=sys.stderr)
    return int(bool(failures))


if __name__ == "__main__":
    raise SystemExit(main())

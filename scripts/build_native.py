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
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]


def modules() -> list[Path]:
    return sorted(path.parent for path in (ROOT / "native").glob("*/build.py"))


def output_directory(module: Path) -> Path | None:
    """The build's default --output-dir, read from its argument parser declaration."""
    text = (module / "build.py").read_text()
    marker = "local/"
    for line in text.splitlines():
        if "--output-dir" in line and marker in line:
            start = line.index(marker)
            end = min(position for position in (line.find(quote, start) for quote in ("'", '"', ")")) if position > 0)
            return ROOT / line[start:end]
    return None


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def status(module: Path) -> str:
    out = output_directory(module)
    if out is None or not out.is_dir() or not any(out.iterdir()):
        return "missing"
    manifest = out / "build-manifest.json"
    if not manifest.is_file():
        return "built (no source manifest to compare)"
    recorded = json.loads(manifest.read_text()).get("sources")
    if not isinstance(recorded, dict):
        return "built (no source manifest to compare)"
    for name, value in recorded.items():
        source = module / name if (module / name).exists() else ROOT / name
        if not source.is_file() or digest(source) != value:
            return f"stale: {name} changed since the build"
    return "current"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    failures = 0
    for module in modules():
        if args.check:
            state = status(module)
            failures += state == "missing" or state.startswith("stale")
            print(f"{module.name:20s} {state}")
            continue
        started = time.monotonic()
        result = subprocess.run([sys.executable, str(module / "build.py")], cwd=ROOT, capture_output=True, text=True)
        outcome = "built" if result.returncode == 0 else "FAILED"
        failures += result.returncode != 0
        print(f"{module.name:20s} {outcome} in {time.monotonic() - started:.1f} s", flush=True)
        if result.returncode:
            print(result.stderr[-1500:], file=sys.stderr)
    return int(bool(failures))


if __name__ == "__main__":
    raise SystemExit(main())

"""Every direct Rust dependency under native/ must be on the user-approved list.

The user approves each crate separately (v1.9.2 objective, decision 9). The approved list is
``docs/superpowers/handoffs/2026-11-20-v1.9.2-approved-crates.json``; only the user or Claude edits it.
A crate in [dependencies], [dev-dependencies] or [build-dependencies] of any native/*/Cargo.toml
that is not listed fails this check. To use a new crate: stop, ask the user, and wait until it is listed.

    .venv/bin/python scripts/check_native_dependencies.py
"""

from __future__ import annotations

import json
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APPROVED = Path("docs/superpowers/handoffs/2026-11-20-v1.9.2-approved-crates.json")
SECTIONS = ("dependencies", "dev-dependencies", "build-dependencies")


def direct_dependencies(manifest: Path) -> set[str]:
    data = tomllib.loads(manifest.read_text(encoding="utf-8"))
    names = {name for section in SECTIONS for name in data.get(section, {})}
    for target in data.get("target", {}).values():
        names |= {name for section in SECTIONS for name in target.get(section, {})}
    return names


def problems(root: Path = ROOT) -> list[str]:
    approved = set(json.loads((root / APPROVED).read_text(encoding="utf-8"))["approved"])
    found = []
    for manifest in sorted((root / "native").glob("*/Cargo.toml")):
        for name in sorted(direct_dependencies(manifest) - approved):
            found.append(f"{manifest.relative_to(root)}: crate '{name}' is not approved; ask the user, "
                         f"then it must be added to {APPROVED} before use")
    return found


def main() -> int:
    found = problems()
    for line in found:
        print(f"FAIL {line}")
    print(f"{len(found)} unapproved crate(s)")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())

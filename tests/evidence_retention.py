"""Bounded retention for evidence that tests keep in the ignored local/ tree.

A test that keeps evidence asks for ``run_dir(category)`` and writes under
``local/test-evidence/<category>/<run>``, one run directory per pytest session.
At the end of the session (tests/conftest.py) every category the session used
keeps its ``KEEP`` newest runs. A run is never removed when it is marked:

* ``.failed`` -- a test that wrote into it failed (attributed per test);
* ``.keep``   -- the session ran with ``WORKBENCH_KEEP_EVIDENCE=1``.

* its stamp names another process that is still running -- a concurrent
  session (one shard of a sharded suite) is still writing into it.

``WORKBENCH_TEST_EVIDENCE_BATCH`` puts new evidence in separate categories
under the same root, with the same retention rules, without touching earlier batches.

Only directories whose names are run stamps, directly inside a category of
``local/test-evidence``, are ever removed; symlinks, other names and anything
outside that root are left alone. This is the one bounded exception to the
user's rule that nothing is deleted automatically (2026-10-07, "keep the last
3 of each kind, always keep the failed one"), mirroring pytest's
``tmp_path_retention_count = 3``.
"""

from __future__ import annotations

import os
import re
import shutil
from contextlib import suppress
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
KEEP = 3
_RUN_NAME = re.compile(r"^\d{8}T\d{6}-\d+$")


def _stamp() -> str:
    return f"{datetime.now():%Y%m%dT%H%M%S}-{os.getpid()}"


def _process_alive(pid: int) -> bool:
    """Whether a process with this id runs now; one we may not signal still runs."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _written_by_another_live_session(name: str) -> bool:
    pid = int(name.rsplit("-", 1)[1])
    return pid != os.getpid() and _process_alive(pid)


def _current_test() -> str | None:
    value = os.environ.get("PYTEST_CURRENT_TEST")
    return value.rsplit(" (", 1)[0] if value else None


class EvidenceStore:
    def __init__(self, root: Path, *, stamp: str | None = None, batch: str = "") -> None:
        if batch and not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", batch):
            raise ValueError(f"invalid evidence batch {batch!r}")
        self.root = Path(root)
        self.stamp = stamp or _stamp()
        self.batch = batch
        target = os.environ.get("WORKBENCH_PRESERVE_EVIDENCE_ROOT")
        self.preserve = bool(target) and self.root.resolve() == Path(target) / "test-evidence"
        self._writers: dict[str, set[str]] = {}

    def _directory(self, category: str) -> Path:
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", category):
            raise ValueError(f"invalid evidence category {category!r}")
        return self.root / (f"{category}.{self.batch}" if self.batch else category)

    def run_dir(self, category: str) -> Path:
        """This session's evidence directory for a category, created on first use."""

        path = self._directory(category) / self.stamp
        if path.parent.is_symlink() or path.is_symlink():
            raise ValueError("Use the checkout's own evidence directories")
        if not path.is_dir():
            path.mkdir(parents=True, mode=0o700, exist_ok=True)
            path.chmod(0o700)
            if self.preserve or os.environ.get("WORKBENCH_KEEP_EVIDENCE") == "1":
                (path / ".keep").write_text("WORKBENCH_PRESERVE_EVIDENCE_ROOT\n" if self.preserve
                                            else "WORKBENCH_KEEP_EVIDENCE=1\n")
        test = _current_test()
        writers = self._writers.setdefault(category, set())
        if test:
            writers.add(test)
        return path

    def mark_failed(self, category: str, test: str) -> None:
        path = self._directory(category) / self.stamp
        if path.is_dir():
            with (path / ".failed").open("a", encoding="utf-8") as handle:
                handle.write(test + "\n")

    def test_failed(self, test: str) -> None:
        """Mark every category this test wrote evidence into."""

        for category, writers in self._writers.items():
            if test in writers:
                self.mark_failed(category, test)

    def prune(self, keep: int = KEEP) -> list[Path]:
        if self.preserve:
            return []
        removed: list[Path] = []
        for category in sorted(self._writers):
            directory = self._directory(category)
            if directory.is_symlink() or not directory.is_dir():
                continue
            runs = sorted(
                path
                for path in directory.iterdir()
                if _RUN_NAME.fullmatch(path.name) and path.is_dir() and not path.is_symlink()
            )
            for path in runs[:-keep] if keep else runs:
                if ((path / ".failed").exists() or (path / ".keep").exists()
                        or _written_by_another_live_session(path.name)):
                    continue
                with suppress(FileNotFoundError):
                    shutil.rmtree(path)
                removed.append(path)
        return removed


STORE = EvidenceStore(REPO / "local" / "test-evidence", batch=os.environ.get("WORKBENCH_TEST_EVIDENCE_BATCH", ""))


def run_dir(category: str) -> Path:
    return STORE.run_dir(category)

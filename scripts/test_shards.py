"""Run the backend suite as parallel pytest processes over the files pytest itself collects.

Files are spread over the shards by their last measured duration (longest first), or by their
test count before any timing exists. Each shard has its own basetemp and JUnit report; the
measured file durations are saved for the next run. The host-wide gate lock is held for the
whole run, so a gate and a sharded suite never overlap.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from gate_lock import LOCK_PATH  # noqa: E402

TIMINGS = ROOT / "local" / "test-timings.json"
ENV = {"LC_ALL": "en_US.UTF-8", "LANG": "en_US.UTF-8"}


def collected_files(python: str, paths: list[str]) -> dict[str, int]:
    """Test count per file, exactly as pytest collects them."""
    result = subprocess.run([python, "-B", "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider", *paths],
                            cwd=ROOT, env={**os.environ, **ENV}, capture_output=True, text=True)
    counts: dict[str, int] = {}
    for line in result.stdout.splitlines():
        if "::" in line:
            name = line.split("::", 1)[0]
            counts[name] = counts.get(name, 0) + 1
    if result.returncode not in (0, 5) or not counts:
        sys.stderr.write(result.stdout[-4000:] + result.stderr[-4000:])
        raise SystemExit("collection failed; run pytest --collect-only to see why")
    return counts


def partition(weights: dict[str, float], shards: int) -> list[list[str]]:
    """Longest-processing-time first: each file goes to the currently lightest shard."""
    bins: list[tuple[float, list[str]]] = [(0.0, []) for _ in range(shards)]
    for name in sorted(weights, key=lambda item: (-weights[item], item)):
        index = min(range(shards), key=lambda i: bins[i][0])
        total, files = bins[index]
        bins[index] = (total + weights[name], files + [name])
    return [files for _, files in bins if files]


def file_durations(report: Path) -> dict[str, float]:
    durations: dict[str, float] = {}
    if not report.exists():
        return durations
    for case in ET.parse(report).getroot().iter("testcase"):
        name = case.get("file")
        if name:
            durations[name] = durations.get(name, 0.0) + float(case.get("time") or 0.0)
    return durations


def wait_with_peak(process: subprocess.Popen) -> tuple[int, int]:
    """The shard's exit code and its peak resident bytes (ru_maxrss: bytes on macOS, KiB on Linux)."""
    _, status, usage = os.wait4(process.pid, 0)
    process.returncode = os.waitstatus_to_exitcode(status)
    return process.returncode, usage.ru_maxrss * (1 if sys.platform == "darwin" else 1024)


def summary_line(log: Path) -> str:
    lines = [line for line in log.read_text(errors="replace").splitlines() if line.strip()]
    return lines[-1] if lines else "(no output)"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", nargs="*", default=["tests"])
    parser.add_argument("--shards", type=int, default=6)
    parser.add_argument("--python", default=str(ROOT / ".venv" / "bin" / "python"))
    parser.add_argument("--out", type=Path, help="folder for shard logs (default: a new folder under local/test-shards)")
    parser.add_argument("--timings", type=Path, default=TIMINGS)
    args, extra = parser.parse_known_args(argv)
    if args.shards < 1:
        parser.error("--shards must be at least 1")
    out = args.out or ROOT / "local" / "test-shards" / time.strftime("%Y%m%d-%H%M%S")
    out.mkdir(parents=True, exist_ok=True)
    lock = os.open(LOCK_PATH, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o666)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("REFUSING: a gate or another sharded suite is running. Wait for it to finish.", file=sys.stderr)
        return 3
    try:
        return run(args, extra, out)
    finally:
        os.close(lock)


def run(args: argparse.Namespace, extra: list[str], out: Path) -> int:
    started = time.monotonic()
    counts = collected_files(args.python, args.paths)
    known = json.loads(args.timings.read_text()) if args.timings.exists() else {}
    scale = (sum(known.values()) / max(sum(counts[name] for name in known if name in counts), 1)) if known else 1.0
    weights = {name: known.get(name, counts[name] * scale) for name in counts}
    groups = partition(weights, args.shards)
    scratch = Path(tempfile.mkdtemp(prefix="test-shards-"))
    processes = []
    for index, files in enumerate(groups):
        log = out / f"shard-{index}.log"
        report = out / f"shard-{index}.xml"
        command = [args.python, "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider", "-rfE",
                   "-o", "junit_family=xunit1", f"--junitxml={report}", f"--basetemp={scratch / str(index)}",
                   *extra, *files]
        handle = open(log, "w")
        processes.append((index, files, log, report, handle,
                          subprocess.Popen(command, cwd=ROOT, env={**os.environ, **ENV}, stdout=handle,
                                           stderr=subprocess.STDOUT)))
    failed = []
    measured: dict[str, float] = {}
    peaks = []
    for index, files, log, report, handle, process in processes:
        code, peak = wait_with_peak(process)
        handle.close()
        peaks.append(peak)
        measured.update(file_durations(report))
        print(f"shard {index}: {len(files)} files, exit {code}, peak {peak / 2**30:.2f} GiB: {summary_line(log)}")
        if code != 0:
            failed.append(index)
    shutil.rmtree(scratch, ignore_errors=True)
    if measured:
        args.timings.parent.mkdir(parents=True, exist_ok=True)
        args.timings.write_text(json.dumps({**known, **measured}, indent=0, sort_keys=True))
    elapsed = time.monotonic() - started
    print(f"{len(groups)} shards, {sum(counts.values())} tests collected, {elapsed:.0f}s, "
          f"shard peaks summed {sum(peaks) / 2**30:.1f} GiB; logs in {out}")
    if failed:
        print(f"FAILED shards: {failed} (see shard-N.log)")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

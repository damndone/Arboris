"""Sample resources outside the diagnostic worker. The session leader stays unreaped until cleanup."""
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time

from perf_evidence import MIN_FREE_BYTES
from perf_host import HOST_SAMPLE_SECONDS
from perf_v192_resource_window import swap_used_bytes

BUDGET = 2 * 1024**3


def host_resources(out):
    paths = [out, Path(tempfile.gettempdir())]
    if sys.platform == "darwin":
        paths.extend(map(Path, ("/System/Volumes/Data", "/System/Volumes/VM")))
        swap = swap_used_bytes(subprocess.check_output(["sysctl", "vm.swapusage"], text=True, timeout=1))
    else:
        mem = dict(line.split(":", 1) for line in Path("/proc/meminfo").read_text().splitlines())
        swap = 1024 * (int(mem["SwapTotal"].split()[0]) - int(mem["SwapFree"].split()[0]))
    return {"free_bytes": {str(path): shutil.disk_usage(path).free for path in paths}, "swap_used_bytes": swap}


def group_resources(pgid):
    rows = subprocess.check_output(["ps", "-Ao", "pid=,pgid=,rss=,stat="], text=True, timeout=1)
    rss, leader, active_children = 0, None, 0
    for line in rows.splitlines():
        pid, group, kib, state = line.split()
        if int(group) == pgid:
            rss += int(kib) * 1024
            if int(pid) == pgid:
                leader = state
            elif not state.startswith("Z"):
                active_children += 1
    if leader is None:
        raise RuntimeError("worker leader missing from process snapshot")
    return {"rss_bytes": rss, "leader_exited": leader.startswith("Z"), "active_children": active_children}


def limit_reason(sample, baseline, budget):
    if min(sample["free_bytes"].values()) < MIN_FREE_BYTES:
        return "disk_floor"
    if sample.get("rss_bytes", 0) >= budget:
        return "group_rss_limit"
    if sample["swap_used_bytes"] - baseline["swap_used_bytes"] >= budget:
        return "swap_growth_limit"
    if any(free - sample["free_bytes"][volume] >= budget for volume, free in baseline["free_bytes"].items()):
        return "volume_growth_limit"


def guarded_observe(command, out, engine, baseline, *, budget=BUDGET, monitor=None):
    worker = None
    group_finished = False
    result = {"command": command, "exit_code": None, "budget_bytes": budget, "baseline": baseline}
    start = time.monotonic()
    with (out / f"{engine}.resources.jsonl").open("x", buffering=1) as evidence:
        def record(**row):
            evidence.write(json.dumps({"seconds": time.monotonic() - start, **row}) + "\n")

        interrupted = []
        def request_stop(signum, frame):
            interrupted.append(signal.Signals(signum).name)

        handlers = {sig: signal.signal(sig, request_stop) for sig in (signal.SIGTERM, signal.SIGINT)}
        try:
            before = host_resources(out)
            record(event="preflight", baseline=baseline, budget_bytes=budget, **before)
            reason = limit_reason(before, baseline, budget)
            result["free_before_bytes"] = min(before["free_bytes"].values())
            if interrupted:
                result["stop_reason"] = interrupted[0]
            elif reason or min(before["free_bytes"].values()) < MIN_FREE_BYTES + budget:
                result["stop_reason"] = reason or "disk_reserve"
            else:
                with (out / f"{engine}.stdout").open("x") as stdout, (out / f"{engine}.stderr").open("x") as stderr:
                    launch = monitor.popen if monitor is not None else subprocess.Popen
                    worker = launch(command, cwd=out, stdout=stdout, stderr=stderr, start_new_session=True)
                while True:
                    group = group_resources(worker.pid)
                    group_finished = group["leader_exited"] and not group["active_children"]
                    sample = {**group, **host_resources(out)}
                    record(event="sample", pgid=worker.pid, **sample)
                    reason = interrupted[0] if interrupted else limit_reason(sample, baseline, budget)
                    if sample["leader_exited"] and sample["active_children"]:
                        reason = reason or "worker_left_children"
                    if reason:
                        result["stop_reason"] = reason
                    if reason or sample["leader_exited"]:
                        break
                    time.sleep(HOST_SAMPLE_SECONDS)
        except Exception as exc:
            result["stop_reason"] = f"{type(exc).__name__}: {exc}"
        finally:
            if worker is not None:
                # Even on interruption, kill this isolated group before wait4 can release its PGID.
                if not group_finished:
                    try:
                        os.killpg(worker.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    except PermissionError:
                        # Darwin can return EPERM when the group became all zombies after sampling.
                        group = group_resources(worker.pid)
                        if not group["leader_exited"] or group["active_children"]:
                            raise
                _, status, usage = os.wait4(worker.pid, 0)
                worker.returncode = os.waitstatus_to_exitcode(status)
                peak = usage.ru_maxrss * (1 if sys.platform == "darwin" else 1024)
                result.update(exit_code=worker.returncode, process_peak_rss_bytes=peak)
                if peak >= budget:
                    result.setdefault("stop_reason", "worker_peak_rss_limit")
            for sig, handler in handlers.items():
                signal.signal(sig, handler)
            result["process_seconds"] = time.monotonic() - start
            record(event="finished", **result)
    return result

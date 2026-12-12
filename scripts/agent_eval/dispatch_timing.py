"""Align completed client steps with dispatch registrations. Neither is server TTFT or browser paint."""
from collections import Counter, defaultdict
from datetime import datetime
import json
import math
from statistics import median


def _client_steps(task, rows, durations, counts):
    started, progress, tools = {}, {}, {}
    for path in sorted((task / "project/workbench/agent-events").glob("agent_chain*.jsonl*")):
        if path.suffix not in {".gz", ".jsonl"}:
            continue
        for event in rows(path):
            at = datetime.fromisoformat(event["created_at"]).timestamp()
            kind, payload = event["event_type"], event["payload"]
            if kind == "message_start":
                started[payload["request_id"]] = at
            elif kind == "message_progress":
                progress.setdefault(payload["request_id"], at)
            elif kind == "error" and payload.get("request_id") in started:
                started.pop(payload["request_id"])
                counts["client_errors"] += 1
            elif kind == "provider_step":
                key = payload["request_id"]
                yield started.pop(key), progress.pop(key), at, payload["first_public_s"]
            elif kind == "tool_execution_start":
                tools[payload["tool_call_id"]] = at
            elif kind == "tool_execution_end":
                durations.append(at - tools.pop(payload["tool_call_id"]))
    if started or progress or tools:
        raise ValueError(f"Incomplete client events in {task}")


def summarize_dispatch(folder, tapes, rows, *, task_times=None):
    """Require complete alignment. Tool spans may overlap and are excluded from the additive breakdown."""
    starts = {}
    for path in folder.rglob("shared-serial.json"):
        with path.open("rb") as stream:
            for item in json.load(stream)["starts"]:
                key = item["reservation"], item["request_sha256"]
                if key in starts:
                    raise ValueError(f"Duplicate dispatch registration in {path}")
                starts[key] = item["at"]
    seconds, counts, spans = defaultdict(list), Counter(), []
    for path in tapes:
        task = path.parent
        with (task / "record.json").open("rb") as stream:
            wall = json.load(stream)["conversation"]["wall_s"]
        steps = _client_steps(task, rows, spans, counts)
        totals = dict.fromkeys(("registration_wait", "rate_limited", "retry_gap", "activity_wait", "generation"), 0.0)
        retry_end = None
        first = True
        for row in rows(path):
            counts["attempts"] += 1
            submitted = row["at"]
            sent = starts.pop((row["budget_reservation"], row["request_sha256"]), None)
            end = submitted + row["elapsed_s"]
            if sent is None or not submitted <= sent <= end or retry_end is not None and submitted < retry_end:
                raise ValueError(f"Missing or inconsistent dispatch registration in {task}")
            totals["registration_wait"] += sent - submitted
            if retry_end is not None:
                totals["retry_gap"] += submitted - retry_end
                retry_end = None
            if row["status"] == 429:
                counts["throttled"] += 1
                totals["rate_limited"] += end - sent
                retry_end = end
                continue
            step = next(steps, None)
            if row["status"] != 200 or step is None:
                raise ValueError(f"Unmatched request in {task}")
            start, progress, finish, public = step
            if (not start <= sent <= progress <= end or abs(finish - end) >= 0.1
                    or public is None or not sent <= start + public <= finish + 0.1):
                raise ValueError(f"Unaligned client step in {task}")
            if first:
                seconds["first_activity"].append(progress - sent)
                seconds["first_public"].append(public - (sent - start))
                first = False
            totals["activity_wait"] += progress - sent
            totals["generation"] += end - progress
            counts["successes"] += 1
        if first or retry_end is not None or next(steps, None) is not None or not math.isfinite(wall):
            raise ValueError(f"Incomplete final task in {task}")
        totals["remaining"] = wall - sum(totals.values())
        if totals["remaining"] < -0.1:
            raise ValueError(f"Overlapping requests in {task}")
        for name, value in totals.items():
            seconds[name].append(value)
        seconds["wall"].append(wall)
        adjusted = wall - totals["registration_wait"] - totals["rate_limited"] - totals["retry_gap"]
        seconds["wall_less_identified_waits"].append(adjusted)
        if task_times is not None:
            task_times[task] = {"wall_s": wall, "adjusted_s": adjusted}
        counts["tasks"] += 1
    if not counts["tasks"]:
        raise ValueError("No final tasks with timing evidence")
    return {**counts, "median_tool_span_s": median(spans) if spans else None,
            "median_s": {name: median(values) for name, values in seconds.items()},
            "sums_s": {name: sum(values) for name, values in seconds.items() if not name.startswith("first_")}}

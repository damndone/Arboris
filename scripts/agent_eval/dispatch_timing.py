"""Align completed client steps with dispatch registrations. Neither is server TTFT or browser paint."""
from collections import Counter, defaultdict
from datetime import datetime
import json
import math
from statistics import median


def _events(task, rows):
    for path in sorted((task / "project/workbench/agent-events").glob("agent_chain*.jsonl*")):
        if path.suffix not in {".gz", ".jsonl"}:
            continue
        for event in rows(path):
            at = datetime.fromisoformat(event["created_at"]).timestamp()
            kind, payload = event["event_type"], event["payload"]
            yield at, kind, payload


def _client_steps(task, rows, durations, counts):
    started, progress, tools = {}, {}, {}
    for at, kind, payload in _events(task, rows):
        if kind == "message_start":
            started[payload["request_id"]] = at
        elif kind == "message_progress":
            progress.setdefault(payload["request_id"], at)
        elif kind == "error" and payload.get("request_id") in started:
            started.pop(payload["request_id"])
            counts["client_errors"] += 1
        elif kind == "provider_step":
            key = payload["request_id"]
            if key not in started or key not in progress:
                raise ValueError(f"Incomplete client step in {task}")
            yield started.pop(key), progress.pop(key), at, payload["first_public_s"], key
        elif kind == "tool_execution_start":
            tools[payload["tool_call_id"]] = at
        elif kind == "tool_execution_end":
            durations.append(at - tools.pop(payload["tool_call_id"]))
    if started or progress or tools:
        raise ValueError(f"Incomplete client events in {task}")


def _registrations(folder):
    starts = {}
    for path in folder.rglob("shared-serial.json"):
        with path.open("rb") as stream:
            for item in json.load(stream)["starts"]:
                key = item["reservation"], item["request_sha256"]
                if key in starts:
                    raise ValueError(f"Duplicate dispatch registration in {path}")
                starts[key] = item
    return starts


def summarize_dispatch(folder, tapes, rows, *, task_times=None):
    """Require complete alignment. Tool spans may overlap and are excluded from the additive breakdown."""
    starts = _registrations(folder)
    seconds, counts, spans = defaultdict(list), Counter(), []
    for path in tapes:
        task = path.parent
        with (task / "record.json").open("rb") as stream:
            wall = json.load(stream)["conversation"]["wall_s"]
        steps = _client_steps(task, rows, spans, counts)
        totals = dict.fromkeys(("registration_wait", "rate_limited", "retry_gap", "activity_wait", "generation"), 0.0)
        retry_end = retry = None
        first = True
        for row in rows(path):
            counts["attempts"] += 1
            submitted = row["at"]
            registration = starts.pop((row["budget_reservation"], row["request_sha256"]), {})
            registered = registration.get("at")
            sent = registration.get("transport_entered_at", registered)
            end = submitted + row["elapsed_s"]
            if (registered is None or sent is None or not submitted <= registered <= sent <= end
                    or "transport_entered_at" in registration and row.get("transport_entered_at") != sent
                    or retry_end is not None and submitted < retry_end):
                raise ValueError(f"Missing or inconsistent dispatch registration in {task}")
            totals["registration_wait"] += sent - submitted
            client, ordinal = row.get("client_request_id"), row.get("client_attempt")
            if retry_end is not None:
                if (row["request_sha256"], client, ordinal) != retry:
                    raise ValueError(f"Unmatched retry in {task}")
                if not client or not ordinal:
                    counts["unverified_retry_gaps"] += 1
                totals["retry_gap"] += submitted - retry_end
                retry_end = None
            if row["status"] == 429:
                counts["throttled"] += 1
                totals["rate_limited"] += end - sent
                retry_end = end
                retry = row["request_sha256"], client, ordinal + 1 if ordinal is not None else None
                continue
            step = next(steps, None)
            if row["status"] != 200 or step is None:
                raise ValueError(f"Unmatched request in {task}")
            start, progress, finish, public, key = step
            if client is not None and client != key:
                raise ValueError(f"Unmatched client request in {task}")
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


def _span(start, end):
    if (all(type(v) in (float, int) and math.isfinite(v) for v in (start, end)) and end >= start):
        return end - start


def _steps(task, rows, spans):
    steps, tools, starts = {}, {}, {}
    for at, kind, payload in _events(task, rows):
        key = payload.get("request_id")
        if kind == "tool_execution_start":
            tools[payload["tool_call_id"]] = at
        elif kind == "tool_execution_end":
            spans.append(_span(tools.pop(payload["tool_call_id"], None), at))
        elif key and kind in ("message_start", "message_update", "message_end", "provider_step", "error"):
            step = steps.setdefault(key, {"request_id": key, "outcome": None, "published_s": None})
            if kind == "message_start":
                starts[key] = at
            elif kind == "provider_step":
                for field in ("outcome", "first_text_s", "first_public_s", "first_activity_s", "elapsed_s"):
                    step[field] = payload.get(field)
            elif kind == "error":
                step["delivery"] = "error"
            elif kind in ("message_update", "message_end"):
                if kind == "message_end":
                    step["delivery"] = payload.get("stop_reason") or step.get("delivery")
                text = payload.get("delta" if kind == "message_update" else "content")
                failed = step.get("delivery") in ("error", "aborted") or payload.get("error")
                field = "notice_s" if failed else "published_s"
                if step.get(field) is None and isinstance(text, str) and text.strip():
                    step[field] = _span(starts.get(key), at)
    spans.extend(None for _ in tools)
    return steps.values()


def timeline(folder, tapes, rows, usage):
    """Keep separate clocks. Publication starts at message_start, text at the client step, HTTP at transport entry."""
    starts = _registrations(folder)
    tasks = {path.parent: path for path, _ in tapes}
    for p in folder.rglob("tasks/*/project/workbench/agent-events"):
        tasks.setdefault(p.parents[2], None)
    attempts, steps, spans = [], [], []
    for task, tape in sorted(tasks.items()):
        label = str(task.relative_to(folder))
        steps.extend(dict(s, task=label) for s in _steps(task, rows, spans))
        previous = {}
        for row in rows(tape) if tape else ():
            key = row.get("client_request_id")
            reservation = row.get("budget_reservation")
            registration = starts.pop((reservation, row.get("request_sha256")), {})
            start, end = row.get("transport_entered_at"), row.get("transport_ended_at")
            attempts.append(dict(task=label, request_id=key, attempt=row.get("client_attempt"),
                reservation=reservation, status=row.get("status"), sent=row.get("sent"), usage=usage(row),
                transport_error=row.get("transport_error"), upstream_status=row.get("upstream_http_status"),
                queue_s=registration.get("queue_s"), pace_s=registration.get("pace_s"),
                registration_s=_span(row.get("at"), registration.get("at")),
                retry_delay_s=row.get("retry_delay_s"), gap_s=_span(previous.get(key), row.get("at")),
                headers_s=_span(start, row.get("response_headers_at")), chunk_s=_span(start, row.get("first_chunk_at")),
                transport_s=_span(start, end)))
            if key:
                previous[key] = end
    return dict(steps=steps, attempts=attempts, tool_spans_s=spans, unmatched_registrations=len(starts))

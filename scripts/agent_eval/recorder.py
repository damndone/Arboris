"""Record (and later replay) every model-provider exchange of an evaluation run.

Wraps the provider HTTP client at the transport, so the product code under
evaluation is not changed: the request body (messages, tool schemas) and the
raw response stream, including the provider's ``usage`` (DeepSeek reports
``prompt_cache_hit_tokens`` / ``prompt_cache_miss_tokens`` in the final chunk),
are appended to a JSONL file. The API key never reaches the record: only the
request body is kept, and the Authorization header is dropped.

Replay serves the recorded responses in recorded order and never reaches the
network; running out of recorded responses fails loudly. Request bodies carry
session ids and timestamps, so replay matches by order and counts how many
request bodies differed from the recording (``tape.mismatches``) instead of
requiring identical hashes.
"""

from __future__ import annotations

from contextvars import ContextVar
import gzip
import hashlib
import asyncio
import json
import os
import re
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

import httpx
from workbench.jsonl_store import jsonl_lines


_RESPONSE_IDENTIFIER_HEADERS = ("x-request-id", "nvcf-reqid", "traceparent")
_RESPONSE_IDENTIFIER_MAX_CHARS = 256


def _response_identifiers(response: httpx.Response | None) -> dict[str, str]:
    """Keep only bounded opaque response IDs; absent/invalid values stay unknown.

    Never persist all headers, truncate identifiers, or synthesize a provider ID
    from the local request SHA. Visible ASCII without whitespace excludes header
    controls and ambiguous joined values while retaining normal opaque IDs.
    """
    if response is None:
        return {}
    identifiers = {}
    for name in _RESPONSE_IDENTIFIER_HEADERS:
        value = response.headers.get(name)
        if (value and len(value) <= _RESPONSE_IDENTIFIER_MAX_CHARS
                and all(33 <= ord(char) <= 126 for char in value)):
            identifiers[name] = value
    return identifiers


def _body_hash(body: bytes) -> str:
    return hashlib.sha256(body).hexdigest()


def _usage_from_stream(raw: bytes) -> dict[str, Any] | None:
    usage = None
    for line in jsonl_lines(raw.decode("utf-8", "replace")):
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if not data or data == "[DONE]":
            continue
        try:
            payload = json.loads(data)
        except ValueError:
            continue
        if isinstance(payload, dict) and isinstance(payload.get("usage"), dict):
            usage = payload["usage"]
    return usage


def _usage_from_json(raw: bytes) -> dict[str, Any] | None:
    try:
        payload = json.loads(raw)
    except ValueError:
        return None
    return payload.get("usage") if isinstance(payload, dict) else None


#: Identifiers a replayed task mints afresh, one pattern per kind: run ids, operation records,
#: context fingerprints, artifact ids.
_MINTED_ID_KINDS = (
    re.compile(r"\d{8}_\d{6}_\d{6}_[0-9a-f]{8}"),
    re.compile(r"oprec_[0-9a-f]{24}"),
    re.compile(r"nocv\d:[0-9a-f]{8}"),
    re.compile(r"\b[a-z][a-z0-9_]*_[0-9a-f]{24}\b"),
)


_WORKFLOW_ARTIFACT = re.compile(r"(workflow_[a-z0-9_]+)_[0-9a-f]{16}_([0-9a-f]{24})")
_CONFIRMED = re.compile(r"The person confirmed proposal (\S+) \(([^()]+)\), and the Workbench executed it: status (running|completed)\.")


def _receipt_sources(messages):
    """Anchor an output to a unique recorded tool call through its local revision and confirmation."""
    calls, sources, revisions, confirmed = {}, {}, {}, {}
    for msg in messages:
        if isinstance(msg, dict) and msg.get("role") == "assistant":
            for call in msg.get("tool_calls") or ():
                if not isinstance(call, dict):
                    continue
                key = call.get("id")
                fn = call.get("function")
                name = fn.get("name") if isinstance(fn, dict) else None
                if isinstance(key, str) and key:
                    calls[key] = name if key not in calls and isinstance(name, str) else None
    for i, msg in enumerate(messages):
        if not isinstance(msg, dict):
            continue
        if msg.get("role") == "tool":
            key = msg.get("tool_call_id")
            if isinstance(key, str) and calls.get(key):
                sources[i] = ("tool", key, calls[key])
            continue
        if msg.get("role") != "system":
            continue
        text = msg.get("content")
        if not isinstance(text, str):
            continue
        if msg.get("name") == "workbench":
            try:
                state = json.loads(text)
            except ValueError:
                continue
            if not isinstance(state, dict) or not isinstance(state.get("proposal_id"), str):
                continue
            ref = state["proposal_id"]
            pin = (state.get("fingerprint"), state.get("revision"))
            if not all(pin):
                continue
            if state.get("record_type") == "revision":
                tool = sources.get(i - 1)
                if tool and tool[0] == "tool" and tool[2] == "run_operation":
                    revisions[ref] = (pin, tool[1])
            elif state.get("record_type") == "confirmation" and ref in revisions:
                expected, call = revisions[ref]
                if expected == pin:
                    confirmed[ref] = call
        elif msg.get("name") == "workbench_operation_result" and (match := _CONFIRMED.match(text)):
            ref, operation, status = match.groups()
            if ref in confirmed:
                sources[i] = ("execution", confirmed[ref], operation, status)
    return sources


_ANSWERED_DETAIL = "inspect_request_details(references=[result_ref])"


def _answered_result(message):
    """A result the model already answered, sent again shortened. Its ids were paired when it was first
    delivered in full, and what the shortened form keeps differs between product versions."""
    content = message.get("content")
    if not isinstance(content, str) or not content.startswith('{"result_ref":'):
        return False
    try:
        summary = json.loads(content)
    except ValueError:
        return False
    return isinstance(summary, dict) and summary.get("detail") == _ANSWERED_DETAIL


def _request_ids(request):
    """Keep confirmed results tied to their call, and workflow artifacts to their exact step."""
    ordinary, artifacts, receipts = {}, {}, {}
    messages = (request or {}).get("messages") or []
    sources = _receipt_sources(messages)
    for position, message in enumerate(messages):
        if not isinstance(message, dict):
            continue
        role, name = message.get("role"), message.get("name")
        producer = role, name
        source = sources.get(position)
        if source is None and ((role == "tool" and "tool_call_id" not in message)
                               or (role == "system" and name not in {"workbench", "workbench_operation_result"})):
            source = (position, role, name)
        if role not in ("tool", "system") or _answered_result(message):
            continue
        rank = None
        text = json.dumps(message, ensure_ascii=False)
        for kind in _MINTED_ID_KINDS:
            for identifier in dict.fromkeys(kind.findall(text)):
                workflow = _WORKFLOW_ARTIFACT.fullmatch(identifier)
                if workflow:
                    if role == "tool" or (role == "system" and name in ("workbench", "workbench_operation_result")):
                        if rank is None:
                            rank = receipts.get(producer, 0)
                            receipts[producer] = rank + 1
                        candidates = artifacts.setdefault(workflow.groups(), {})
                        candidates.setdefault(identifier, {}).setdefault(producer, rank)
                    continue
                named = re.fullmatch(r"([a-z][a-z0-9_]*?)_[0-9a-f]{24}", identifier)
                if source is not None:
                    key = source, kind, named[1] if named else ""
                    ordinary.setdefault(key, []).append(identifier)
    return ordinary, artifacts


class _MintedIdMap:
    """Map recorded identifiers to the corresponding identifiers emitted during offline replay."""

    def __init__(self) -> None:
        self.old_to_new: dict[str, str] = {}

    def learn(self, recorded_request: Any, replayed_request: Any) -> None:
        """Match each producer's first declaration rank, ignoring unrelated context messages."""
        old_groups, recorded = _request_ids(recorded_request)
        new_groups, replayed = _request_ids(replayed_request)
        known = set(self.old_to_new.values())
        for key, old_ids in old_groups.items():
            old_ids = [item for item in old_ids if item not in self.old_to_new]
            new_ids = [item for item in new_groups.get(key, ()) if item not in known]
            if len(old_ids) == len(new_ids):
                for old, new in zip(old_ids, new_ids):
                    if old != new:
                        self.old_to_new[old] = new
                        known.add(new)
        for key, originals in recorded.items():
            candidates = replayed.get(key, {})
            if len(originals) != 1 or len(candidates) != 1:
                continue
            old, old_sources = next(iter(originals.items()))
            new, new_sources = next(iter(candidates.items()))
            if old != new and old_sources == new_sources and new not in known:
                self.old_to_new.setdefault(old, new)

    def rewrite(self, text: str) -> str:
        for kind in _MINTED_ID_KINDS:
            text = kind.sub(lambda match: self.old_to_new.get(match.group(0), match.group(0)), text)
        return text


def recording_file(path: Path) -> Path:
    plain = path.with_suffix("") if path.suffix == ".gz" else path
    compressed = plain.with_name(plain.name + ".gz")
    if any(p.is_symlink() for p in (plain, compressed)):
        raise ValueError("provider recordings cannot be symbolic links")
    if not compressed.exists():
        return plain if plain.exists() else path
    if plain.exists():
        raise ValueError("multiple provider recordings for one position")
    return compressed


class _Tape:
    def __init__(self, path: Path, mode: str, *, answered_only: bool = False, request_log: Path | None = None,
                 recorded_task: Path | None = None) -> None:
        self.path = recording_file(path)
        self.mode = mode
        self.request_log = request_log
        self.lock = threading.Lock()
        self.context: dict[str, Any] = {}
        self.dispatch = ContextVar("recorded_dispatch", default=None)
        self._records = None
        self._unused = 0
        self.queue = None
        self.consumed = 0
        self.mismatches = 0
        self.minted_ids = _MintedIdMap()
        self.proposal_replay = None
        self.before_replay = None
        if mode == "replay" and request_log is not None:
            from .replay_proposals import ProposalReplay
            self.proposal_replay = ProposalReplay(recorded_task or path.parent, request_log.parent)
        if mode == "replay":
            if __package__:
                from .tape_rows import rows
            else:
                from agent_eval.tape_rows import rows

            if not self.path.is_file():
                raise FileNotFoundError(self.path)
            self._records = rows(self.path, answered_only=answered_only)

    def map_replay(self, transform):
        """Apply an offline harness's mapping to one reply at a time, including the unused tail."""
        self._records = map(transform, self._records)

    def finish_replay(self) -> int:
        """Validate the tail, close its stream and return the final count of unused replies."""
        with self.lock:
            if self._records is not None:
                remaining, self._records = self._records, None
                self._unused = sum(1 for _ in remaining)
            return self._unused

    def write(self, record: dict[str, Any], *, durable: bool = False) -> None:
        line = (json.dumps(record, ensure_ascii=False) + "\n").encode()
        with self.lock, self.path.open("ab") as handle:
            handle.write(gzip.compress(line, compresslevel=6, mtime=0) if self.path.suffix == ".gz" else line)
            if durable:
                handle.flush()
                os.fsync(handle.fileno())
                directory = os.open(self.path.parent, os.O_RDONLY)
                try:
                    os.fsync(directory)
                finally:
                    os.close(directory)

    def log_request(self, body: bytes) -> None:
        """One line per replayed request: the SHA-256 of the tools and of each message, as sent.

        Enough to check that every request extends the previous one byte for byte and which
        leading messages sessions share (scripts/agent_eval/prefix_stability.py), without
        keeping another copy of 40k-token request bodies.
        """
        try:
            request = json.loads(body)
        except ValueError:
            return
        canonical = lambda value: json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        messages = request.get("messages") or []
        line = {"request_bytes": len(body), "tool_count": len(request.get("tools") or ()),
                "tools_sha256": _body_hash(canonical(request.get("tools")).encode("utf-8")),
                "tools_ordered_sha256": _body_hash(json.dumps(request.get("tools"), ensure_ascii=False,
                                                               separators=(",", ":")).encode("utf-8")),
                "messages": [{"role": message.get("role"), "chars": len(canonical(message)),
                              "sha256": _body_hash(canonical(message).encode("utf-8"))} for message in messages]}
        with self.lock, self.request_log.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(line) + "\n")

    def take(self, digest: str) -> dict[str, Any]:
        with self.lock:
            record = next(self._records, None) if self._records is not None else None
            if record is None:
                raise RuntimeError(f"replay: no recorded response left for request {digest[:12]}")
            if self.queue is not None and (not self.queue or self.queue.popleft()["request_sha256"] != record["request_sha256"]):
                raise ValueError("recorded request differs from its verified replay position")
            self.consumed += 1
            if record["request_sha256"] != digest:
                self.mismatches += 1
            return record


class _RecordingTransport(httpx.AsyncBaseTransport):
    def __init__(self, tape: _Tape, inner: httpx.AsyncBaseTransport | None, *, budget=None) -> None:
        self.tape = tape
        self.inner = inner
        self.budget = budget

    async def aclose(self) -> None:
        if self.inner is not None:
            await self.inner.aclose()

    def _can_reconnect(self):
        from .budget import FreeRouteGuard, RoundBudget
        guard = self.budget
        return (isinstance(guard, FreeRouteGuard) and type(guard)._change is RoundBudget._change
                and type(guard).release is FreeRouteGuard.release and not hasattr(guard, "before_transport_send")
                and getattr(guard, "serial_coordinator", None) is None
                and getattr(guard, "overload_recovery", None) is None
                and getattr(guard, "round_kind", None) != "m5-heldout")

    def _connection_checkpoint(self, key, digest, failures, *, terminal=False):
        from .budget import BudgetStop
        with self.budget._change() as state:
            if state["stopped"]:
                raise BudgetStop(state["reason"])
            pending = state["reservations"].get(key, {})
            prior = pending.get("connection_failures", [])
            valid = (len(state["reservations"]) == 1 and pending.get("request_sha256") == digest
                     and state["requests"] == state["calls"] + 1 and "started_at" in pending
                     and not pending.keys() - {"request_sha256", "started_at", "output_bound",
                                               "output_limit", "connection_failures"}
                     and (prior == failures[:-1] or terminal and prior == failures))
            if not valid:
                state.update(stopped=True, reason="Connection reservation mismatch. Preserve for review.")
            else:
                pending["connection_failures"] = failures
                if terminal:
                    pending["usage_status"] = "not_applicable"
                    state.setdefault("connection_not_sent", {})[key] = state["reservations"].pop(key)
                    stage = "TLS handshake" if failures[-1]["phase"] == "start_tls" else "TCP connection"
                    state.update(stopped=True, reason=f"{stage} failed on attempt {len(failures)}. No HTTP request was sent.")
        if not valid:
            raise BudgetStop(state["reason"])
        return state

    async def _dispatch(self, request, key, digest):
        observe = getattr(self.budget, "observe_dispatch", None)
        if observe is None:
            return await self.inner.handle_async_request(request)
        timing = request.extensions["eval_timing"]
        timing["dispatch_blocked"] = True
        with observe(key, digest, timing):
            del timing["dispatch_blocked"]
            return await self.inner.handle_async_request(request)

    async def _send(self, request, key, digest):
        from workbench.llm.client import CONNECT_RETRY_DELAYS, ConnectionTrace
        from .budget import BudgetStop
        timing = request.extensions["eval_timing"]
        trace = request.extensions.get("trace")
        if trace is None:
            request.extensions["trace"] = trace = ConnectionTrace()
        elif type(trace) is not ConnectionTrace or trace.events:
            return await self._dispatch(request, key, digest)
        delays = iter(CONNECT_RETRY_DELAYS)
        while True:
            timing.pop("unsent_phase", None)
            try:
                return await self._dispatch(request, key, digest)
            except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
                phase = trace.failed_phase(exc)
                if not phase:
                    raise
                timing["unsent_phase"] = phase
                delay = next(delays, None) if self._can_reconnect() and trace.retryable(exc) else None
                failures = timing.setdefault("connection_failures", [])
                failures.append(dict(phase=phase, events=list(trace.events), error=type(exc).__name__,
                                     at=time.time(), backoff_s=delay))
                if delay is None:
                    raise
            expected = self._connection_checkpoint(key, digest, failures)
            await asyncio.sleep(delay)
            self.budget.check_request(request)
            if check := request.extensions.get("workbench_check_request_budget"):
                check()
            with self.budget._change() as state:
                if state["stopped"]:
                    raise BudgetStop(state["reason"])
                if state != expected or _body_hash(request.content) != digest:
                    state.update(stopped=True, reason="Connection reservation changed. Preserve for review.")
                else:
                    state["last_start"] = time.time()
            if state["stopped"]:
                raise BudgetStop(state["reason"])
            request.extensions["trace"] = trace = ConnectionTrace()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if self.tape.mode != "replay" and hasattr(self.budget, "check_request"):
            self.budget.check_request(request)
        body = request.content if isinstance(request.content, bytes) else await request.aread()
        digest = _body_hash(body)
        if self.tape.mode == "replay":
            from workbench.llm.client import _start_agent_request
            await _start_agent_request(request)
            if self.tape.before_replay is not None:
                self.tape.before_replay()
            if self.tape.request_log is not None:
                self.tape.log_request(body)
            record = self.tape.take(digest)
            raw = record["response_raw"]
            try:
                current = json.loads(body)
            except ValueError:
                current = {}
            original = record.get("request") or {}
            self.tape.minted_ids.learn(original, current)
            mapper = self.tape.proposal_replay
            if mapper is not None:
                raw = mapper.rewrite(raw, original, current)
                if mapper.evidence:
                    log = self.tape.request_log.with_name("replayed_proposal_refs.jsonl")
                    with log.open("a", encoding="utf-8") as stream:
                        for decision in mapper.evidence:
                            stream.write(json.dumps({"request_sha256": digest, **decision}) + "\n")
                    mapper.evidence.clear()
            raw = self.tape.minted_ids.rewrite(raw).encode("utf-8")
            return httpx.Response(record["status"], headers={"content-type": record["content_type"]}, content=raw)
        if hasattr(self.budget, "wait_for_request_slot"):
            await self.budget.wait_for_request_slot()
        # No reservation or interrupted-transport record exists for a refused
        # request. Use the same Core check after pacing, including retry sends.
        from workbench.llm.client import _start_agent_request
        await _start_agent_request(request)
        if hasattr(self.budget, "previous_response"):
            previous = self.budget.previous_response(body)
            if previous is not None:
                return previous
        started = time.time()
        assert self.inner is not None
        reservation = self.budget.reserve(body) if self.budget is not None else None
        try:
            request_json = json.loads(body)
        except ValueError:
            request_json = None
        response = None
        if hasattr(self.budget, "before_transport_send"):
            self.budget.before_transport_send(reservation)
        timing = request.extensions["eval_timing"] = {}
        if (dispatch := self.tape.dispatch.get()) is not None:
            dispatch["client_attempt"] += 1
            timing.update(dispatch)
            dispatch.pop("retry_delay_s", None)
        if not hasattr(self.budget, "observe_dispatch"):
            timing["transport_entered_at"] = time.time()
        try:
            response = await self._send(request, reservation, digest)
            timing["response_headers_at"] = time.time()
            content_type = response.headers.get("content-type", "")
            if response.status_code == 200 and "event-stream" in content_type:
                # Pass the stream through as it arrives. Reading it whole first hid
                # every chunk from the product until the model had finished, so its
                # 90 s no-progress bound cut any answer longer than 90 s (Hy3 and
                # Step-5 "stalls", 2026-10-23: no successful call ever exceeded 90 s).
                headers = [(k, v) for k, v in response.headers.items()
                           if k.lower() not in {"content-encoding", "content-length", "transfer-encoding"}]
                tee = _TeeStream(response, timing, lambda raw, exc: self._finish(
                    request, digest, body, request_json, started, reservation, response, raw, exc))
                return httpx.Response(response.status_code, headers=headers, stream=tee)
            raw = await response.aread()
        except BaseException as exc:
            self._interrupted(request, digest, body, started, reservation, exc, b"",
                sent=response is not None or "unsent_phase" not in timing and not timing.get("dispatch_blocked"),
                response=response)
            raise
        self._record(request, digest, body, request_json, started, reservation, response, raw)
        # ``aread`` already decoded the body: pass it on without the
        # encoding and length headers, or the client decodes it a second time,
        # fails, and the adapter retries a request that had succeeded.
        headers = [(k, v) for k, v in response.headers.items()
                   if k.lower() not in {"content-encoding", "content-length", "transfer-encoding"}]
        return httpx.Response(response.status_code, headers=headers, content=raw)

    def _finish(self, request, digest, body, request_json, started, reservation, response, raw, exc):
        """The streamed reply ended: completely, or abandoned or cut off part-way.

        The product closes a stream once it has the completion and its usage, a
        moment before the connection's end; usage comes only at the end, so a
        stream closed after it is complete, not abandoned (first streaming run,
        2026-10-23: four complete replies were taped as interruptions).
        """
        if exc is None or (isinstance(exc, asyncio.CancelledError) and _usage_from_stream(raw) is not None):
            self._record(request, digest, body, request_json, started, reservation, response, raw)
        else:
            self._interrupted(request, digest, body, started, reservation, exc, raw, sent=True, response=response)

    def _record(self, request, digest, body, request_json, started, reservation, response, raw):
        content_type = response.headers.get("content-type", "")
        usage = _usage_from_stream(raw) if "event-stream" in content_type else _usage_from_json(raw)
        row = {
            **self.tape.context,
            **self._transport_timing(request),
            "at": started,
            "elapsed_s": round(time.time() - started, 3),
            "url_path": request.url.path,
            "status": response.status_code,
            "content_type": content_type,
            "response_identifiers": _response_identifiers(response),
            "request_sha256": digest,
            "request": request_json,
            "request_bytes": len(body),
            "response_raw": raw.decode("utf-8", "replace"),
            "usage": usage,
            "budget_reservation": reservation,
        }
        if getattr(self.budget, "durable_receipts", False):
            row["response_sha256"] = _body_hash(raw)
            row["retry_after"] = response.headers.get("retry-after")
            self.tape.write(row, durable=True)
            self.budget.record_receipt(row)
        else:
            self.tape.write(row)
        if response.status_code == 429:
            from .nvidia_serial import shared_pace
            pace = shared_pace()
            if pace is not None:
                pace.hold_after_429()
        if hasattr(self.budget, "recover_complete_http_error"):
            self.budget.recover_complete_http_error(response.status_code, raw, reservation)
        if hasattr(self.budget, "recover_overload"):
            self.budget.recover_overload(response.status_code, raw, reservation)
        if hasattr(self.budget, "check_response"):
            self.budget.check_response(response.status_code, raw)
        if hasattr(self.budget, "end_incomplete_stream_task"):
            self.budget.end_incomplete_stream_task(status=response.status_code, content_type=content_type,
                raw=raw, key=reservation, task=str(self.tape.path.parent))
        if usage is None and response.status_code >= 400 and hasattr(self.budget, "refused"):
            self.budget.refused(response.status_code, raw)
        if self.budget is not None:
            self.budget.settle(reservation, usage)

    def _interrupted(self, request, digest, body, started, reservation, exc, raw, *, sent, response=None):
        """Tape an exchange that did not complete, then apply the round's rules.
        Raises when the round (or, on the free route, the task) must stop."""
        self.tape.write({**self.tape.context, **self._transport_timing(request), "at": started, "elapsed_s": time.time() - started,
            "url_path": request.url.path, "status": 0,
            "upstream_http_status": response.status_code if response is not None else None,
            "content_type": response.headers.get("content-type", "") if response is not None else "", "request_sha256": digest,
            "response_identifiers": _response_identifiers(response),
            "request": json.loads(body), "request_bytes": len(body), "response_raw": raw.decode("utf-8", "replace"),
            "usage": None, "usage_status": "unknown" if sent else "not_applicable",
            "send_status": "response_received" if response is not None else "unconfirmed" if sent else "not_sent",
            "transport_error": type(exc).__name__, "budget_reservation": reservation, "sent": sent}, durable=True)
        if request.extensions["eval_timing"].get("dispatch_blocked"):
            return
        if hasattr(self.budget, "recover_unanswered_transport_error"):
            self.budget.recover_unanswered_transport_error(response=response, raw=raw, sent=sent, error=exc, key=reservation)
        if response is not None and hasattr(self.budget, "recover_overload"):
            self.budget.recover_overload(response.status_code, raw, reservation)
        if response is not None and hasattr(self.budget, "check_response"):
            self.budget.check_response(response.status_code, raw)
        if self.budget is not None and not sent:
            if self._can_reconnect():
                from .budget import BudgetStop
                failures = request.extensions["eval_timing"]["connection_failures"]
                self._connection_checkpoint(reservation, digest, failures, terminal=True)
                if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout)):
                    raise BudgetStop(self.budget.state["reason"]) from exc
                return
            self.budget.release(reservation)
            if hasattr(self.budget, "unreachable"):
                self.budget.unreachable(type(exc).__name__)
            return
        tolerate = getattr(self.budget, "tolerate_transport_interruption", None)
        # The task's own directory: Ask and Auto runs of one task share its name and ledger.
        if tolerate is not None and not isinstance(exc, KeyboardInterrupt) and tolerate(
                type(exc).__name__, task=str(self.tape.path.parent)):
            # Only a guard with an explicitly authorized recovery policy can
            # permit this. The current free-route guard raises BudgetStop on
            # the first unknown usage; catalog pricing is not billing evidence.
            return
        if self.budget is not None:
            self.budget.stop("transport interrupted; preserve reservation until billing is reconciled")
            from .budget import BudgetStop
            raise BudgetStop("unknown usage after transport failure") from exc

    @staticmethod
    def _transport_timing(request):
        return {**request.extensions["eval_timing"], "transport_ended_at": time.time()}


class _TeeStream(httpx.AsyncByteStream):
    """Hand each chunk on as it arrives and keep a copy; report once, when the stream ends."""

    def __init__(self, response: httpx.Response, timing, finish) -> None:
        self._timing = timing
        self._response = response
        self._finish = finish
        self._parts: list[bytes] = []
        self._done = False

    async def __aiter__(self):
        try:
            async for chunk in self._response.aiter_bytes():
                if chunk and "first_chunk_at" not in self._timing:
                    self._timing["first_chunk_at"] = time.time()
                self._parts.append(chunk)
                yield chunk
        except BaseException as exc:
            self._end(exc)
            raise
        self._end(None)

    async def aclose(self) -> None:
        # Closed before the end: the reader abandoned the stream (the product's
        # own no-progress cancel, or its Stop).
        try:
            if not self._done:
                self._end(asyncio.CancelledError())
        finally:
            await self._response.aclose()

    def _end(self, exc) -> None:
        if self._done:
            return
        self._done = True
        self._finish(b"".join(self._parts), exc)


_PUBLIC_EVENT_TYPES = frozenset({"text_delta", "tool_call_delta"})


@contextmanager
def provider_tape(path: Path, *, mode: str = "record", budget=None, answered_only: bool = False,
                  request_log: Path | None = None, recorded_task: Path | None = None) -> Iterator[_Tape]:
    """Install the recording (or replaying) transport for the provider client.

    ``answered_only`` replays only the exchanges the provider answered (HTTP 200): the
    product's own retries of 429s and dropped streams are not part of what the model said.
    """

    from workbench.llm import client as llm_client

    if mode not in {"record", "replay"}:
        raise ValueError("mode must be record or replay")
    path.parent.mkdir(parents=True, exist_ok=True)
    tape = _Tape(path, mode, answered_only=answered_only, request_log=request_log, recorded_task=recorded_task)
    original = llm_client._async_client_factory
    sync_original = llm_client._client_factory
    pinned = mode == "record" and hasattr(budget, "check_client_config")

    async def defer_request_start(request):
        request.extensions["workbench_transport_starts_request"] = True

    def factory(config):
        if pinned:
            budget.check_client_config(config)
        options = {"trust_env": False} if pinned else {}
        inner = None if mode == "replay" else httpx.AsyncHTTPTransport(**options)
        return httpx.AsyncClient(timeout=config.timeout_s,
                                 transport=_RecordingTransport(tape, inner, budget=budget),
                                 event_hooks={"request": [defer_request_start]}, **options)

    llm_client._async_client_factory = factory
    if pinned:
        llm_client._client_factory = budget.reject_sync_client
    adapter_original = None
    paced = getattr(budget, "serial_coordinator", None) is not None or getattr(budget, "pace_before_adapter", False)
    recovering = getattr(budget, "overload_recovery", None) is not None
    if mode == "record" and (paced or recovering):
        from workbench.agent import model as agent_model
        from .budget import BudgetStop, NvidiaOverloadRetry
        adapter_original = agent_model.OpenAICompatibleModelAdapter.stream

        async def harness_adapter_stream(adapter, request, **options):
            """Queue, then run the unchanged adapter; an authorized overload retry waits outside it.

            The wait used to run inside the adapter's stream, so the product's per-request clock counted it and
            cancelled the sixth wait of a chain (qr55-ask-07d2913fa: four tasks stopped). Each retry now enters the
            adapter afresh, as the product's own retry does, with its own clock; nothing is replayed after public
            output.
            """
            if paced:
                await budget.wait_for_request_slot(request.abort_event)
            reported_activity = False
            dispatch = {"client_request_id": request.request_id, "client_attempt": 0}
            token = tape.dispatch.set(dispatch)
            try:
                while True:
                    answered = False
                    try:
                        async for event in adapter_original(adapter, request, **options):
                            if getattr(event, "type", None) == "activity":
                                if reported_activity:
                                    continue
                                reported_activity = True
                            answered = answered or getattr(event, "type", None) in _PUBLIC_EVENT_TYPES
                            tape.dispatch.reset(token)
                            token = None
                            yield event
                            token = tape.dispatch.set(dispatch)
                        return
                    except NvidiaOverloadRetry as retry:
                        if not recovering or answered:
                            reason = "NVIDIA overload retry after public output; nothing is replayed"
                            budget.stop(reason)
                            raise BudgetStop(reason) from None
                        await budget.wait_for_retry(retry)
                        dispatch["retry_delay_s"] = retry.delay_s
            finally:
                if token is not None:
                    tape.dispatch.reset(token)
                if paced:
                    budget.close_request_slot()

        agent_model.OpenAICompatibleModelAdapter.stream = harness_adapter_stream
    try:
        yield tape
    finally:
        llm_client._async_client_factory = original
        if pinned:
            llm_client._client_factory = sync_original
        if adapter_original is not None:
            agent_model.OpenAICompatibleModelAdapter.stream = adapter_original
        if mode == "replay":
            tape.finish_replay()

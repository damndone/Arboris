"""Durable request boundary and position checkpoints for a single four-position pilot."""
from __future__ import annotations

from contextlib import contextmanager
from email.utils import parsedate_to_datetime
import gzip
import hashlib
import json
import math
import os
from pathlib import Path
import random
import shutil
import time
from uuid import uuid4
import zlib

from filelock import FileLock
import httpx

from .budget import BudgetStop, NVIDIA_MODEL, PinnedNvidiaEvaluationGuard, RoundBudget, TaskStop
from evidence_identity import file_sha256 as file_sha
from .pilot import INTERVAL, POSITIONS
from .recorder import _usage_from_json, _usage_from_stream, recording_file

SCHEMA = "v192-nvidia-request-checkpoint/1"
FLOOR = 5_000_000_000


def sha(data):
    return hashlib.sha256(data).hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()


def retry_delay(header, number, *, now, jitter):
    if number not in (1, 2):
        raise ValueError("rate-limit retry allowance exhausted")
    floor = 0
    if header is not None:
        try:
            if header.isascii() and header.isdigit():
                floor = int(header)
            else:
                date = parsedate_to_datetime(header)
                if date.tzinfo is None:
                    raise ValueError
                floor = max(0, date.timestamp() - now)
        except (ValueError, TypeError, OverflowError) as exc:
            raise ValueError("unusable provider Retry-After") from exc
    if not math.isfinite(floor) or floor > 120 or not 0 <= jitter <= 1:
        raise ValueError("rate-limit wait exceeds the admitted bound")
    return min(120, max(floor, 30 * 2 ** (number - 1)) + 5 * jitter)


def tape_rows(directory):
    path = recording_file(directory / "provider_tape.jsonl")
    if path.exists():
        with (gzip.open(path) if path.suffix == ".gz" else path.open("rb")) as stream:
            for line in stream:
                if not line.endswith(b"\n"):
                    raise ValueError("incomplete provider recording")
                row = json.loads(line)
                if not isinstance(row, dict):
                    raise ValueError("expected a provider receipt")
                yield row


def valid_receipt(row, attempt):
    if not isinstance(row.get("response_raw"), str) or not isinstance(row.get("content_type"), str):
        raise ValueError("provider receipt has no usable payload")
    raw = row["response_raw"].encode()
    usage = (_usage_from_stream if "event-stream" in row["content_type"] else _usage_from_json)(raw)
    status = row["status"]
    if (row["request_sha256"] != attempt["body_sha256"] or sha(canonical(row["request"])) != attempt["request_json_sha256"]
            or sha(raw) != row.get("response_sha256")
            or row.get("budget_reservation") != attempt["key"] or type(status) is not int
            or not isinstance(usage, dict) or canonical(row.get("usage")) != canonical(usage)
            or any(type(usage.get(k)) is not int or usage[k] < 0 for k in ("prompt_tokens", "completion_tokens"))
            or ("credit" in usage and (type(usage["credit"]) not in (int, float) or usage["credit"] != 0))
            or usage["completion_tokens"] > attempt["max_tokens"] or not 100 <= status < 600):
        raise ValueError("receipt identity or bounded usage could not be reconciled")
    return {"status": status, "usage": usage, "response_sha256": row["response_sha256"],
            "row_sha256": sha(canonical(row)), "retry_after": row.get("retry_after")}


class RecoveryJournal:
    schema = SCHEMA
    position_limits = POSITIONS
    minimum_interval = INTERVAL
    source_kinds = {"independent_mock", "nvidia_free"}
    _change = RoundBudget._change

    def __init__(self, root):
        self.root = Path(root).resolve()
        self.path = self.root / "checkpoint.json"
        self.lock = FileLock(str(self.path) + ".lock")
        state = self.state
        if (state.get("schema") != self.schema or state.get("source_kind") not in self.source_kinds
                or set(state.get("positions", {})) != set(self.position_limits)):
            raise ValueError("a new-protocol checkpoint is required")

    @classmethod
    def create(cls, root, scope, *, source_kind):
        from workbench.artifacts import write_text_durable
        if source_kind not in cls.source_kinds:
            raise ValueError("unknown request source")
        root = Path(root)
        root.mkdir(mode=0o700, parents=False, exist_ok=False)
        state = {"schema": cls.schema, "scope": scope, "scope_sha256": sha(canonical(scope)),
                 "source_kind": source_kind, "created_at": time.time(), "blocked": None,
                 "campaign_generation": 0, "positions": {n: {"attempts": [], "terminal": None} for n in cls.position_limits},
                 "last_send": 0, "not_before": 0, "failures": {}}
        write_text_durable(root / "checkpoint.json", json.dumps(state))
        for name in cls.position_limits:
            (root / "tasks" / name).mkdir(parents=True)
        return cls(root)

    @property
    def state(self):
        return json.loads(self.path.read_bytes())

    @contextmanager
    def owner(self):
        with FileLock(str(self.root / "owner.lock"), timeout=0):
            yield

    def directory(self, name):
        if name not in self.position_limits:
            raise ValueError("position is outside the registered pilot")
        return self.root / "tasks" / name

    def completed(self, name):
        return bool(self.state["positions"][name]["terminal"])

    @staticmethod
    def _open(state, name):
        if state["blocked"]:
            raise BudgetStop(state["blocked"])
        if state["source_kind"] == "nvidia_free" and (state.get("owner_pid") != os.getppid()
                or state.get("paused_generation") == state["campaign_generation"]):
            raise BudgetStop("lost or paused host owner")
        if state["positions"][name]["terminal"]:
            raise TaskStop("position already terminal")

    def require_capacity(self, state, name):
        if len(state["positions"][name]["attempts"]) >= self.position_limits[name]:
            raise TaskStop("per-position admission cap reached")

    def admit(self, name, body, limit):
        if shutil.disk_usage(self.root).free < FLOOR:
            self.block("storage_floor", name)
            raise BudgetStop("storage_floor")
        with self._change() as state:
            self._open(state, name)
            attempts = state["positions"][name]["attempts"]
            if any(a["phase"] in ("admitted", "sent", "receipt") for a in attempts):
                raise BudgetStop("unreconciled active reservation")
            self.require_capacity(state, name)
            key = uuid4().hex
            attempts.append({"key": key, "body_sha256": sha(body), "request_json_sha256": sha(canonical(json.loads(body))),
                             "max_tokens": limit,
                             "phase": "admitted", "admitted_at": time.time()})
        return key

    @staticmethod
    def _attempt(state, name, key):
        attempts = state["positions"][name]["attempts"]
        if not attempts or attempts[-1]["key"] != key:
            raise ValueError("active reservation is foreign or stale")
        return attempts[-1]

    def send(self, name, key):
        while True:
            with self._change() as state:
                self._open(state, name)
                item = self._attempt(state, name, key)
                if item["phase"] != "admitted":
                    raise BudgetStop("request was already dispatched")
                now = time.time()
                delay = max(state["last_send"] + self.minimum_interval, state["not_before"]) - now
                if delay <= 0:
                    item.update(phase="sent", sent_at=now)
                    state["last_send"] = now
                    return
            time.sleep(min(delay, INTERVAL))

    def received(self, name, key, proof):
        with self._change() as state:
            item = self._attempt(state, name, key)
            if item["phase"] != "sent":
                raise ValueError("receipt did not follow an identified send")
            item.update(phase="receipt", receipt=proof, received_at=time.time())
            if proof["status"] == 429:
                self._backoff(state, name, item, proof)

    def _backoff(self, state, name, item, proof):
        if "retry" in item:
            return
        prior = state["positions"][name]["attempts"]
        n = 1
        for earlier in reversed(prior[:prior.index(item)]):
            if earlier.get("receipt", {}).get("status") != 429 or earlier["body_sha256"] != item["body_sha256"]:
                break
            n += 1
        now = time.time()
        try:
            delay = retry_delay(proof["retry_after"], n, now=now, jitter=random.SystemRandom().random())
        except ValueError:
            self._block(state, "rate_limit_bound", name, item)
            return
        item["retry"] = {"number": n, "delay_s": delay, "until": now + delay}
        state["not_before"] = max(state["not_before"], now + delay)

    def settled(self, name, key, usage):
        with self._change() as state:
            item = self._attempt(state, name, key)
            if item["phase"] != "receipt" or item["receipt"]["usage"] != usage:
                raise ValueError("accounting did not match the durable receipt")
            item.update(phase="settled", settled_at=time.time())

    def terminal(self, name, status, *, scored):
        candidate = {"status": status, "scored": scored, "record_sha256": file_sha(self.directory(name) / "record.json"),
                     "score_sha256": file_sha(self.directory(name) / "score.json")}
        with self._change() as state:
            pos = state["positions"][name]
            if pos["terminal"] is not None and pos["terminal"] != candidate:
                raise ValueError("position terminal evidence changed")
            if any(a["phase"] not in {"settled", "proved_unsent"} for a in pos["attempts"]):
                raise BudgetStop("unresolved usage cannot receive a terminal score")
            pos["terminal"] = candidate
            pos.setdefault("terminal_at", time.time())

    def ready(self, name):
        if self.state["source_kind"] != "nvidia_free":
            return
        with self._change() as state:
            self._open(state, name)
            state["ready"][name] = time.time()
        while True:
            state = self.state
            self._open(state, name)
            if set(state["ready"]) == set(state["cohort"]):
                return
            time.sleep(.1)

    @staticmethod
    def _block(state, kind, name, item=None, *, detail=None):
        state["blocked"] = state["blocked"] or kind
        if kind not in state["failures"]:
            summary = {"position": name, "phase": item["phase"] if item else None,
                       "body_sha256": item["body_sha256"] if item else None, "key": item["key"] if item else None,
                       "scope_sha256": state["scope_sha256"], **(detail or {})}
            state["failures"][kind] = {"id": kind, "observed_at": time.time(), "state": summary,
                                      "state_digest": sha(canonical(summary))}

    def block(self, kind, name, key=None):
        with self._change() as state:
            self._block(state, kind, name, self._attempt(state, name, key) if key else None)

    def divergence(self, name, key, observed):
        with self._change() as state:
            item = next(a for a in state["positions"][name]["attempts"] if a["key"] == key)
            self._block(state, "checkpoint_request_divergence", name, item, detail={"observed_body_sha256": observed})

    def failures(self):
        return list(self.state["failures"].values())

    def reconcile(self):
        """Run under the owner's lock with all previous worker leases acquired by the launcher."""
        with self._change() as state:
            for name, pos in state["positions"].items():
                directory = self.directory(name)
                try:
                    rows = tape_rows(directory)
                    seen = set()
                    for item in pos["attempts"]:
                        if item["key"] in seen:
                            raise ValueError("duplicate reservation")
                        seen.add(item["key"])
                        phase = item["phase"]
                        if phase in {"admitted", "proved_unsent"} and "sent_at" not in item:
                            item.update(phase="proved_unsent")
                            continue
                        row = next(rows, None)
                        if row is None:
                            self._block(state, "sent_without_receipt" if phase == "sent" else "receipt_mismatch", name, item)
                            continue
                        if phase not in {"sent", "receipt", "settled"} or "sent_at" not in item:
                            raise ValueError("receipt preceded dispatch")
                        proof = valid_receipt(row, item)
                        if "receipt" in item and item["receipt"] != proof:
                            raise ValueError("durable receipt changed")
                        item.update(phase="settled", receipt=proof)
                        item.setdefault("received_at", row["transport_ended_at"])
                        item.setdefault("settled_at", time.time())
                        if proof["status"] == 429:
                            self._backoff(state, name, item, proof)
                        elif proof["status"] != 200 or payload_error(row["response_raw"].encode()):
                            self._block(state, "provider_error", name, item)
                    if next(rows, None) is not None:
                        raise ValueError("tape has an unadmitted receipt")
                    terminal = pos["terminal"]
                    if terminal and (file_sha(directory / "record.json") != terminal["record_sha256"]
                                     or file_sha(directory / "score.json") != terminal["score_sha256"]):
                        raise ValueError("scoring evidence changed")
                except (KeyError, ValueError, OSError, EOFError, TypeError, zlib.error):
                    self._block(state, "receipt_mismatch", name)
            return not state["blocked"]

    def summary(self):
        state = self.state
        pos = state["positions"]
        items = [a for p in pos.values() for a in p["attempts"]]
        sent = sum("sent_at" in a for a in items)
        known = sum(a["phase"] == "settled" for a in items)
        confirmed = sum("receipt" in a for a in items)
        if state["source_kind"] == "independent_mock":
            real, lower, upper = 0, 0, 0
        else:
            lower, upper = confirmed, sent
            real = sent if lower == upper else None
        scored = sum(bool(p["terminal"] and p["terminal"]["scored"]) for p in pos.values())
        duplicate = sum(bool(p["terminal"] and p["terminal"]["scored"] and "sent_at" in a
                             and a["sent_at"] > p["terminal_at"]) for p in pos.values() for a in p["attempts"])
        return {"scope_sha256": state["scope_sha256"], "source_kind": state["source_kind"],
                "admissions": len(items), "sent_boundaries": sent, "known_usage_requests": known,
                "unknown_requests": sent - known, "scored_positions": scored,
                "terminal_positions": sum(bool(p["terminal"]) for p in pos.values()),
                "real_requests": real, "confirmed_real_requests": lower, "possible_real_requests": upper,
                "real_requests_per_scorable_position": {"numerator": real, "denominator": scored,
                                                         "ratio": real / scored if real is not None and scored else None},
                "duplicate_postscore_dispatches_in_journal": duplicate,
                "positions": {name: {"terminal": p["terminal"]["status"] if p["terminal"] else None,
                                     "scored": bool(p["terminal"] and p["terminal"]["scored"]),
                                     "admissions": len(p["attempts"]),
                                     "last_phase": p["attempts"][-1]["phase"] if p["attempts"] else None}
                              for name, p in pos.items()},
                "blocked": state["blocked"], "failures": list(state["failures"])}


def payload_error(raw):
    for entry in [raw, *(line[5:].strip() for line in raw.splitlines() if line.startswith(b"data:"))]:
        try:
            obj = json.loads(entry)
        except ValueError:
            continue
        if isinstance(obj, dict) and "error" in obj:
            return True
    return False


class RecoveryGuard(PinnedNvidiaEvaluationGuard):
    """Pinned NVIDIA client checks plus one campaign-wide atomic admission/usage ledger."""
    durable_receipts = True
    serial_coordinator = None
    overload_recovery = None

    @staticmethod
    def _check_checkpoint(journal):
        if journal.schema != SCHEMA:
            raise ValueError("the provider guard requires the four-position pilot checkpoint")

    def __init__(self, journal, name, config):
        self._check_checkpoint(journal)
        self.verify_config(config)
        if os.environ.get("WORKBENCH_EVAL_ACCEPT_UNKNOWN_USAGE") == "1":
            raise ValueError("unknown usage must stop the campaign")
        self.api_key = config.api_key
        self.journal, self.name = journal, name
        self.directory = journal.directory(name)
        self.previous = iter(tape_rows(self.directory))
        attempts = journal.state["positions"][name]["attempts"]
        self.settled_prefix = [a for a in attempts if a["phase"] == "settled"]
        self.remaining = len(self.settled_prefix)
        self.tool_monitor = None

    @property
    def state(self):
        return {"reason": self.journal.state["blocked"]}

    def stop(self, reason):
        self.journal.block("provider_profile_or_response", self.name)

    def check_request(self, request):
        self.journal._open(self.journal.state, self.name)
        super().check_request(request)

    async def wait_for_request_slot(self, abort_event=None):
        self.journal._open(self.journal.state, self.name)

    def reserve(self, body):
        try:
            obj = json.loads(body)
            effort, limit = obj["reasoning_effort"], obj["max_tokens"]
            if (obj.get("model") != NVIDIA_MODEL or "thinking" in obj or "max_completion_tokens" in obj
                    or type(limit) is not int or not (effort == "high" and 0 < limit <= 32768
                                                      or effort == "none" and limit == 8192)):
                raise ValueError
        except (KeyError, ValueError, TypeError) as exc:
            self.journal.block("request_profile", self.name)
            raise BudgetStop("unapproved model/reasoning/output profile") from exc
        return self.journal.admit(self.name, body, limit)

    def before_transport_send(self, key):
        self.journal.send(self.name, key)

    def previous_response(self, body):
        if self.tool_monitor:
            self.tool_monitor.poll()
        if not self.remaining:
            return None
        item = self.settled_prefix[-self.remaining]
        try:
            row = next(self.previous, None)
            if (not row or row["budget_reservation"] != item["key"]
                    or sha(canonical(row)) != item["receipt"]["row_sha256"]
                    or self.remaining == 1 and next(self.previous, None) is not None):
                raise ValueError("recording no longer matches the settled prefix")
        except (KeyError, ValueError, OSError, EOFError, TypeError, zlib.error) as exc:
            self.journal.block("receipt_mismatch", self.name)
            raise BudgetStop("provider receipt changed before replay") from exc
        if sha(body) != row["request_sha256"]:
            self.journal.divergence(self.name, row["budget_reservation"], sha(body))
            raise BudgetStop("request diverged while restoring a recorded response")
        self.remaining -= 1
        return httpx.Response(row["status"], headers={"content-type": row["content_type"]},
                              content=row["response_raw"].encode())

    def record_receipt(self, row):
        key = row["budget_reservation"]
        item = self.journal._attempt(self.journal.state, self.name, key)
        try:
            proof = valid_receipt(row, item)
        except ValueError as exc:
            self.journal.block("unknown_usage", self.name, key)
            raise BudgetStop("unknown usage") from exc
        self.journal.received(self.name, key, proof)

    def check_response(self, status, body):
        if status not in (200, 429) or status == 200 and payload_error(body):
            self.journal.block("provider_error", self.name)

    def settle(self, key, usage):
        self.journal.settled(self.name, key, usage)
        if self.journal.state["blocked"]:
            raise BudgetStop(self.journal.state["blocked"])

    def recover_complete_http_error(self, status, raw, key):
        pass

    def end_incomplete_stream_task(self, **kwargs):
        pass

    def recover_unanswered_transport_error(self, *, response, raw, sent, error, key):
        self.journal.block("sent_without_receipt", self.name, key)
        raise BudgetStop("sent_without_receipt")

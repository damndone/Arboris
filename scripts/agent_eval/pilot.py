"""One durable four-position campaign around the pinned NVIDIA evaluation guard."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import time

from filelock import FileLock

from .budget import BudgetStop, NVIDIA_BASE_URL, NVIDIA_MODEL, NVIDIA_PROVIDER_ID, PinnedNvidiaEvaluationGuard, RoundBudget, TaskStop
from .nvidia_serial import shared_pace
from .recorder import _usage_from_json


# Four independently recorded development positions, in launch order. The Auto
# cap matches the frozen sentinel. Each Ask position can cover its 15–25 old sends.
POSITIONS = {"binary_logit.goal.r1": 32, "panel_fe.specific.r1": 15,
             "binary_logit.open.r1": 32, "binary_logit.specific.r1": 32}
INTERVAL = 2.0


def check_runtime_settings(root):
    if os.environ.get("WORKBENCH_EVAL_ACCEPT_UNKNOWN_USAGE") == "1":
        raise ValueError("pilot requires stopping on unknown usage")
    if (os.environ.get("WORKBENCH_EVAL_SHARED_PACE") != str(Path(root).resolve() / "pace")
            or float(os.environ.get("WORKBENCH_EVAL_MIN_START_INTERVAL_S", 0)) != INTERVAL):
        raise ValueError("four positions require the same two-second campaign pace")


def _pending(state):
    return [k for k, v in state["attempts"].items() if v["outcome"] == "unsettled"]


class PilotCampaign:
    _change = RoundBudget._change

    def __init__(self, root):
        self.root = Path(root).resolve()
        self.path = self.root / "campaign.json"
        self.lock = FileLock(str(self.path) + ".lock")
        state = self.state
        if (state["schema"] != "nvidia-four-position-pilot/v1" or state["limits"] != POSITIONS
                or state["min_start_interval_s"] != INTERVAL or state["model"] != NVIDIA_MODEL
                or state["provider_id"] != NVIDIA_PROVIDER_ID or state["base_url"] != NVIDIA_BASE_URL):
            raise ValueError("pilot ledger scope changed")

    @classmethod
    def create(cls, root, *, bind_launcher=False):
        # Only the launcher creates this file, exclusively, before starting children.
        root = Path(root)
        initial = {"schema": "nvidia-four-position-pilot/v1", "limits": POSITIONS,
                   "min_start_interval_s": INTERVAL, "provider_id": NVIDIA_PROVIDER_ID,
                   "base_url": NVIDIA_BASE_URL, "model": NVIDIA_MODEL, "workers": {}, "ready": {}, "attempts": {},
                   "peak_inflight": 0, "stopped": False, "reason": None, "active_at_stop": []}
        if bind_launcher:
            initial["launcher_pid"] = os.getpid()
        with (root / "campaign.json").open("x") as stream:
            json.dump(initial, stream)
            stream.flush()
            os.fsync(stream.fileno())
        return cls(root)

    @property
    def state(self):
        return json.loads(self.path.read_bytes())

    @staticmethod
    def _stop(state, reason):
        if not state["stopped"]:
            state.update(stopped=True, reason=reason, active_at_stop=_pending(state), stopped_at=time.time())

    def stop(self, reason):
        with self._change() as state:
            self._stop(state, reason)

    def observe_worker_exit(self, name, pid, returncode):
        with self._change() as state:
            if state.get("launcher_pid") != os.getpid():
                raise ValueError("only the owning launcher can record a worker return code")
            if name not in POSITIONS or type(returncode) is not int or state["workers"].get(name, pid) != pid:
                raise ValueError("exit does not match a launched pilot worker")
            exits = state.setdefault("worker_exits", {})
            if name in exits:
                if (exits[name]["pid"], exits[name]["returncode"]) != (pid, returncode):
                    raise ValueError("observed worker exit changed")
                return
            exits[name] = {"pid": pid, "returncode": returncode, "at": time.time()}
            if returncode:
                self._stop(state, f"pilot worker {name} exited {returncode}")
            elif not (self.root / "tasks" / name / "record.json").is_file():
                self._stop(state, f"pilot worker {name} exited without a terminal record")

    def assert_open(self, state=None):
        state = self.state if state is None else state
        if state["stopped"]:
            raise BudgetStop(state["reason"])
        if "launcher_pid" in state and os.getppid() != state["launcher_pid"]:
            reason = "pilot worker lost its original launcher; preserve existing reservations and stop"
            self.stop(reason)
            raise BudgetStop(reason)

    def claim(self, name):
        if name not in POSITIONS:
            raise ValueError("unapproved pilot position")
        self.assert_open()
        with self._change() as state:
            if name in state["workers"]:
                self._stop(state, "pilot position already claimed; a worker cannot be restarted")
            if not state["stopped"]:
                state["workers"][name] = os.getpid()
            refusal = state["reason"]
        if refusal:
            raise BudgetStop(refusal)

    def wait_for_cohort(self, name):
        with self._change() as state:
            if state["workers"].get(name) != os.getpid():
                self._stop(state, "unrecognized worker at pilot readiness barrier")
            else:
                state["ready"][name] = time.time()
        while True:
            state = self.state
            self.assert_open(state)
            if len(state["ready"]) == len(POSITIONS):
                return
            time.sleep(0.1)

    def admit(self, name, key, request_sha256):
        # The per-position HTTP lease and shared pace run first. Recheck spacing
        # and stop together after those waits: adjacent OS wakeups can reorder.
        while True:
            self.assert_open()
            wait_s = 0
            with self._change() as state:
                attempts = state["attempts"]
                active = _pending(state)
                mine = [entry for entry in attempts.values() if entry["position"] == name]
                if (state["workers"].get(name) != os.getpid() or key in attempts or len(active) >= 4
                        or any(attempts[k]["position"] == name for k in active) or len(mine) >= POSITIONS[name]):
                    self._stop(state, "pilot reservation exceeds the admitted worker, position or request limit")
                if not state["stopped"]:
                    now = time.time()
                    wait_s = max(0, state.get("last_start", 0) + INTERVAL - now)
                    if not wait_s:
                        attempts[key] = {"position": name, "request_sha256": request_sha256, "admitted_at": now,
                                         "outcome": "unsettled", "pid": os.getpid()}
                        state.update(last_start=now, peak_inflight=max(state["peak_inflight"], len(active) + 1))
                refusal = state["reason"]
            if refusal:
                raise BudgetStop(refusal)
            if not wait_s:
                return
            time.sleep(min(wait_s, INTERVAL))

    def update_attempt(self, name, key, **changes):
        with self._change() as state:
            attempt = state["attempts"][key]
            if attempt["position"] != name or attempt["outcome"] != "unsettled":
                raise ValueError("pilot settlement does not match its active position")
            attempt.update(**changes)


class PilotGuard(PinnedNvidiaEvaluationGuard):
    """Keep each position's original HTTP reservation while sharing starts and stops."""

    def __init__(self, root, name, *, config):
        self.verify_config(config)
        check_runtime_settings(root)
        self.campaign = PilotCampaign(root)
        self.position = name
        self.campaign.claim(name)
        directory = self.campaign.root / "tasks" / name
        super().__init__(directory / "budget.json", config=config, serial_path=directory / "serial.json",
                         round_kind="m5-dev", request_limit=POSITIONS[name])

    @property
    def stopped(self):
        return self.campaign.state["stopped"] or super().stopped

    def stop(self, reason):
        self.campaign.stop(reason)
        super().stop(reason)

    async def wait_for_request_slot(self, abort_event=None):
        self.campaign.assert_open()
        if self.state["requests"] >= self.request_limit and not self.state["reservations"]:
            raise TaskStop("pilot position request limit reached with all usage accounted for")
        await super().wait_for_request_slot(abort_event)

    def reserve(self, body):
        try:
            check_runtime_settings(self.campaign.root)
        except ValueError as exc:
            self.stop(str(exc))
            raise BudgetStop(str(exc)) from exc
        self.campaign.assert_open()
        key = super().reserve(body)
        try:
            self.campaign.admit(self.position, key, hashlib.sha256(body).hexdigest())
        except BudgetStop:
            # The recorder has not entered its HTTP transport. Keep the local
            # reservation's identity and distinguish this case from unknown usage.
            with self._change() as state:
                state.setdefault("cancelled_before_send", {})[key] = state["reservations"].pop(key)
            self.close_request_slot()
            raise
        return key

    def close_request_slot(self):
        if self.serial_coordinator.held and self.state["reservations"]:
            self.campaign.stop("pilot request closed with unsettled usage")
        super().close_request_slot()

    def before_transport_send(self, key):
        try:
            self.campaign.assert_open()
        except BudgetStop:
            # Recheck at the last transport boundary: a peer may have stopped
            # the campaign after our admission but before our dispatch.
            with self._change() as state:
                state.setdefault("cancelled_before_send", {})[key] = state["reservations"].pop(key)
            self.campaign.update_attempt(self.position, key, outcome="cancelled_before_send",
                                         sent=False, ended_at=time.time())
            self.close_request_slot()
            raise

    def settle(self, key, usage):
        if not isinstance(usage, dict) or any(type(usage.get(field)) is not int or usage[field] < 0
                                              for field in ("prompt_tokens", "completion_tokens")):
            self.campaign.stop("NVIDIA missing or invalid token usage; unknown usage stops the pilot")
        super().settle(key, usage)
        self.campaign.update_attempt(self.position, key, outcome="known_usage", usage=usage, ended_at=time.time())

    def _keep_unknown(self, key, reason):
        self.stop("NVIDIA pilot requires stopping on unknown usage")
        raise BudgetStop(self.state["reason"])

    def recover_complete_http_error(self, status, raw, key):
        # Recorder invokes this for every completed exchange, after retaining its raw bytes.
        self.campaign.update_attempt(self.position, key, http_status=status, raw_sha256=hashlib.sha256(raw).hexdigest())

    def check_response(self, status, body):
        if status != 200:
            # A complete provider-supplied usage object still goes through the
            # pinned validator, including on requests already in flight at stop.
            if isinstance(_usage_from_json(body), dict):
                if status != 429:
                    self.campaign.stop(f"NVIDIA HTTP {status} with reported usage")
                return
            self.stop(f"NVIDIA HTTP {status} with unknown usage")
            raise BudgetStop(self.state["reason"])
        super().check_response(status, body)

    def recover_unanswered_transport_error(self, *, response, raw, sent, error, key):
        self.campaign.update_attempt(self.position, key, transport_error=type(error).__name__,
                                     http_status=response.status_code if response is not None else None,
                                     sent=sent, raw_sha256=hashlib.sha256(raw).hexdigest())
        shared_pace().hold_after_429()
        if sent:
            self.stop("NVIDIA transport interrupted after dispatch; unknown usage")
            raise BudgetStop(self.state["reason"])

    def release(self, key):
        # Recorder calls this only for its explicit pre-send ConnectError/ConnectTimeout.
        # It can call twice in that branch; only this exact terminal state is idempotent.
        item = self.campaign.state["attempts"][key]
        if item.get("sent") is not False or item["position"] != self.position:
            self.stop("pilot cannot release a dispatched or unrecognized reservation")
            raise BudgetStop(self.state["reason"])
        if item["outcome"] == "not_sent":
            return
        with self._change() as state:
            state.setdefault("connection_not_sent", {})[key] = state["reservations"].pop(key)
        self.campaign.update_attempt(self.position, key, outcome="not_sent", ended_at=time.time())
        self.close_request_slot()

    def unreachable(self, error):
        # The raw pre-send failure is already journaled. The normal product retry,
        # if any, needs another reservation, a fresh scope check and the shared cooldown.
        return

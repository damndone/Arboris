"""Explicit task overlap with one cross-process NVIDIA HTTP request at a time."""
import asyncio
from contextlib import contextmanager, nullcontext
import os
from pathlib import Path
import threading
import time
from uuid import uuid4

from filelock import FileLock, Timeout

from .budget import BudgetStop, NVIDIA_BASE_URL, NVIDIA_MODEL, NVIDIA_PROVIDER_ID, RoundBudget, nvidia_next_start


_paced_lock = threading.Lock()
_paced_s = [0.0]


def pacing_wait_s():
    """Seconds this process has slept so far waiting for its next permitted NVIDIA start."""
    with _paced_lock:
        return _paced_s[0]


class SharedStartPace:
    """Pace request starts across parallel lanes, each keeping its own serial ledgers.

    The account limit is per minute across every lane (NVIDIA: up to 40 rpm), so one file
    holds the next permitted start; 1.6 s apart is 37.5 rpm. 65 HTTP 429s in the 2026-10-28..30
    rounds came at 2-9 starts a minute, far below that, so a 429 is capacity rather than
    this account's rate: one lane's 429 also holds the others back instead of adding load.
    """

    MIN_INTERVAL_S = 1.6
    AFTER_429_S = 30.0

    def __init__(self, path, min_interval_s=None):
        self.path = Path(path)
        self.halt = Path(str(self.path) + '.stopped')
        self.throttle = Path(str(self.path) + '.retry-after')
        self.lock = FileLock(str(self.path) + '.lock')
        # A round sharing the account with other sessions may only start less often, never more.
        self.min_interval_s = max(self.MIN_INTERVAL_S, float(min_interval_s or 0))

    def _read(self):
        return float(self.path.read_text()) if self.path.exists() else 0.0

    def stop(self):
        """A stop is permanent for all lanes sharing this pace file."""
        with self.lock:
            if not self.halt.exists():
                self.halt.touch(mode=0o600, exist_ok=False)

    def require_open(self):
        if self.halt.exists():
            raise BudgetStop('NVIDIA shared dispatch stopped; no further request authorized')

    @contextmanager
    def admission(self, *, claim=None):
        """Serialize the actual start registration with stop, leaving the lock free during waits."""
        waited = 0.0
        while True:
            with self.lock:
                self.require_open()
                now = time.time()
                allowed = self._read()
                if allowed == claim:
                    allowed = float(self.throttle.read_text()) if self.throttle.exists() else 0.0
                if now >= allowed:
                    yield waited
                    return
            delay = min(allowed - now, 5.0)
            with _paced_lock:
                _paced_s[0] += delay
            start = time.monotonic()
            time.sleep(delay)
            waited += time.monotonic() - start

    def record_start(self):
        deadline = max(self._read(), time.time() + self.min_interval_s)
        self.path.write_text(str(deadline))
        return deadline

    def extend(self, earliest):
        with self.lock:
            if earliest > self._read():
                self.path.write_text(str(earliest))

    def wait_turn(self):
        with self.admission():
            self.record_start()

    def hold_after_429(self):
        with self.lock:
            retry = time.time() + self.AFTER_429_S
            self.throttle.write_text(str(retry))
            self.path.write_text(str(max(self._read(), retry)))


def shared_pace():
    path = os.environ.get('WORKBENCH_EVAL_SHARED_PACE')
    return SharedStartPace(path, os.environ.get('WORKBENCH_EVAL_MIN_START_INTERVAL_S')) if path else None


class NvidiaSerialCoordinator:
    """Keep the original single reservation/ticket rules across task processes.

    The HTTP lease survives the approved retry waits. A separate state lock lets
    queued senders observe stop without waiting for the HTTP lease. A dead
    owner's active state is evidence of an unknown request, never a free slot.
    """

    _change = RoundBudget._change

    def __init__(self, path):
        self.path = Path(path)
        self.pace = shared_pace()
        self.claim = None
        self.pending = None
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = FileLock(str(self.path) + '.lock')
        self.http_lock = FileLock(str(self.path) + '.http.lock', thread_local=False)
        self.owner = uuid4().hex
        self.held = False
        self.wait_s = self.queue_s = 0.0
        with self._change() as state:
            expected = {'schema': 'nvidia-shared-serial/v1', 'provider_id': NVIDIA_PROVIDER_ID,
                'base_url': NVIDIA_BASE_URL, 'model': NVIDIA_MODEL, 'min_start_interval_s': 2,
                'max_http_inflight': 1}
            if any(state.get(key) != value for key, value in expected.items()):
                raise ValueError('NVIDIA shared serial coordinator configuration changed')

    @property
    def state(self):
        if self.path.exists():
            import json
            return json.loads(self.path.read_text())
        return {'schema': 'nvidia-shared-serial/v1', 'provider_id': NVIDIA_PROVIDER_ID,
            'base_url': NVIDIA_BASE_URL, 'model': NVIDIA_MODEL, 'min_start_interval_s': 2,
            'max_http_inflight': 1, 'last_start': None, 'starts': [], 'active': None,
            'stopped': False, 'reason': None}

    @property
    def stopped(self):
        return self.state['stopped']

    def stop(self, reason):
        if self.pace:
            self.pace.stop()
        with self._change() as state:
            if not state['stopped']:
                state.update(stopped=True, reason=reason)

    async def acquire(self, abort_event=None):
        if self.held:
            if self.stopped:
                raise BudgetStop(self.state['reason'])
            if self.pace:
                self.pace.require_open()
            return
        queued = time.monotonic()
        try:
            while True:
                state = self.state
                if state['stopped']:
                    raise BudgetStop(state['reason'])
                if self.pace:
                    self.pace.require_open()
                if abort_event is not None and abort_event.is_set():
                    self.stop('NVIDIA queued request cancelled before send; no further request authorized')
                    raise BudgetStop(self.state['reason'])
                try:
                    self.http_lock.acquire(timeout=0)
                except Timeout:
                    await asyncio.sleep(0.1)
                    continue
                refused = None
                with self._change() as state:
                    if state['stopped']:
                        refused = state['reason']
                    elif state['active'] is not None:
                        refused = 'NVIDIA orphaned serial request; unknown usage cannot be reclaimed'
                        state.update(stopped=True, reason=refused)
                    else:
                        state['active'] = {'owner': self.owner, 'pid': os.getpid(),
                            'acquired_at': time.time(), 'reservation': None}
                if refused:
                    self.http_lock.release()
                    if self.pace:
                        self.pace.stop()
                    raise BudgetStop(refused)
                self.held = True
                return
        finally:
            self.queue_s = max(0.0, time.monotonic() - queued)
            self.wait_s += self.queue_s

    def record_start(self, *, reservation, round_ledger, request_sha256, not_before=0):
        if not self.held:
            self.stop('NVIDIA request has no shared serial HTTP lease')
            raise BudgetStop(self.state['reason'])
        pace = self.pace
        # The HTTP lease excludes other starts. Release the state lock while
        # sleeping so another process can publish stop during the rate wait.
        paced = 0.0
        while True:
            refused, delay = None, 0
            with (pace.admission() if pace else nullcontext(0.0)) as held, self._change() as state:
                paced += held
                if state['stopped']:
                    refused = state['reason']
                elif not state['active'] or state['active']['owner'] != self.owner:
                    refused = 'NVIDIA shared serial HTTP lease owner changed'
                    state.update(stopped=True, reason=refused)
                else:
                    delay = max(0, max(nvidia_next_start(state), not_before) - time.time())
                    if not delay:
                        entry = {'at': time.time(), 'owner': self.owner,
                            'queue_s': self.queue_s, 'pace_s': paced,
                            'reservation': reservation, 'round_ledger': str(round_ledger),
                            'request_sha256': request_sha256}
                        if pace:
                            self.claim = pace.record_start()
                        state['starts'].append(entry)
                        state['last_start'] = entry['at']
                        state['active'].update(entry)
            if refused:
                if pace:
                    pace.stop()
                raise BudgetStop(refused)
            if not delay:
                self.pending = reservation
                self.queue_s = 0.0
                return
            start = time.monotonic()
            time.sleep(delay)
            paced += time.monotonic() - start

    def _require_owner(self, state, reservation):
        active = state['active'] or {}
        if (not self.held or self.pending != reservation or active.get('owner') != self.owner
                or active.get('reservation') != reservation or not state['starts']
                or any(active.get(k) != state['starts'][-1].get(k)
                       for k in ('owner', 'reservation', 'round_ledger', 'request_sha256'))):
            raise BudgetStop('NVIDIA shared serial HTTP lease or reservation changed')

    def prepare_dispatch(self, reservation, digest):
        pace = self.pace
        with (pace.admission(claim=self.claim) if pace else nullcontext()):
            state = self.state
            if state['stopped']:
                raise BudgetStop(state['reason'])
            self._require_owner(state, reservation)
            if state['active'].get('request_sha256') != digest:
                raise BudgetStop('NVIDIA shared serial request changed before dispatch')
            if pace:
                pace.record_start()
                self.claim = None

    def confirm_dispatch(self, reservation, observation):
        bound = observation['dispatch_bound']
        if self.pace:
            self.pace.extend(bound + self.pace.min_interval_s)
        with self._change() as state:
            self._require_owner(state, reservation)
            state['starts'][-1].update(observation)
            state['last_dispatch_bound'] = max(state.get('last_dispatch_bound', 0), bound)
        self.pending = None

    def release(self, *, preserve_unknown=False):
        if not self.held:
            return
        try:
            if preserve_unknown and self.pace:
                self.pace.stop()
            if self.pending is not None and not preserve_unknown:
                self.confirm_dispatch(self.pending, {'dispatch_bound': time.time()})
            with self._change() as state:
                active = state['active']
                if active and active['owner'] == self.owner:
                    if preserve_unknown:
                        active['outcome'] = 'unknown; retained'
                        if not state['stopped']:
                            state.update(stopped=True, reason='NVIDIA serial request ended with unknown usage')
                    else:
                        state['active'] = None
                else:
                    state.update(stopped=True, reason='NVIDIA shared serial HTTP lease owner changed on release')
            if state['stopped'] and self.pace and not preserve_unknown:
                self.pace.stop()
        finally:
            self.held = False
            self.http_lock.release()

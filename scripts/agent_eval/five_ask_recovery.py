"""Exercise the five recorded Ask positions against the recovery journal without a live route."""
from agent_eval_v192_ask_pair_plan import CAP
from agent_eval_v192_sentinel import DEV, FIXED

from .recovery import RecoveryGuard, RecoveryJournal


class FiveAskMockJournal(RecoveryJournal):
    schema = "five-ask-mock-request-checkpoint/v1"
    source_kinds = {"independent_mock"}
    position_limits = {path.name: CAP for path in FIXED if path.parent == DEV}

    @classmethod
    def create(cls, root, scope, *, source_kind):
        expected = list(cls.position_limits.items())
        positions = [(p.get("name"), p.get("proposed_request_cap")) for p in scope.get("positions", [])]
        if (scope.get("schema") != "five-ask-offline-pair-plan/v1" or scope.get("status") != "proposed_only"
                or scope.get("authorized_new_requests") != 0 or scope.get("live_driver_commit") is not None
                or positions != expected or scope.get("proposed_total_request_cap") != sum(cls.position_limits.values())):
            raise ValueError("a five-position offline plan with zero authorized requests is required")
        return super().create(root, scope, source_kind=source_kind)


class _FiveAskFixtureGuard(RecoveryGuard):
    @staticmethod
    def _check_checkpoint(journal):
        if type(journal) is not FiveAskMockJournal or journal.state["source_kind"] != "independent_mock":
            raise ValueError("a five-position independent mock checkpoint is required")


def mock_transport(journal, name, receiver):
    """Connect the durable recorder to an in-process callback with fixture credentials."""
    import httpx
    from workbench.llm.config import LLMConfig

    from .budget import NVIDIA_BASE_URL, NVIDIA_MODEL, NVIDIA_PROVIDER_ID
    from .recorder import _RecordingTransport, _Tape

    config = LLMConfig(NVIDIA_BASE_URL, "fake", NVIDIA_MODEL, provider_id=NVIDIA_PROVIDER_ID,
                       reasoning_efforts=("none", "high"), reasoning_effort="high")
    guard = _FiveAskFixtureGuard(journal, name, config)
    tape = _Tape(journal.directory(name) / "provider_tape.jsonl", "record")
    return _RecordingTransport(tape, httpx.MockTransport(receiver), budget=guard)


def drill_worker(root, cut, name):
    """One fixture exchange in a killable process, delivered through the receiver's disk mailbox."""
    import asyncio
    import hashlib
    import json
    from pathlib import Path
    import time
    from uuid import uuid4

    import httpx
    from workbench.artifacts import write_text_durable
    from .budget import NVIDIA_BASE_URL, NVIDIA_MODEL

    root = Path(root)
    journal = FiveAskMockJournal(root)
    directory = journal.directory(name)
    if cut not in {"none", "before_send", "after_send", "after_receipt"}:
        raise ValueError("unrecognized drill cutoff")

    def stop_at(boundary):
        if cut == boundary:
            (root / ("cut-" + cut)).touch()
            while True:
                time.sleep(1)

    usage = {"prompt_tokens": 12, "completion_tokens": 3}

    def receiver(request):
        message = root / ("deliver-" + uuid4().hex)
        write_text_durable(message, hashlib.sha256(request.content).hexdigest())
        deadline = time.monotonic() + 15
        while not (root / ("ack-" + message.name)).exists():
            if time.monotonic() > deadline:
                raise TimeoutError("mock receiver did not acknowledge the delivery")
            time.sleep(.01)
        stop_at("after_send")
        return httpx.Response(200, json={"usage": usage})

    async def exchange():
        from unittest.mock import patch
        transport = mock_transport(journal, name, receiver)
        guard = transport.budget
        send, settle = guard.before_transport_send, guard.settle

        def before_send(key):
            stop_at("before_send")
            send(key)

        def after_receipt(key, observed):
            stop_at("after_receipt")
            settle(key, observed)

        request = httpx.Request("POST", NVIDIA_BASE_URL + "/chat/completions",
                                headers={"Authorization": "Bearer fake"},
                                json={"model": NVIDIA_MODEL, "reasoning_effort": "high", "max_tokens": 32,
                                      "messages": [{"role": "user", "content": name}]})
        async with transport:
            with patch.object(guard, "before_transport_send", before_send), patch.object(guard, "settle", after_receipt):
                response = await transport.handle_async_request(request)
        if response.status_code != 200 or response.json().get("usage") != usage:
            raise ValueError("mock reply did not match the expected receipt")

    with journal.owner():
        if not journal.reconcile():
            return 86
        if not journal.completed(name):
            asyncio.run(exchange())
            write_text_durable(directory / "record.json", json.dumps({"position": name, "status": "ran"}))
            write_text_durable(directory / "score.json", json.dumps({"position": name, "grader": "fixture"}))
            journal.terminal(name, "ran", scored=True)
    return 0

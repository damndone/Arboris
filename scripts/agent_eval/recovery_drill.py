"""Local product drill. A separate mock provider receives only digests over a disk mailbox."""
from __future__ import annotations

from collections import Counter
import json
import os
import subprocess
import sys
import time
from unittest.mock import patch
from uuid import uuid4

import httpx

from .pilot import POSITIONS
from workbench.jsonl_store import jsonl_lines

from .recovery import RecoveryGuard, RecoveryJournal, file_sha, sha


def fixture_response(tool_result):
    if not tool_result:
        delta = {"tool_calls": [{"index": 0, "id": "call_fixture", "type": "function",
                                "function": {"name": "inspect_operation_contract",
                                             "arguments": '{"unregistered_fixture_field":true}'}}]}
        finish = "tool_calls"
    else:
        delta, finish = {"content": "ANALYSIS COMPLETE"}, "stop"
    packets = [{"choices": [{"index": 0, "delta": delta, "finish_reason": None}]},
               {"choices": [{"index": 0, "delta": {}, "finish_reason": finish}]},
               {"choices": [], "usage": {"prompt_tokens": 20, "completion_tokens": 5}}]
    return "".join("data: " + json.dumps(p) + "\n\n" for p in packets) + "data: [DONE]\n\n"


def serve(root, journal_type=RecoveryJournal):
    from workbench.artifacts import write_text_durable
    if journal_type(root).state["source_kind"] != "independent_mock":
        raise ValueError("mock receiver requires an isolated fixture")
    box = root / "mailbox"
    while not (box / "shutdown").exists():
        for path in sorted(box.glob("request-*.json")):
            reply = box / path.name.replace("request-", "reply-")
            if not reply.exists():
                request = json.loads(path.read_bytes())
                with (box / "deliveries.jsonl").open("a") as stream:
                    stream.write(json.dumps(request) + "\n")
                    stream.flush()
                    os.fsync(stream.fileno())
                write_text_durable(reply, fixture_response(request["has_tool_result"]))
        time.sleep(.02)


def mailbox_receiver(root, name):
    from workbench.artifacts import write_text_durable
    box = root / "mailbox"
    def exchange(request):
        obj = json.loads(request.content)
        token = uuid4().hex
        info = {"position": name, "sha256": sha(request.content),
                "has_tool_result": any(m.get("role") == "tool" for m in obj.get("messages", []))}
        write_text_durable(box / ("request-" + token + ".json"), json.dumps(info))
        reply = box / ("reply-" + token + ".json")
        deadline = time.monotonic() + 15
        while not reply.exists():
            if time.monotonic() > deadline:
                raise TimeoutError("independent fixture did not reply")
            time.sleep(.02)
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=reply.read_bytes())
    return exchange


def mock_worker(root, name, cut, api):
    from workbench.artifacts import write_text_durable
    from workbench.llm.config import load_llm_config
    journal = RecoveryJournal(root)
    if journal.state["source_kind"] != "independent_mock":
        raise ValueError("mock process requires an independently marked fixture")
    exchange = mailbox_receiver(root, name)
    def stop_after_receipt(guard, key, usage):
        write_text_durable(root / "cut-ready", key)
        while True:
            time.sleep(1)
    with journal.owner(), api.offline(), patch.object(httpx, "AsyncHTTPTransport", lambda **_: httpx.MockTransport(exchange)):
        if not journal.reconcile():
            return 86
        if journal.completed(name):
            return 0
        with journal._change() as state:
            state["campaign_generation"] += 1
            generation = state["campaign_generation"]
        with patch.object(RecoveryGuard, "settle", stop_after_receipt if cut else RecoveryGuard.settle):
            api.run_position(journal, name, load_llm_config(), generation)
    return 0


def product_drill(root, api):
    import shutil
    from .failure_cases import publish_bundles, save
    if shutil.disk_usage(root.parent).free < api.pilot.FLOOR_BYTES + 220_000_000:
        raise ValueError("insufficient storage for the offline frozen-product drill")
    runtime = api.pilot.runtime_identity()
    journal = RecoveryJournal.create(root, {"candidate": api.pilot.git("rev-parse", "HEAD"),
        "permissions_sha256": sha(api.canonical(api.pilot.DENY)), "frozen_runtime": runtime},
        source_kind="independent_mock")
    sources = [api.SELF, *(api.ROOT / "scripts/agent_eval" / (name + ".py")
               for name in ("recovery", "recorder", "failure_cases", "recovery_drill", "pilot"))]
    save(root / "executed-sources.json", {str(p.relative_to(api.ROOT)): file_sha(p) for p in sources})
    (root / "mailbox").mkdir()
    command = [sys.executable, str(api.SELF)]
    server = subprocess.Popen([*command, "_probe_server", "--out", str(root)], cwd=api.ROOT)
    try:
        first = next(iter(POSITIONS))
        with (root / "cut-worker.log").open("x") as log:
            cut = subprocess.Popen([*command, "_probe_worker", "--out", str(root), "--position", first, "--cut"],
                                   cwd=api.ROOT, stdout=log, stderr=subprocess.STDOUT)
            try:
                deadline = time.monotonic() + 120
                while not (root / "cut-ready").is_file():
                    if cut.poll() is not None or time.monotonic() > deadline:
                        raise RuntimeError("frozen worker did not reach the durable receipt cutoff")
                    time.sleep(.05)
            finally:
                if cut.poll() is None:
                    cut.kill()
                cut.wait()
        returns = {}
        for name in POSITIONS:
            with (root / (name + ".log")).open("x") as log:
                code = subprocess.run([*command, "_probe_worker", "--out", str(root), "--position", name],
                                      cwd=api.ROOT, stdout=log, stderr=subprocess.STDOUT).returncode
            returns[name] = code
            if code:
                break
        counts = jsonl_lines((root / "mailbox/deliveries.jsonl").read_text())
        if all(journal.completed(n) for n in POSITIONS):
            for name in POSITIONS:
                subprocess.run([*command, "_probe_worker", "--out", str(root), "--position", name], cwd=api.ROOT, check=True)
        after = jsonl_lines((root / "mailbox/deliveries.jsonl").read_text())
        if after[:len(counts)] != counts:
            raise ValueError("independent receiver ledger changed")
        result = {**journal.summary(), "worker_returns": returns, "interrupted_worker_exit": cut.returncode,
                  "deliveries_by_position": {n: sum(json.loads(row)["position"] == n for row in after) for n in POSITIONS},
                  "deliveries_per_request_digest": {n: dict(Counter(json.loads(row)["sha256"] for row in after
                                                      if json.loads(row)["position"] == n)) for n in POSITIONS},
                  "receiver_log_sha256": sha(("\n".join(after) + "\n").encode()),
                  "duplicate_completed_requests": len(after) - len(counts) if all(journal.completed(n) for n in POSITIONS) else None}
        result["replays"] = publish_bundles(journal, api.replay_failure)
        api.publish(journal, {"baseline": api.pilot.baseline(api.pilot.DEFAULT_SOURCE),
                              "git_head": journal.state["scope"]["candidate"]})
        save(root / "drill.json", result)
        return result
    finally:
        (root / "mailbox/shutdown").touch()
        server.wait(timeout=15)

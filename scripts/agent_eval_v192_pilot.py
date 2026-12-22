"""Matched four-position NVIDIA development pilot. 'preflight' and 'report' are offline."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import hashlib
import hmac
import importlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import secrets
import statistics
import struct
import subprocess
import sys
import time

AE = Path(__file__).resolve().parents[1]
FROZEN = AE.parent / "eval-v191-frozen"
FROZEN_SHA = "de0dfba3bf3b3c4f92ffa75a43444e5decc4da98"
FROZEN_BACKEND = "85a3bd073a3f18d4e2faf693aee8e129c98c9e00"


def bind_frozen_product():
    """Choose the frozen package before importing any product or evaluation module."""
    sys.dont_write_bytecode = True
    sys.path[:0] = [str(FROZEN / "backend"), str(FROZEN / "scripts")]
    package = importlib.import_module("agent_eval")
    for name in ("recorder", "pilot"):
        full_name = f"agent_eval.{name}"
        path = AE / "scripts/agent_eval" / (name + ".py")
        spec = importlib.util.spec_from_file_location(full_name, path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[full_name] = module
        setattr(package, name, module)
        spec.loader.exec_module(module)


if __name__ == "__main__":
    bind_frozen_product()

from agent_eval.budget import BudgetStop, NVIDIA_BASE_URL, NVIDIA_MODEL, PinnedNvidiaEvaluationGuard, TaskStop
from agent_eval.pilot import INTERVAL, POSITIONS, PilotCampaign, PilotGuard
from agent_eval.tasks import dev_tasks
from evidence_identity import file_sha256 as digest
from agent_eval_v192_sentinel import AUTO, DEV, DEFAULT_SOURCE, MANIFEST, ROOT, open_tape, recording_path

DENY = {"deny": [{"class": "external"}, {"class": "high"}]}
FLOOR_BYTES = 5_000_000_000
ROUND_PARENT = ROOT / "local/agent-eval"
AUTO_ID = "panel_fe.specific.r1"
SERIAL_SHA = "31a812d5194efd140f36299a6c5e4331c4d2c5cf59e8559a4b7183c386aeb1c6"
AUTO_META_SHA = "9dec095504d9404cd9597133d4711edfdddb937830fe33f9d9312c1f548270f3"
AUTO_BUDGET_SHA = "1d6f1b6b7c275b26831a0ab2d335276a1246ece3e25c349d81fbe9c6171020ad"
AUTO_DATA_SHA = "3dcdf85d664c651545e78168cf43eba9d5cb6fb2b44d585630f4089790d99c2e"
ASK_META_SHA = "cc766cf100479fd4f053a0e270db14f197d90809cf5b66b2c6a7db63b0b2d7c7"
ASK_RUNNER_SHA = "a3b5bd79c45a7a7bb25ff30991602b753acb26e363652b2b73b3f1fe4d0f9505"


def pinned_json(path, expected):
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError(f"evidence digest changed for {path.name}")
    return json.loads(raw)


def directory_bytes(path):
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file() and not p.is_symlink())


def read_tape(path, expected=None, *, storage=None):
    result, h, content_bytes = [], hashlib.sha256(), 0
    with open_tape(path) as stream:
        for line in stream:
            h.update(line)
            content_bytes += len(line)
            row = json.loads(line)
            result.append({k: row[k] for k in ("at", "elapsed_s", "status", "usage", "request_sha256", "budget_reservation")}
                          | {k: row[k] for k in ("sent", "upstream_http_status", "transport_error",
                                                 "transport_entered_at", "transport_ended_at") if k in row})
    if expected is not None and h.hexdigest() != expected:
        raise ValueError("provider tape digest changed")
    if storage is not None:
        storage.update(tape_sha256=h.hexdigest(), tape_content_bytes=content_bytes,
                       tape_stored_bytes=path.stat().st_size,
                       tape_stored_sha256=digest(path) if path.suffix == ".gz" else h.hexdigest())
    return result


def summarize_rows(rows, starts):
    out = {"attempts": 0, "http_429": 0, "completed_200": 0, "unknown_usage": 0,
           "not_sent": 0, "transport_errors": 0, "prompt_tokens": 0, "completion_tokens": 0,
           "e2e_s": [], "post_admission_s": []}
    seen = set()
    for row in rows:
        key = row["budget_reservation"]
        out["attempts"] += 1
        start = None if starts is None else starts.get(key)
        if key in seen or starts is not None and (not start or start["request_sha256"] != row["request_sha256"]):
            raise ValueError("reservation/request identity is missing, repeated or changed")
        seen.add(key)
        usage = row["usage"]
        known = isinstance(usage, dict) and all(type(usage.get(k)) is int and usage[k] >= 0
                                                for k in ("prompt_tokens", "completion_tokens"))
        out["http_429"] += (row.get("upstream_http_status") or row["status"]) == 429
        not_sent = row.get("sent") is False
        out["not_sent"] += not_sent
        out["transport_errors"] += bool(row.get("transport_error"))
        out["unknown_usage"] += not known and not not_sent
        if known:
            out["prompt_tokens"] += usage["prompt_tokens"]
            out["completion_tokens"] += usage["completion_tokens"]
        if row["status"] == 200 and known:
            out["completed_200"] += 1
            out["e2e_s"].append(row["elapsed_s"])
            if start is not None:
                end = row["at"] + row["elapsed_s"]
                if not row["at"] <= start["admitted_at"] <= end + 0.0005:
                    raise ValueError("provider admission timestamp outside the recorded exchange")
                out["post_admission_s"].append(max(0.0, end - start["admitted_at"]))
    return out


def pool(metrics):
    return {key: ([v for m in metrics for v in m[key]] if isinstance(metrics[0][key], list)
                  else sum(m[key] for m in metrics)) for key in metrics[0]}


def position_input(source, name, pin):
    directory = source / pin["directory"]
    record = pinned_json(directory / "record.json", pin["record_sha256"])
    task = next(task for task in dev_tasks() if task.id == name.removesuffix(".r1"))
    if (record["task_id"] != task.id or record["prompt"] != task.prompt or record["seed_model"] != task.seed_model
            or record["seed"] != task.seed or record["repeat"] != 1 or record["transport"] != "headless"
            or record["suite"] != "dev" or record["language"] != task.language
            or json.loads((directory / "project/workbench/agent-permissions.json").read_bytes()) != DENY):
        raise ValueError(f"frozen development input changed for {name}")
    if name == AUTO_ID:
        dataset = directory / "panel_fe.csv"
        data_sha, mode = AUTO_DATA_SHA, "auto"
    else:
        group = "ask-r3" if task.id == "binary_logit.open" else "ask-r1"
        dataset = source / "m5-v191-9301f4ef-dev" / group / "tasks" / name / "binary_logit.csv"
        data_sha, mode = record["data_sha256"], "ask"
        if record["mode"] != mode or hashlib.sha256(task.prompt.encode()).hexdigest() != record["prompt_sha256"]:
            raise ValueError("frozen Ask mode or prompt digest changed")
    if digest(dataset) != data_sha:
        raise ValueError("registered synthetic CSV changed")
    return task, dataset, {"mode": mode, "seed": task.seed, "data_sha256": data_sha,
        "dataset": dataset.relative_to(source).as_posix(), "prompt_sha256": hashlib.sha256(task.prompt.encode()).hexdigest(),
        "record_sha256": pin["record_sha256"], "tape_sha256": pin["tape_sha256"],
        "source_directory": pin["directory"], "max_requests": POSITIONS[name]}


def pins():
    return {p["id"]: p for p in json.loads(MANIFEST.read_bytes())["positions"]}


def baseline(source):
    serial = pinned_json(source / DEV.parent / "serial.json", SERIAL_SHA)
    ask_meta = pinned_json(source / DEV.parent / "meta.json", ASK_META_SHA)
    if digest(source / DEV.parents[1] / "run.py") != ASK_RUNNER_SHA:
        raise ValueError("historical Ask launcher digest changed")
    auto_meta = pinned_json(source / AUTO.parent / "run_meta.json", AUTO_META_SHA)
    auto_budget = pinned_json(source / AUTO.parent / "budget.json", AUTO_BUDGET_SHA)
    if (ask_meta["git_head"] != auto_meta["git_head"] or (ask_meta["model"], auto_meta["model"]) != (NVIDIA_MODEL, NVIDIA_MODEL)
            or (ask_meta["reasoning_effort"], auto_meta["reasoning_effort"]) != ("high", "high")
            or (ask_meta["route"], auto_meta["provider"]["base_url"]) != (NVIDIA_BASE_URL, NVIDIA_BASE_URL)
            or ask_meta["min_start_interval_s"] != 75 or auto_meta["nvidia_free_endpoint"]["serial"] is not True):
        raise ValueError("historical configuration identity changed")
    starts = {v["reservation"]: {"admitted_at": v["at"], "request_sha256": v["request_sha256"]} for v in serial["starts"]}
    if len(starts) != len(serial["starts"]):
        raise ValueError("ambiguous historical serial starts")
    positions, intervals = {}, []
    pinned = pins()
    for name in POSITIONS:
        p = pinned[name]
        directory = source / p["directory"]
        _, _, position = position_input(source, name, p)
        rows = read_tape(recording_path(directory), p["tape_sha256"])
        if not rows or len(rows) != p["requests"]:
            raise ValueError("incomplete historical tape")
        measured = summarize_rows(rows, None if name == AUTO_ID else starts)
        positions[name] = {**position, "metrics": measured, "directory_bytes": directory_bytes(directory)}
        if name == AUTO_ID:
            if [charge["key"] for charge in auto_budget["charges"]] != [row["budget_reservation"] for row in rows]:
                raise ValueError("historical Auto budget charge order changed")
            last = rows[-1]
            positions[name]["last_admission"] = {"reservation": last["budget_reservation"],
                "admitted_at": auto_budget["last_start"], "e2e_s": last["elapsed_s"],
                "post_admission_s": last["at"] + last["elapsed_s"] - auto_budget["last_start"]}
            positions[name]["min_start_gap_s"] = min(b["at"] - a["at"] for a, b in zip(rows, rows[1:]))
        intervals.extend((row["at"] if name == AUTO_ID else starts[row["budget_reservation"]]["admitted_at"],
                          row["at"] + row["elapsed_s"]) for row in rows)
    intervals.sort()
    if any(first[1] > second[0] for first, second in zip(intervals, intervals[1:])):
        raise ValueError("recorded control positions overlap")
    all_metrics = pool([p["metrics"] for p in positions.values()])
    ask = pool([p["metrics"] for n, p in positions.items() if n != AUTO_ID])
    auto = positions[AUTO_ID]
    last_duration = auto["last_admission"]["post_admission_s"]
    unknown_auto = auto["metrics"]["e2e_s"][:-1]
    bounds = [statistics.median([*ask["post_admission_s"], last_duration, *v])
              for v in ([0.0] * len(unknown_auto), unknown_auto)]
    return {"git_head": ask_meta["git_head"], "ask_runner_sha256": ASK_RUNNER_SHA,
            "ask_meta_sha256": ASK_META_SHA, "auto_meta_sha256": AUTO_META_SHA, "historical_serial_sha256": SERIAL_SHA,
            "historical_auto_budget_sha256": AUTO_BUDGET_SHA, "positions": positions, "pooled": all_metrics,
            "exact_ask": ask, "pooled_post_admission_median_bounds_s": bounds}


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT, text=True).strip()


@contextmanager
def current_round_registry_path():
    """Put this checkout's evaluation package first, whichever product the driver bound."""
    path = str(AE / "scripts/agent_eval")
    sys.path.insert(0, path)
    try:
        yield
    finally:
        sys.path.remove(path)


def register_live_round(registry, args, *, out, tasks, mode, suite):
    """Register a live pilot round before its first request; refusal stops the launch."""
    entry = {"out": str(out), "label": out.name, "git_head": git("rev-parse", "HEAD"),
             "product_tree": {path: git("rev-parse", f"HEAD:{path}") for path in ("backend", "frontend")},
             "product_diff": registry.product_diff(AE),
             "tasks": sorted(tasks), "mode": mode, "suite": suite, "model": NVIDIA_MODEL,
             "route": "nvidia-free", "replay_round": None}
    try:
        return registry.register(AE, entry, reason=args.reason, compare_round=args.compare_round,
                                 repeat_reason=args.repeat_reason, paid_approval=args.paid_approval,
                                 panel=args.panel, panel_round=args.panel_round,
                                 exploratory_reason=args.exploratory_reason)
    except registry.RegistrationRefused as exc:
        raise SystemExit(f"round registration refused: {exc}") from exc


def pilot_mode():
    return "+".join(sorted({"auto" if name == AUTO_ID else "ask" for name in POSITIONS}))


def macho_payload(path, checkout):
    """Hash every byte except a validated worktree install name, UUID and code-signature payload."""
    raw = bytearray(path.read_bytes())
    if raw[:4] != b"\xcf\xfa\xed\xfe":
        raise ValueError("unexpected native dylib format")
    count = struct.unpack_from("<I", raw, 16)[0]
    cursor, install = 32, None
    for _ in range(count):
        command, size = struct.unpack_from("<II", raw, cursor)
        if command == 0xD:
            start = cursor + struct.unpack_from("<I", raw, cursor + 8)[0]
            end = raw.index(0, start, cursor + size)
            name = Path(raw[start:end].decode())
            install = name.relative_to(checkout).as_posix()
            raw[start:end] = bytes(end - start)
        elif command == 0x1B:
            raw[cursor + 8:cursor + size] = bytes(size - 8)
        elif command == 0x1D:
            start, length = struct.unpack_from("<II", raw, cursor + 8)
            if start + length != len(raw):
                raise ValueError("unexpected code signature layout")
            raw[start:] = bytes(length)
        cursor += size
    if not install:
        raise ValueError("native dylib has no release install name")
    return {"install_name_within_checkout": install, "payload_sha256": hashlib.sha256(raw).hexdigest()}


def loaded_native():
    from ctypes.util import dllist
    result = {}
    for file in dllist():
        path = Path(file).resolve()
        if path.is_relative_to(FROZEN / "local") and path.is_file():
            result[path.relative_to(FROZEN).as_posix()] = digest(path)
    return result


def runtime_identity():
    def frozen_git(*args):
        return subprocess.check_output(["git", "--no-optional-locks", *args], cwd=FROZEN, text=True).strip()
    if (frozen_git("rev-parse", "HEAD") != FROZEN_SHA or frozen_git("rev-parse", "HEAD:backend") != FROZEN_BACKEND
            or frozen_git("status", "--porcelain", "--untracked-files=all")):
        raise ValueError("frozen product checkout differs from the recorded de0dfba3 product")
    modules = {}
    for name in ("workbench", "workbench.app", "workbench.agent.model", "workbench.llm.config", "workbench.llm.client",
                 "evidence_identity", "agent_eval_run", "agent_eval.runner", "agent_eval.tasks", "agent_eval.dgps", "agent_eval.nvidia_serial",
                 "agent_eval.budget", "agent_eval.recorder", "agent_eval.pilot"):
        product = name not in {"agent_eval.recorder", "agent_eval.pilot"}
        parent = FROZEN if product else AE
        module = importlib.import_module(name)
        path = Path(module.__file__).resolve()
        if not path.is_relative_to(parent):
            raise ValueError(f"incorrect product or driver origin for {name}")
        modules[name] = {"checkout": "frozen" if product else "AE", "path": path.relative_to(parent).as_posix(),
                         "sha256": digest(path)}
    native = {}
    for path in sorted((FROZEN / "local").glob("native-*/build-manifest*.json")):
        manifest = json.loads(path.read_bytes())
        rel = path.relative_to(FROZEN)
        sibling = DEFAULT_SOURCE.parents[1] / rel
        other = json.loads(sibling.read_bytes()) if sibling.is_file() else {}
        for filename, expected in manifest["artifacts"].items():
            binary = path.parent / filename
            if not binary.resolve().is_relative_to(path.parent) or digest(binary) != expected:
                raise ValueError("frozen native artifact changed")
            entry = {
                "binary_sha256": expected, "manifest_sha256": digest(path), "source_sha256": manifest["source_sha256"],
                "archive_checkout_source_sha256": other.get("source_sha256"),
                "archive_checkout_manifest_binary_sha256": other.get("artifacts", {}).get(filename),
                "archive_checkout_binary_sha256": digest(sibling.parent / filename) if (sibling.parent / filename).is_file() else None}
            if binary.suffix == ".dylib" and entry["archive_checkout_binary_sha256"] != expected:
                entry["frozen_macho"] = macho_payload(binary, FROZEN)
                entry["archive_macho"] = macho_payload(sibling.parent / filename, DEFAULT_SOURCE.parents[1])
                if entry["frozen_macho"] != entry["archive_macho"] or entry["source_sha256"] != entry["archive_checkout_source_sha256"]:
                    raise ValueError("native execution payload differs across frozen and archive checkouts")
            native[str(binary.relative_to(FROZEN))] = entry
    return {"product_commit": FROZEN_SHA, "product_backend_tree": FROZEN_BACKEND, "modules": modules,
            "native_artifacts": native}


def product_identity():
    return {"git_head": git("rev-parse", "HEAD"), "driver_sha256": digest(Path(__file__)),
            "frozen_runtime": runtime_identity()}


def provider_profile(config):
    if os.environ.get("WORKBENCH_EVAL_ACCEPT_UNKNOWN_USAGE") == "1":
        raise ValueError("permissive unknown usage override is set")
    PinnedNvidiaEvaluationGuard.verify_config(config)
    settings = {k: getattr(config, k) for k in ("provider_id", "base_url", "model", "data_location",
                "reasoning_efforts", "context_window_tokens", "context_limit_tokens", "timeout_s", "supports_vision")}
    settings.update(effective_reasoning="high", stop_on_unknown_usage=True, minimum_start_interval_s=INTERVAL)
    encoded = json.dumps(settings, sort_keys=True, separators=(",", ":")).encode()
    return {"settings": settings, "sha256": hashlib.sha256(encoded).hexdigest()}


def preflight(source):
    from workbench.llm.config import load_llm_config
    config = load_llm_config()
    profile = provider_profile(config)
    reference = baseline(source)
    estimate = sum(2 * (p["directory_bytes"] * p["max_requests"] // p["metrics"]["attempts"] + 1)
                   for p in reference["positions"].values())
    parent = next(p for p in (ROUND_PARENT, *ROUND_PARENT.parents) if p.is_dir())
    free = min(shutil.disk_usage(ROOT).free, shutil.disk_usage(parent).free)
    if free < FLOOR_BYTES + estimate:
        raise ValueError("not enough space for the pilot above the five-GB floor")
    return {**product_identity(), "provider_profile": profile,
            "source": "frozen v1.9.1 development sentinel", "provider_id": config.provider_id,
            "url": config.base_url + "/chat/completions", "model": config.model, "reasoning": "high",
            "free_listed_only": True, "billing": "no paid route; missing provider credit is unverified",
            "permissions": DENY, "max_requests": sum(POSITIONS.values()), "min_start_interval_s": INTERVAL,
            "max_http_inflight": 4, "estimated_bytes": estimate, "free_bytes": free, "floor_bytes": FLOOR_BYTES,
            "baseline": reference}


def dump(path, obj):
    from workbench.artifacts import write_text_durable
    write_text_durable(path, json.dumps(obj, ensure_ascii=False, indent=2) + "\n")


def offline_probe(root, source):
    """Exercise the actual frozen client and pinned recorder with four local HTTP fixtures."""
    import asyncio
    import socket
    from unittest.mock import patch

    import httpx
    from agent_eval.budget import NVIDIA_PROVIDER_ID
    from agent_eval.recorder import provider_tape
    from workbench.egress import egress_project
    from workbench.llm.client import async_chat_completion
    from workbench.llm.config import LLMConfig
    from workbench.projects import create_project

    identity = runtime_identity()
    root.mkdir(mode=0o700, exist_ok=False)
    campaign = PilotCampaign.create(root)
    config = LLMConfig(NVIDIA_BASE_URL, "offline-fixture", NVIDIA_MODEL, provider_id=NVIDIA_PROVIDER_ID,
                       reasoning_efforts=("none", "high"), reasoning_effort="high")
    def reject_network(*args, **kwargs):
        raise AssertionError("offline probe attempted a network connection")
    def fixture(request):
        return httpx.Response(200, json={"model": NVIDIA_MODEL, "choices": [{"index": 0, "finish_reason": "stop",
            "message": {"role": "assistant", "content": "offline fixture"}}],
            "usage": {"prompt_tokens": 4, "completion_tokens": 2}})
    settings = {"WORKBENCH_EVAL_SHARED_PACE": str(root / "pace"), "WORKBENCH_EVAL_MIN_START_INTERVAL_S": str(INTERVAL)}
    with patch.dict(os.environ, settings), patch.object(socket, "getaddrinfo", reject_network), patch.object(socket.socket, "connect", reject_network), patch.object(
            httpx, "AsyncHTTPTransport", lambda **opts: httpx.MockTransport(fixture)):
        for name, pin in ((n, pins()[n]) for n in POSITIONS):
            task, _, _ = position_input(source, name, pin)
            guard = PilotGuard(root, name, config=config)
            project = create_project(guard.path.parent, "project")
            dump(project.root / "workbench/agent-permissions.json", DENY)
            with egress_project(project.root), provider_tape(guard.path.parent / "provider_tape.jsonl", budget=guard) as tape:
                tape.context = {"task": name, "offline_fixture": True}
                asyncio.run(async_chat_completion([{"role": "user", "content": task.prompt}], config))
    summary = {"runtime": identity, "remote_requests": 0, "attempts": len(campaign.state["attempts"]),
               "outcomes": {a["position"]: a["outcome"] for a in campaign.state["attempts"].values()}}
    dump(root / "probe.json", summary)
    return summary


def verify_worker_scope(root, source, name):
    from workbench.llm.config import load_llm_config

    path = root / "preflight.json"
    if (root.parent != ROUND_PARENT.resolve() or not root.name.startswith("v192-a02-") or not path.is_file()
            or source.resolve() != DEFAULT_SOURCE.resolve() or name not in POSITIONS):
        raise ValueError("worker lacks the approved four-position preflight")
    p = json.loads(path.read_bytes())
    config = load_llm_config()
    challenge = os.environ.get("WORKBENCH_A02_CHALLENGE", "")
    proof = os.environ.get("WORKBENCH_A02_ACCOUNT_BINDING", "")
    if (not challenge or not proof or not hmac.compare_digest(proof, hmac.new(challenge.encode(), config.api_key.encode(),
            "sha256").hexdigest()) or provider_profile(config)["sha256"] != p["provider_profile"]["sha256"]):
        raise ValueError("worker provider differs from the launcher's pinned account or settings")
    if (any(p.get(k) != v for k, v in product_identity().items())
            or p.get("permissions") != DENY or p.get("model") != NVIDIA_MODEL
            or list(p["baseline"]["positions"]) != list(POSITIONS)
            or p["baseline"]["positions"][name]["max_requests"] != POSITIONS[name]
            or git("status", "--porcelain", "--untracked-files=all")):
        raise ValueError("pilot worker preflight candidate or scope changed")


def position_policy(mode, language):
    from agent_eval.runner import Policy

    if mode == "auto":
        return Policy(mode=mode, language=language, execution_policy="auto_read_only", max_nudges=2, max_wall_s=1200)
    return Policy(mode=mode, language=language)


def collect_worker_exits(workers, record):
    """Leave every unrecorded child in its owner's drain set."""
    while workers:
        for name, proc in list(workers.items()):
            code = proc.poll()
            if code is not None:
                record(name, proc.pid, code)
                del workers[name]
        if workers:
            time.sleep(.2)


def worker(root, name, source):
    from agent_eval_v192_state import worker_state_dirs
    os.environ.update(worker_state_dirs(root / "tasks" / name))
    from agent_eval.recorder import provider_tape
    from agent_eval.runner import run_conversation
    from agent_eval_run import TestClient, _seed, app, create_project
    from workbench.llm.config import load_llm_config

    verify_worker_scope(root, source, name)
    campaign = PilotCampaign(root)
    directory = root / "tasks" / name
    task, dataset, spec = position_input(source, name, pins()[name])
    mode = spec["mode"]
    guard = PilotGuard(root, name, config=load_llm_config())
    record = {"task_id": task.id, "repeat": 1, "scenario": task.scenario.id, "variant": task.variant,
              "language": task.language, "transport": "headless", "suite": "dev", "prompt": task.prompt,
              "seed_model": task.seed_model, "native_loaded_before_setup": loaded_native(), **spec}
    start = time.monotonic()
    try:
        campaign.assert_open()
        if shutil.disk_usage(root).free < FLOOR_BYTES:
            raise BudgetStop("storage below five GB at position start")
        project = create_project(directory, "project")
        scope = project.root / "workbench/agent-permissions.json"
        scope.parent.mkdir(parents=True, exist_ok=True)
        with scope.open("x") as stream:
            json.dump(DENY, stream)
        run_id = _seed(project.root, dataset, task.seed_model)
        record.update(project_root=str(project.root), seed_run_id=run_id)
        policy = position_policy(mode, task.language)
        with TestClient(app, base_url="http://127.0.0.1", raise_server_exceptions=False) as client:
            campaign.wait_for_cohort(name)
            with provider_tape(directory / "provider_tape.jsonl", budget=guard) as tape:
                tape.context = {"task": name}
                record["conversation"] = run_conversation(client, project.root, run_id, task.prompt,
                    policy, progress_path=directory / "conversation-progress.json")
        record["status"] = "ran"
        if any(turn["status"] == "transport_error" for turn in record["conversation"]["turns"]):
            record["status"] = "harness_error"
            campaign.stop("product conversation returned a transport error")
    except TaskStop as exc:
        record.update(status="position_limit", error=str(exc))
    except BudgetStop as exc:
        campaign.stop(str(exc))
        record.update(status="round_budget_stopped", error=str(exc))
    except Exception as exc:
        campaign.stop(f"pilot worker failure: {type(exc).__name__}")
        record.update(status="harness_error", error=type(exc).__name__)
    finally:
        if guard.state["reservations"]:
            campaign.stop("pilot worker finished with outstanding provider usage")
        progress = directory / "conversation-progress.json"
        if "conversation" not in record and progress.is_file():
            record["conversation"] = json.loads(progress.read_bytes())
        record["native_loaded_at_end"] = loaded_native()
        record["elapsed_s"] = time.monotonic() - start
        dump(directory / "record.json", record)
    return 0 if record["status"] in {"ran", "position_limit"} else 86


def accounting(attempts, budget, rows):
    """Preserve all three sources, including reservations for which no tape was written."""
    pending = {k for k, a in attempts.items() if a["outcome"] == "unsettled"}
    known = {k: a["usage"] for k, a in attempts.items() if a["outcome"] == "known_usage"}
    local_pending = budget.get("reservations", {})
    charges = {c["key"]: c["usage"] for c in budget.get("charges", [])}
    unknown = sorted(pending | local_pending.keys())
    mismatches = set(known) ^ set(charges)
    mismatches.update(k for k in known.keys() & charges.keys() if known[k] != charges[k])
    mismatches.update(k for k in pending & local_pending.keys()
                      if attempts[k]["request_sha256"] != local_pending[k]["request_sha256"])
    mismatches.update(pending ^ local_pending.keys())
    return {"admitted": len(attempts), "known_usage": len(known), "unknown_usage": len(unknown),
            "recorded_exchanges": len(rows), "local_charges": len(charges),
            "local_reservations": len(local_pending), "unsettled_reservations": unknown,
            "ledger_mismatches": sorted(mismatches)}


def per_minute(timestamps):
    return max((sum(t <= s < t + 60 for s in timestamps) for t in timestamps), default=0)


def report(root):
    state = PilotCampaign(root).state
    result, unrecorded, intervals, dispatches = {}, [], [], []
    for name in POSITIONS:
        directory = root / "tasks" / name
        plain = directory / "provider_tape.jsonl"
        storage = {"tape_sha256": None, "tape_content_bytes": 0, "tape_stored_bytes": 0, "tape_stored_sha256": None}
        rows = (read_tape(recording_path(directory), storage=storage)
                if plain.is_file() or plain.with_suffix(".jsonl.gz").is_file() else [])
        attempts = {key: item for key, item in state["attempts"].items() if item["position"] == name}
        serial_file = directory / "serial.json"
        local = json.loads(serial_file.read_bytes())["starts"] if serial_file.is_file() else []
        serial = {r["reservation"]: {"admitted_at": r["at"], "request_sha256": r["request_sha256"]} for r in local}
        if len(serial) != len(local):
            raise ValueError("duplicate local serial reservation")
        measured = summarize_rows(rows, serial)
        aggregate = summarize_rows(rows, attempts)
        recorded = {r["budget_reservation"] for r in rows}
        unrecorded.extend(sorted(set(attempts) - recorded))
        for r in rows:
            a = attempts[r["budget_reservation"]]
            if a["outcome"] == "known_usage" and a["usage"] != r["usage"]:
                raise ValueError("tape and campaign usage disagree")
            entered = r["transport_entered_at"]
            end = r["transport_ended_at"]
            if not a["admitted_at"] <= entered <= end:
                raise ValueError("transport timing does not match campaign admission")
            dispatches.append(entered)
            if r["status"] > 0:
                intervals.append((entered, end))
        ledger = directory / "budget.json"
        budget = json.loads(ledger.read_bytes()) if ledger.is_file() else {}
        result[name] = {"metrics": measured, "attempts_admitted": len(attempts),
                        "accounting": accounting(attempts, budget, rows),
                        "post_campaign_admission_s": aggregate["post_admission_s"],
                        "directory_bytes": directory_bytes(directory), **storage,
                        "status": (json.loads((directory / "record.json").read_bytes())["status"]
                                   if (directory / "record.json").exists() else "no_terminal_record")}
    peak = max((sum(a <= t < b for a, b in intervals) for t, _ in intervals), default=0)
    minute = per_minute(dispatches)
    admissions = sorted(v["admitted_at"] for v in state["attempts"].values())
    return {"positions": result, "pooled": pool([p["metrics"] for p in result.values()]), "stopped": state["stopped"],
            "accounting": pool([p["accounting"] for p in result.values()]),
            "max_admissions_per_60s": per_minute(admissions),
            "min_admission_gap_s": min((b - a for a, b in zip(admissions, admissions[1:])), default=None),
            "reason": state["reason"], "peak_inflight": state["peak_inflight"],
            **({"worker_exits": state["worker_exits"]} if "worker_exits" in state else {}),
            "max_recorded_http_overlap": peak, "max_transport_dispatches_per_60s": minute,
            "active_at_stop": state["active_at_stop"], "admitted_without_tape": unrecorded,
            "still_unsettled": [k for k, a in state["attempts"].items() if a["outcome"] == "unsettled"],
            "campaign_sha256": digest(root / "campaign.json")}


def distribution(values):
    if not values:
        return {"n": 0, "median_s": None}
    return {"n": len(values), "median_s": statistics.median(values), "min_s": min(values), "max_s": max(values)}


def arm_summary(arm):
    def describe(m):
        return {k: v for k, v in m.items() if not isinstance(v, list)} | {
            "end_to_end": distribution(m["e2e_s"]), "post_admission": distribution(m["post_admission_s"]),
            "429_denominator_attempts": m["attempts"], "429_denominator_sent": m["attempts"] - m["not_sent"]}
    positions = {n: describe(p["metrics"]) for n, p in arm["positions"].items()}
    medians = [p["end_to_end"]["median_s"] for p in positions.values()]
    asks = pool([p["metrics"] for n, p in arm["positions"].items() if n != AUTO_ID])
    return {"pooled": describe(arm["pooled"]), "matched_ask": describe(asks), "positions": positions,
            "equal_position_median_e2e_s": statistics.median(medians) if all(v is not None for v in medians) else None}


def comparison(reference, candidate):
    old, new = arm_summary(reference), arm_summary(candidate)
    bounds = reference["pooled_post_admission_median_bounds_s"]
    comparable = (not candidate["stopped"] and not candidate["admitted_without_tape"] and not candidate["still_unsettled"]
                  and not candidate["accounting"]["unknown_usage"] and not candidate["accounting"]["ledger_mismatches"]
                  and candidate["max_recorded_http_overlap"] == 4 and candidate["max_transport_dispatches_per_60s"] <= 30
                  and not new["pooled"]["unknown_usage"] and not new["pooled"]["transport_errors"]
                  and all((p["status"] == "ran" or n == AUTO_ID and p["status"] == "position_limit"
                           and p["metrics"]["attempts"] == POSITIONS[n]) and p["metrics"]["completed_200"]
                          for n, p in candidate["positions"].items()))
    assessment = "insufficient_evidence"
    if new["pooled"]["http_429"] > old["pooled"]["http_429"]:
        assessment = "observed_more_429"
    elif comparable:
        new_median = new["pooled"]["post_admission"]["median_s"]
        if (new_median > bounds[1]
                or new["matched_ask"]["post_admission"]["median_s"] > old["matched_ask"]["post_admission"]["median_s"]):
            assessment = "observed_longer_requests"
        elif new_median <= bounds[0]:
            assessment = "observed_nonincrease_for_review"
    return {"historical": old, "candidate": new, "historical_pooled_post_admission_median_bounds_s": bounds,
            "assessment": assessment}


def launch(root, source, candidate):
    if root.exists():
        raise FileExistsError("pilot output already exists; it cannot be relaunched or reclaimed")
    from agent_eval_run import _hold_machine_awake
    from workbench.llm.config import load_llm_config

    plan = preflight(source)
    if candidate != plan["git_head"] or git("status", "--porcelain", "--untracked-files=all"):
        raise ValueError("the exact candidate must be clean before live dispatch")
    if root.parent != ROUND_PARENT.resolve() or not root.name.startswith("v192-a02-"):
        raise ValueError("pilot output must be a new v192-a02-* root in local/agent-eval")
    if source.resolve() != DEFAULT_SOURCE.resolve():
        raise ValueError("live dispatch requires the registered local sentinel inputs")
    pace = os.environ.get("WORKBENCH_EVAL_SHARED_PACE")
    if pace and Path(pace).resolve() != root / "pace":
        raise ValueError("pilot would replace a different active shared NVIDIA pace")
    root.parent.mkdir(parents=True, exist_ok=True)
    root.mkdir(mode=0o700, exist_ok=False)
    dump(root / "preflight.json", plan)
    campaign = PilotCampaign.create(root, bind_launcher=True)
    challenge = secrets.token_hex(32)
    account = hmac.new(challenge.encode(), load_llm_config().api_key.encode(), "sha256").hexdigest()
    env = {**os.environ, "WORKBENCH_A02_CHALLENGE": challenge, "WORKBENCH_A02_ACCOUNT_BINDING": account,
           "PYTHONDONTWRITEBYTECODE": "1", "WORKBENCH_EVAL_SHARED_PACE": str(root / "pace"),
           "WORKBENCH_EVAL_MIN_START_INTERVAL_S": str(INTERVAL)}
    children = {}
    _hold_machine_awake()
    try:
        for name in POSITIONS:
            with (root / (name + ".log")).open("x") as log:
                children[name] = subprocess.Popen([sys.executable, str(Path(__file__).resolve()), "_worker",
                    "--out", str(root), "--position", name, "--source", str(source)], cwd=ROOT, env=env,
                    stdout=log, stderr=subprocess.STDOUT)
        collect_worker_exits(children, campaign.observe_worker_exit)
    finally:
        if children:
            campaign.stop("pilot launcher interrupted; preserve and drain all in-flight reservations")
            for name, proc in children.items():
                campaign.observe_worker_exit(name, proc.pid, proc.wait())
        try:
            result = report(root)
            result["comparison"] = comparison(plan["baseline"], result)
        except (KeyError, ValueError, OSError) as exc:
            campaign.stop("pilot accounting could not be reconciled")
            result = {"stopped": True, "accounting_error": str(exc), "assessment": "insufficient_evidence"}
        dump(root / "result.json", result)
    return 86 if campaign.state["stopped"] else 0


def main():
    with current_round_registry_path():
        import round_registry
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("inspect-runtime", "probe", "preflight", "run", "report", "_worker"))
    round_registry.add_registry_arguments(parser)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    parser.add_argument("--candidate")
    parser.add_argument("--position", choices=POSITIONS)
    args = parser.parse_args()
    if args.command == "inspect-runtime":
        print(json.dumps(runtime_identity(), ensure_ascii=False, indent=2))
        return 0
    if args.command == "preflight":
        print(json.dumps(preflight(args.source.resolve()), ensure_ascii=False, indent=2))
        return 0
    if args.out is None:
        parser.error("--out is required for this command")
    root = args.out.resolve()
    if args.command == "probe":
        print(json.dumps(offline_probe(root, args.source.resolve()), ensure_ascii=False, indent=2))
        return 0
    if args.command == "run":
        if root.exists():
            raise FileExistsError("pilot output already exists; it cannot be relaunched or reclaimed")
        register_live_round(round_registry, args, out=root, tasks=[name.removesuffix(".r1") for name in POSITIONS],
                            mode=pilot_mode(), suite="dev")
        return launch(root, args.source.resolve(), args.candidate)
    if args.command == "_worker":
        if args.position is None:
            parser.error("--position is required for a worker")
        return worker(root, args.position, args.source.resolve())
    result = report(root)
    plan = json.loads((root / "preflight.json").read_bytes())
    result["comparison"] = comparison(plan["baseline"], result)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

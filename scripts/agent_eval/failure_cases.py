"""Publish redacted first-failure packets and replay their frozen product or transport cut."""
from __future__ import annotations

from datetime import datetime
import hashlib
import json
from pathlib import Path
import shlex
import time

from workbench.jsonl_store import jsonl_lines

from .recovery import canonical, file_sha, sha, tape_rows, valid_receipt

CLI = "scripts/agent_eval_v192_recover.py"


def save(path, value):
    from workbench.artifacts import write_text_durable
    write_text_durable(path, json.dumps(value, sort_keys=True, ensure_ascii=False, indent=2) + "\n")


def outcomes(record):
    """Retain only tool contract names, classes and argument digests in a shareable packet."""
    from agent_eval_v192_sentinel import refusal_cause
    calls = {}
    seen = set()
    result = []
    entries = (record.get("conversation") or {}).get("entries", [])
    for i, entry in enumerate(entries):
        payload = entry.get("payload") or {}
        if entry.get("entry_type") != "message":
            continue
        if payload.get("role") == "assistant":
            for call in payload.get("tool_calls") or []:
                calls[call["tool_call_id"]] = (i, call)
        if payload.get("role") != "tool" or payload.get("tool_call_id") in seen:
            continue
        seen.add(payload.get("tool_call_id"))
        call_entry, call = calls.get(payload.get("tool_call_id"), (None, {}))
        raw = json.loads(payload.get("content") or "{}")
        tool = payload.get("name") or "unknown"
        # An arbitrary model string never becomes shareable label text.
        if tool not in {"inspect_data_schema", "inspect_operation_contract", "inspect_result_summary",
                        "inspect_analysis_completion", "inspect_plan", "update_plan", "run_operation",
                        "calculate", "plan_analysis", "inspect_model", "read_file"}:
            tool = "other"
        kind = "ok"
        if raw.get("ok") is not True:
            try:
                kind = refusal_cause(raw)
            except (KeyError, IndexError, ValueError, TypeError):
                code = raw.get("error")
                kind = (code if code in ("invalid_tool_arguments", "initial_plan_tool_not_offered", "permission_denied",
                                         "tool_not_found", "stale_context", "operation_failed")
                        else "other_refusal_" + sha(canonical(code or "unclassified"))[:12])
        result.append({"tool": tool, "class": kind, "ok": raw.get("ok") is True, "entry": i,
                       "input_entry": call_entry, "input_sha256": sha(canonical(call.get("arguments"))) if call else None,
                       "result_sha256": sha(canonical(raw))})
    return result


def register(journal, name, index, event, source, when):
    code = "tool_" + event["class"]
    with journal._change() as state:
        if code in state["failures"]:
            return
        policy_binding = state["scope"].get("permissions_sha256")
        if journal.schema == "public-qr-single-ask/v1" and "plan" in state["scope"]:
            policy_binding = sha(canonical(state["scope"]["plan"]["policy"]))
        checkpoint = {"position": name, "index": index, "expected": event, "source": source,
                      "scope_sha256": state["scope_sha256"], "input_source": "registered_product_transcript",
                      "policy_binding": policy_binding}
        state["failures"][code] = {"id": code, "state": checkpoint, "state_digest": sha(canonical(checkpoint)),
                                  "replay_command": command(journal, code, journal.root / "replays" / code / "manual-replay"),
                                  "original_failure": {"tool_result": index + 1, "tool": event["tool"], "observed": event["class"]},
                                  "observed_at": datetime.fromisoformat(when).timestamp() if when else time.time()}


def capture_tools(journal, name, record):
    events = outcomes(record)
    source = {"kind": "final_record", "sha256": file_sha(journal.directory(name) / "record.json")}
    for index, event in enumerate(events):
        if not event["ok"]:
            register(journal, name, index, event, source, record["conversation"]["entries"][event["entry"]].get("created_at"))


class ToolMonitor:
    """Read only newly appended server entries. A failure binds the exact immutable prefix at that event."""
    def __init__(self, journal, name, generation):
        self.journal, self.name, self.generation = journal, name, generation
        self.offset = self.entries = self.results = 0
        self.digest = hashlib.sha256()
        self.calls, self.seen, self.classes = {}, set(), set()

    def poll(self):
        files = list((self.generation / "project/workbench/agent-sessions").glob("agent_chain_*.jsonl"))
        if not files:
            return
        if len(files) != 1:
            raise ValueError("a failure packet needs a uniquely identified chain session")
        with files[0].open("rb") as stream:
            stream.seek(self.offset)
            for line in stream:
                if not line.endswith(b"\n"):
                    break
                entry = json.loads(line)
                self.digest.update(line)
                self.offset += len(line)
                index = self.entries
                self.entries += 1
                p = entry.get("payload") or {}
                if entry.get("entry_type") != "message":
                    continue
                if p.get("role") == "assistant":
                    for call in p.get("tool_calls") or []:
                        self.calls[call["tool_call_id"]] = (index, call)
                key = p.get("tool_call_id")
                if p.get("role") != "tool" or key in self.seen:
                    continue
                self.seen.add(key)
                pair = [entry]
                if key in self.calls:
                    call_index, call = self.calls.pop(key)
                    pair.insert(0, {"entry_type": "message", "payload": {"role": "assistant", "tool_calls": [call]}})
                result, = outcomes({"conversation": {"entries": pair}})
                result.update(entry=index, input_entry=call_index if len(pair) == 2 else None)
                if not result["ok"] and result["class"] not in self.classes:
                    source = {"kind": "session_prefix", "generation": self.generation.name,
                              "bytes": self.offset, "sha256": self.digest.hexdigest()}
                    register(self.journal, self.name, self.results, result, source, entry.get("created_at"))
                    self.classes.add(result["class"])
                self.results += 1


def load_source(journal, packet):
    p = packet["state"]
    directory = journal.directory(p["position"])
    source = p["source"]
    if source["kind"] == "final_record":
        path = directory / "record.json"
        if file_sha(path) != source["sha256"]:
            raise ValueError("original product record changed")
        record = json.loads(path.read_bytes())
        return record, Path(record["project_root"]).resolve()
    generation = source["generation"]
    if journal.schema == "public-qr-single-ask/v1" and generation == directory.name:
        project = directory / "project"
    elif generation.startswith("generation-") and generation.removeprefix("generation-").isdigit():
        project = directory / generation / "project"
    else:
        raise ValueError("invalid product generation")
    paths = list((project / "workbench/agent-sessions").glob("agent_chain_*.jsonl"))
    if len(paths) != 1:
        raise ValueError("ambiguous recorded chain session")
    with paths[0].open("rb") as stream:
        prefix = stream.read(source["bytes"])
    if sha(prefix) != source["sha256"]:
        raise ValueError("original chain-session prefix changed")
    return {"conversation": {"entries": [json.loads(line) for line in jsonl_lines(prefix)]}}, project


def command(journal, failure, output):
    from agent_eval_v192_sentinel import ROOT
    if journal.schema == "public-qr-single-ask/v1":
        return shlex.join([".venv/bin/python", CLI, "inspect-qr-failure", "--public-qr", "--out",
                           str(journal.root), "--failure", failure])
    if journal.root.is_relative_to(ROOT / "local") and output.is_relative_to(ROOT / "local"):
        return shlex.join([".venv/bin/python", CLI, "replay", "--out", str(journal.root.relative_to(ROOT)),
                           "--failure", failure, "--evidence-out", str(output.relative_to(ROOT))])
    return (shlex.join([".venv/bin/python", CLI, "replay"]) + ' --out "$ROUND" --failure '
            + shlex.quote(failure) + ' --evidence-out "$REPLAY_OUT"')


def _wire_replay(journal, packet):
    name = packet["state"]["position"]
    key = packet["state"]["key"]
    if key is None:
        return {"reproduced": False, "first_divergence": None, "reason": "no_reproducible_wire_or_product_cut"}
    attempts = journal.state["positions"][name]["attempts"]
    try:
        index, attempt = next((i, a) for i, a in enumerate(attempts) if a["key"] == key)
    except StopIteration as exc:
        raise ValueError("failure reservation missing") from exc
    rows = {row["budget_reservation"]: row for row in tape_rows(journal.directory(name))}
    observed = "receipt_mismatch"
    if packet["id"] == "checkpoint_request_divergence" and key in rows:
        valid_receipt(rows[key], attempt)
        if attempt["body_sha256"] != packet["state"]["observed_body_sha256"]:
            observed = "checkpoint_request_divergence"
    elif "sent_at" in attempt and key not in rows:
        observed = "sent_without_receipt"
    elif key in rows:
        try:
            valid_receipt(rows[key], attempt)
            observed = "settled"
        except (ValueError, KeyError):
            observed = "unknown_usage"
    neighbors = [{"request": j + 1, "recorded_phase": attempts[j]["phase"]}
                 for j in (index - 1, index + 1) if 0 <= j < len(attempts)]
    return {"reproduced": packet["id"] == observed,
            "first_divergence": {"request": index + 1, "expected": "validated_usage_receipt", "observed": observed},
            "adjacent": neighbors, "after_divergence": "diagnostic_only"}


def _tool_replay(journal, packet, output, conversation):
    from .recorder import provider_tape
    p = packet["state"]
    directory = journal.directory(p["position"])
    record, project = load_source(journal, packet)
    expected = outcomes(record)
    if expected[p["index"]] != p["expected"]:
        raise ValueError("frozen failure cut changed")
    terminal = journal.state["positions"][p["position"]]["terminal"]
    complete = directory / "record.json"
    if p["source"]["kind"] == "session_prefix" and terminal and file_sha(complete) == terminal["record_sha256"]:
        final = json.loads(complete.read_bytes())
        if final.get("project_root") == str(project):
            final_events = outcomes(final)
            if final_events[:len(expected)] != expected:
                raise ValueError("final product transcript differs from the captured prefix")
            expected = final_events
    if not (directory / "seed/seed.json").is_file():
        raise ValueError("registered seed is required for a product replay")
    if not project.is_relative_to(directory) or project.name != "project":
        raise ValueError("recorded project is outside its position")
    def classification(events, i):
        return {k: events[i][k] for k in ("tool", "class", "ok")} if i < len(events) else None

    class NeighborObserved(BaseException):
        pass

    cut = p["index"]
    first_at = None
    def observe(events=None):
        nonlocal first_at
        if events is None:
            files = list((output / "project/workbench/agent-sessions").glob("agent_chain_*.jsonl"))
            if len(files) != 1:
                return
            with files[0].open("rb") as stream:
                events = outcomes({"conversation": {"entries": [json.loads(line) for line in stream]}})
        first = next((i for i in range(min(len(expected), len(events), cut + 1))
                      if classification(expected, i) != classification(events, i)), None)
        if first_at is None and (first is not None or len(events) > cut):
            i = first if first is not None else cut
            first_at = time.time()
            save(output / "cutpoint.json", {"observed_at": first_at, "tool_result": i + 1,
                 "state_digest": packet["state_digest"], "recorded": classification(expected, i),
                 "replayed": classification(events, i), "before_adjacent_replay": True})
        if first_at is not None and len(events) >= (first if first is not None else cut) + 2:
            raise NeighborObserved

    with provider_tape(directory / "provider_tape.jsonl", mode="replay", answered_only=True,
                       request_log=output / "request-fingerprints.jsonl", recorded_task=project.parent) as tape:
        tape.before_replay = observe
        try:
            replayed = conversation(p["position"], output, seed=directory / "seed")
            actual = outcomes(replayed)
            observe(actual)
        except NeighborObserved:
            progress = json.loads((output / "conversation-progress.json").read_bytes())
            actual = outcomes({"conversation": progress})
    stop = next((i for i in range(min(len(expected), len(actual)))
                 if classification(expected, i) != classification(actual, i)), None)
    if stop is None and len(actual) <= cut:
        stop = len(actual)
    first = min(cut, stop) if stop is not None else cut
    adjacent = [{"tool_result": i + 1, "recorded": classification(expected, i), "replayed": classification(actual, i)}
                for i in (first - 1, first + 1) if 0 <= i < max(len(expected), len(actual))]
    return {"reproduced": (stop is None or stop > cut) and classification(expected, cut) == classification(actual, cut),
            "first_divergence": {"tool_result": first + 1, "recorded_failure_reproduced": stop is None or stop > cut,
                                 "expected": classification(expected, first),
                                 "observed": classification(actual, first), "original_failure_index": cut + 1},
            "first_changed_product_outcome": None if stop is None else stop + 1,
            "first_cut_observed_at": first_at,
            "request_digest_mismatches": tape.mismatches, "adjacent": adjacent, "after_divergence": "diagnostic_only"}


def fix_cost(packet, fix):
    if fix.state["scope"].get("repair_state_digest") != packet["state_digest"]:
        raise ValueError("repair round lacks this failure's explicit binding")
    counts = fix.summary()
    return {"real_calls_for_fix": counts["real_requests"], "confirmed_calls_for_fix": counts["confirmed_real_requests"],
            "possible_calls_for_fix": counts["possible_real_requests"], "fix_scope_sha256": counts["scope_sha256"]}


def adjacent_position(journal, packet, output, conversation):
    from .pilot import POSITIONS
    primary = packet["state"]
    names = list(POSITIONS)
    neighbors = sorted((n for n in names if n != primary["position"]), key=lambda n: abs(
        names.index(n) - names.index(primary["position"])))
    matches = []
    for name in neighbors:
        terminal = journal.state["positions"][name]["terminal"]
        path = journal.directory(name) / "record.json"
        if not terminal or file_sha(path) != terminal["record_sha256"]:
            continue
        record = json.loads(path.read_bytes())
        for index, event in enumerate(outcomes(record)):
            if event["tool"] == primary["expected"]["tool"]:
                same = event["class"] == primary["expected"]["class"]
                matches.append((not same, name, index, event, terminal["record_sha256"]))
                if same:
                    break
    if not matches:
        return {"status": "no_terminal_neighbor_with_the_recorded_tool"}
    _, name, index, event, digest = min(matches, key=lambda m: (m[0], neighbors.index(m[1]), m[2]))
    state = {"position": name, "index": index, "expected": event, "source": {"kind": "final_record", "sha256": digest}}
    other = {"state": state, "state_digest": sha(canonical(state))}
    home = output / "adjacent-position"
    home.mkdir()
    result = _tool_replay(journal, other, home, conversation)
    return {"position": name, "state_digest": other["state_digest"], "matched": result["reproduced"],
            "first_comparison": result["first_divergence"], "real_calls": 0}


def replay(journal, failure, output, conversation, fix=None):
    packet = journal.state["failures"][failure]
    if packet["state_digest"] != sha(canonical(packet["state"])):
        raise ValueError("failure checkpoint digest differs")
    output.mkdir(mode=0o700, parents=True, exist_ok=False)
    if failure.startswith("tool_"):
        actual = _tool_replay(journal, packet, output, conversation)
        if actual["reproduced"]:
            actual["adjacent_position"] = adjacent_position(journal, packet, output, conversation)
    else:
        actual = _wire_replay(journal, packet)
    when = time.time()
    proof = {"failure": failure, "state_digest": packet["state_digest"], "replay_command": command(journal, failure, output),
             **actual, "observed_at": packet["observed_at"], "replayed_at": when,
             "seconds_to_reproduce": max(0, (actual.get("first_cut_observed_at") or when) - packet["observed_at"])
                                     if actual["reproduced"] else None,
             "real_calls_for_replay": 0, "real_calls_for_fix": 0 if journal.state["source_kind"] == "independent_mock" else None,
             "source_kind": journal.state["source_kind"]}
    if fix:
        proof.update(fix_cost(packet, fix))
    save(output / "replay.json", proof)
    return proof


def publish_bundles(journal, replayer):
    published = []
    for packet in journal.failures():
        failure = packet["id"]
        home = journal.root / "replays" / failure
        bundle = home / "bundle.json"
        if not bundle.exists():
            home.mkdir(parents=True, exist_ok=True)
            save(bundle, {**packet, "replay_command": command(journal, failure, home / "manual-replay")})
        existing = sorted(home.glob("pass-*/replay.json"))
        if existing:
            result = json.loads(existing[0].read_bytes())
        else:
            # A prior interrupted replay keeps its partial output. A fresh directory is necessary.
            first = 1
            while (home / f"pass-{first}").exists():
                first += 1
            try:
                result = replayer(journal.root, failure, home / f"pass-{first}")
            except Exception as exc:
                result = {"failure": failure, "reproduced": False, "diagnosis": type(exc).__name__,
                          "state_digest": packet["state_digest"], "real_calls_for_replay": 0,
                          "real_calls_for_fix": None, "seconds_to_reproduce": None}
                save(home / f"pass-{first}" / "incomplete.json", result)
        published.append(result)
    return published

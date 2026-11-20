"""Offline translation of complete prepared-proposal references in recorded SSE tool arguments."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re

from workbench.agent.plan_preflight import operation_ids
from workbench.agent.plans import PlanError, PlanProposalRef
from workbench.agent.proposals import (
    ProposalAdmissionConflict, ProposalStore, _prepared_digest, _read_complete_records, _unique_prepared_object,
)


def _json(text):
    return json.loads(text, object_pairs_hook=_unique_prepared_object)


@dataclass
class Receipt:
    call: str
    ref: PlanProposalRef
    operations: list
    contexts: set


def _receipts(request: dict) -> list[Receipt]:
    calls, contexts, receipts = {}, set(), []
    for msg in request.get("messages", []):
        if msg["role"] == "assistant":
            for entry in msg.get("tool_calls", []):
                key = entry["id"]
                calls[key] = None if key in calls else entry["function"]
        if msg["role"] != "tool":
            continue
        call = msg["tool_call_id"]
        fn = calls.get(call)
        if not fn:
            continue
        outcome = _json(msg["content"])
        out = outcome.get("output")
        if outcome.get("ok") is not True or not isinstance(out, dict):
            continue
        if fn["name"] in {"inspect_data_schema", "inspect_operation_contract"}:
            contexts.add(tuple(out.get(key) for key in ("active_head_run_id", "owner_run_id", "op_node_id",
                                                        "context_version", "context_fingerprint")))
        if (fn["name"] == "run_operation" and out.get("prepared") is True
                and _json(fn["arguments"]).get("prepare_only") is True):
            receipts.append(Receipt(call, PlanProposalRef.from_dict(out["proposal_ref"]),
                                    out["operation_ids"], contexts.copy()))
    return receipts


class _Admissions:
    """Read the compact admission records produced by the server in this position's own project."""

    def __init__(self, task: Path):
        self.root = task / "project/workbench"
        self.files = {}

    def witness(self, receipt: Receipt) -> tuple[str, str]:
        sessions = list((self.root / "agent-sessions").glob("agent_chain_*.meta.json"))
        if len(sessions) != 1:
            raise ValueError("a unique chain session is required")
        meta = _json(sessions[0].read_bytes())
        if meta["role"] != "chain" or sessions[0].name != meta["session_id"] + ".meta.json":
            raise ValueError("session identity disagrees")
        matches = []
        for path in (self.root / "proposals/prepared").glob("*.jsonl"):
            stat = path.stat()
            signature = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_ctime_ns)
            if path not in self.files or self.files[path][0] != signature:
                [row] = _read_complete_records(path)
                self.files[path] = (signature, row)
            row = self.files[path][1]
            if row["invocation"]["tool_call_id"] == receipt.call:
                matches.append((path, row))
        if len(matches) != 1:
            raise ValueError("successful prepare has no unique server admission")
        path, row = matches[0]
        invocation, request, revision = row["invocation"], row["request"], row["revision"]
        if (row["schema_version"] != "agent.prepared_proposal.v1"
                or path.stem != hashlib.sha256(invocation["invocation_id"].encode()).hexdigest()
                or row["request_sha256"] != _prepared_digest({"invocation": invocation, "request": request})
                or row["revision_sha256"] != _prepared_digest(revision)):
            raise ValueError("server admission integrity check failed")
        proposal = ProposalStore._verified_prepared_revision(revision, request)
        if (PlanProposalRef.of(proposal) != receipt.ref or proposal.status != "plan_prepared"
                or receipt.operations != operation_ids(proposal) or proposal.session_id != meta["session_id"]
                or proposal.chain_id != meta["chain_id"] or request["proposal_id"] is not None):
            raise ValueError("server preparation, session or returned reference disagrees")
        target, pre = proposal.target, proposal.preconditions
        run = target["run_id"]
        source = pre["source_artifact_fingerprint"]
        context = (run, run, target["node_ref"], pre["context_version"], pre["context_fingerprint"])
        if (proposal.chain_id != "run:" + run or pre["active_head_run_id"] != run
                or context not in receipt.contexts or not re.fullmatch(r"[0-9a-f]{64}", source)):
            raise ValueError("target, registered source or inspected context disagrees")
        # These runtime identities have now been independently bound on each side.
        # All other fields, including the registered source digest and every step input, compare exactly.
        semantic = {**request, "session_id": "<session>", "command_id": "<command>", "chain_id": "<chain>",
                    "target": {**target, "run_id": "<run>"},
                    "preconditions": {**pre, "active_head_run_id": "<run>", "context_fingerprint": "<context>"}}
        return _prepared_digest({"request": semantic, "provider_step": invocation["provider_step"]}), row["revision_sha256"]


def _references(tool: str, args: dict) -> list[dict]:
    if tool == "run_operation":
        return [args] if "proposal_ref" in args else []
    if tool == "update_plan" and isinstance(args.get("steps"), list):
        return [step for step in args["steps"] if isinstance(step, dict) and step.get("proposal_ref") is not None]
    return []


class ProposalReplay:
    def __init__(self, recorded_task: Path, replayed_task: Path):
        self.same_position = recorded_task.name == replayed_task.name and recorded_task.resolve() != replayed_task.resolve()
        self.recorded, self.replayed = _Admissions(recorded_task), _Admissions(replayed_task)
        self.evidence = []

    def _match(self, ref: PlanProposalRef, original: dict, current: dict) -> tuple[PlanProposalRef, dict]:
        if not self.same_position:
            raise ValueError("position identity disagrees")
        old, new = _receipts(original), _receipts(current)
        matches = [item for item in old if item.ref == ref]
        if len(matches) != 1:
            raise ValueError("recorded prepare reference is absent or ambiguous")
        [before] = matches
        partners = [item for item in new if item.call == before.call]
        if (len(partners) != 1 or sum(x.call == before.call for x in old) != 1
                or sum(x.ref == partners[0].ref for x in new) != 1):
            raise ValueError("paired prepare receipt is absent or ambiguous")
        [after] = partners
        old_semantic, old_revision = self.recorded.witness(before)
        new_semantic, new_revision = self.replayed.witness(after)
        if old_semantic != new_semantic:
            raise ValueError("prepared operation, step, source or parameters differ")
        return after.ref, {"prepare_call": before.call, "semantic_sha256": old_semantic,
                          "recorded_revision_sha256": old_revision, "replayed_revision_sha256": new_revision}

    def rewrite(self, raw: str, original: dict, current: dict) -> str:
        """Rewrite only schema-typed call arguments. Keep all other SSE lines and the tape unchanged."""
        if '"tool_calls"' not in raw:
            return raw
        lines = raw.split("\n")
        packets, parts, names, response_ids = {}, defaultdict(list), defaultdict(str), {}
        for i, line in enumerate(lines):
            if not line.startswith("data:") or '"tool_calls"' not in line:
                continue
            try:
                packet = _json(line[5:])
            except (ValueError, ProposalAdmissionConflict):
                return raw
            packets[i] = packet
            for choice in packet.get("choices", []):
                for piece in (choice.get("delta") or {}).get("tool_calls") or []:
                    key = (choice["index"], piece["index"])
                    fn = piece.get("function") or {}
                    names[key] += fn.get("name") or ""
                    if piece.get("id"):
                        response_ids[key] = piece["id"]
                    if isinstance(fn.get("arguments"), str):
                        parts[key].append((i, fn))
        changed = set()
        for key, pieces in parts.items():
            if names[key] not in {"run_operation", "update_plan"}:
                continue
            text = "".join(fn["arguments"] for _, fn in pieces)
            try:
                args = _json(text)
            except (ValueError, ProposalAdmissionConflict):
                continue
            if not isinstance(args, dict):
                continue
            remapped = False
            for field in _references(names[key], args):
                event = {"reply_call": response_ids.get(key), "tool": names[key]}
                try:
                    ref = PlanProposalRef.from_dict(field["proposal_ref"])
                    target, proof = self._match(ref, original, current)
                    field["proposal_ref"] = target.to_dict()
                    event.update(status="mapped", recorded=ref.to_dict(), replayed=target.to_dict(), **proof)
                    remapped = True
                except OSError:
                    event.update(status="unmapped", reason="server evidence unavailable")
                except (ValueError, KeyError, TypeError, PlanError, ProposalAdmissionConflict) as exc:
                    event.update(status="unmapped", reason=str(exc))
                self.evidence.append(event)
            if remapped:
                value = json.dumps(args, ensure_ascii=False, separators=(",", ":"))
                offset = 0
                for j, (i, fn) in enumerate(pieces):
                    end = len(value) if j == len(pieces) - 1 else offset + len(fn["arguments"])
                    fn["arguments"], offset = value[offset:end], end
                    changed.add(i)
        for i in changed:
            lines[i] = "data: " + json.dumps(packets[i], ensure_ascii=False, separators=(",", ":"))
        return "\n".join(lines)

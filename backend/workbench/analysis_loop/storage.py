"""Shared immutable plan, validation and comparison packets with an attempt journal."""

from __future__ import annotations

import json
import os
import stat
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Generic, TypeVar
from uuid import uuid4

from ..research_contracts import same_request
from .compare import ComparePacket
from .plan import PlanDiff, PlanValidationError
from .validation import ValidationPacket


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class TerminalPacketConflictError(ValueError):
    """A terminal packet already exists for the logical key with other content."""


@dataclass(frozen=True)
class TerminalPacket:
    logical_key: str
    plan_diff: PlanDiff
    created_at: str
    status: str = "complete"
    packet_type: str = "plan_diff"

    def to_dict(self) -> dict[str, Any]:
        return {
            "packet_type": self.packet_type,
            "status": self.status,
            "logical_key": self.logical_key,
            "created_at": self.created_at,
            "plan_diff": self.plan_diff.to_dict(),
        }

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "TerminalPacket":
        packet = cls(
            logical_key=str(value["logical_key"]),
            plan_diff=PlanDiff.from_dict(value["plan_diff"]),
            created_at=str(value["created_at"]),
            status=str(value.get("status", "complete")),
            packet_type=str(value.get("packet_type", "plan_diff")),
        )
        if packet.status != "complete" or packet.packet_type != "plan_diff":
            raise ValueError("terminal packet has an unsupported status or type")
        if packet.logical_key != packet.plan_diff.logical_key:
            raise ValueError("terminal packet logical key does not match plan diff")
        return packet


Packet = TypeVar("Packet", TerminalPacket, ValidationPacket, ComparePacket)


class _PacketStore(Generic[Packet]):
    """One terminal file per key. The journal lock serializes competing publishers."""

    packet_type: type[Packet]
    name: str
    prefix: str
    record_type: str
    audit_field: str

    def __init__(self, root: Path | str, *, create: bool = True) -> None:
        root = Path(root)
        self.workbench_root = root if root.name == "workbench" else root / "workbench"
        self.root = self.workbench_root / "analysis-packets"
        self.attempts_path = self.root / f"{self.prefix}build-attempts.jsonl"
        self.terminals_dir = self.root / f"{self.prefix}terminal"
        if create:
            self.terminals_dir.mkdir(parents=True, exist_ok=True)

    def _terminal_path(self, logical_key: str) -> Path:
        if not logical_key or Path(logical_key).name != logical_key:
            raise ValueError("logical_key must be path-safe")
        return self.terminals_dir / f"{logical_key}.json"

    def _read(self, path: Path) -> Packet:
        from ..canonical import load_request_json

        with open(path, "rb", opener=lambda name, flags: os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK)) as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise ValueError("A terminal packet must be a regular file.")
            packet = self.packet_type.from_dict(load_request_json(stream.read()))
        if not self._terminal(packet) or self._terminal_path(packet.logical_key) != path:
            raise ValueError(f"Invalid terminal {self.name} or logical key.")
        return packet

    def get_terminal_packet(self, logical_key: str) -> Packet | None:
        try:
            return self._read(self._terminal_path(logical_key))
        except FileNotFoundError:
            return None

    def list_terminal_packets(self) -> list[Packet]:
        return [self._read(path) for path in sorted(self.terminals_dir.glob("*.json"))]

    def list_build_attempts(self, *, logical_key: str | None = None) -> list[dict[str, Any]]:
        from ..jsonl_store import read_jsonl

        attempts = read_jsonl(self.attempts_path)
        if logical_key is None:
            return attempts
        return [item for item in attempts if item.get("logical_key") == logical_key]

    def _attempt(self, key, status, packet=None, error=None):
        return {
            "record_type": self.record_type,
            "attempt_id": f"attempt_{uuid4().hex}",
            "logical_key": key,
            "status": status,
            self.audit_field: self._audit_value(packet) if packet is not None else None,
            "error": error,
            "created_at": _now(),
        }

    def _audit_value(self, packet):
        return getattr(packet, self.audit_field)

    def _terminal(self, packet):
        return True

    def _content(self, packet):
        return packet.to_dict()

    def _persist(self, packet: Packet, *, observation=False, recheck=False) -> Packet:
        from ..artifacts import durable_file
        from ..jsonl_store import jsonl_writer

        if not isinstance(packet, self.packet_type):
            raise TypeError(f"packet must be a {self.packet_type.__name__}")
        terminal = self._terminal(packet)
        if not terminal and not observation:
            raise ValueError(f"pending {self.name}s cannot be terminalized")
        key = packet.logical_key
        path = self._terminal_path(key)
        with jsonl_writer(self.attempts_path) as publish:
            existing = self.get_terminal_packet(key)
            if not terminal and existing is None:
                publish(self._attempt(key, "pending", packet))
                return packet
            if existing is None:
                try:
                    with durable_file(path, require_identical=True) as stream:
                        json.dump(packet.to_dict(), stream, ensure_ascii=False, sort_keys=True, allow_nan=False)
                        stream.write("\n")
                except FileExistsError:
                    existing = self._read(path)
                else:
                    publish(self._attempt(key, "completed", packet))
                    return packet
            if (terminal or recheck) and not same_request(self._content(existing), self._content(packet)):
                raise TerminalPacketConflictError(f"terminal {self.name} cannot be replaced: {key}")
            publish(self._attempt(key, "reused", existing))
            return existing

    def _built(self, item, key):
        if not isinstance(item, self.packet_type):
            raise TypeError(f"{self.name} builder must return {self.packet_type.__name__}")
        if item.logical_key != key:
            raise ValueError(f"{self.name} logical key does not match requested key")
        return item

    def build(self, *, logical_key: str, builder: Callable, recheck=False) -> Packet:
        from ..jsonl_store import append_jsonl_atomic

        if not recheck and (existing := self.get_terminal_packet(logical_key)) is not None:
            append_jsonl_atomic(self.attempts_path, self._attempt(logical_key, "reused", existing))
            return existing
        try:
            packet = self._built(builder(), logical_key)
            return self._persist(packet, observation=True, recheck=recheck)
        except Exception as exc:
            error = {"type": type(exc).__name__, "code": getattr(exc, "code", type(exc).__name__), "message": str(exc)}
            append_jsonl_atomic(self.attempts_path, self._attempt(logical_key, "failed", error=error))
            raise


class PlanDiffStore(_PacketStore[TerminalPacket]):
    name, prefix, audit_field = "plan", "", "plan_hash"
    record_type = "plan_build_attempt"
    packet_type = TerminalPacket

    def _audit_value(self, packet):
        return packet.plan_diff.plan_hash

    def _content(self, packet):
        return packet.plan_diff.to_dict()

    def _built(self, item, key):
        if not isinstance(item, PlanDiff):
            raise TypeError("plan builder must return PlanDiff")
        if item.logical_key != key:
            raise PlanValidationError(
                "built plan logical key does not match the requested key", code="PLAN_LOGICAL_KEY_MISMATCH",
            )
        return TerminalPacket(key, item, _now())

    def persist_terminal_plan(self, plan_diff: PlanDiff) -> TerminalPacket:
        if not isinstance(plan_diff, PlanDiff):
            raise TypeError("plan_diff must be a PlanDiff")
        return self._persist(self._built(plan_diff, plan_diff.logical_key))

    persist_plan = persist_terminal_plan
    persist_terminal_packet = persist_terminal_plan
    build_plan = _PacketStore.build


class ValidationPacketStore(_PacketStore[ValidationPacket]):
    name, prefix, audit_field = "validation packet", "validation-", "packet_status"
    record_type = "validation_build_attempt"
    packet_type = ValidationPacket

    def _terminal(self, packet):
        return packet.status != "pending"

    def _audit_value(self, packet):
        return packet.status

    persist_terminal_packet = _PacketStore._persist
    build_packet = _PacketStore.build


class ComparePacketStore(_PacketStore[ComparePacket]):
    name, prefix, audit_field = "compare packet", "compare-", "compare_status"
    record_type = "compare_build_attempt"
    packet_type = ComparePacket

    persist_terminal_packet = _PacketStore._persist
    build_packet = _PacketStore.build


AnalysisPacketStore = PlanDiffStore
PlanStorage = PlanDiffStore
TerminalPacketConflict = TerminalPacketConflictError


__all__ = [
    "AnalysisPacketStore",
    "PlanDiffStore",
    "PlanStorage",
    "TerminalPacket",
    "TerminalPacketConflict",
    "TerminalPacketConflictError",
    "ComparePacketStore",
    "ValidationPacketStore",
]

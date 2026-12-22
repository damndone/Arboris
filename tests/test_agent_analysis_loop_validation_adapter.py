from __future__ import annotations

from pathlib import Path
from typing import Any

import workbench.analysis_loop.validation as validation
from workbench.analysis_loop.storage import ValidationPacketStore
from tests.test_agent_analysis_loop_validation import (
    _artifacts, _child, _comparison, _execution, _model, _plan, _source,
)


def _observe(
    store: ValidationPacketStore,
    *,
    execution: dict[str, Any] | None = None,
) -> Any:
    adapter = getattr(validation, "build_and_store_validation_packet", None)
    assert callable(adapter), "validation adapter entry point is not implemented"
    plan = _plan()
    evidence = _execution(plan)
    del evidence["draft_hash"], evidence["executed_draft_hash"]
    evidence.update(execution or {})
    return adapter(
        store=store,
        source=_source(),
        child=_child(),
        plan_diff=plan,
        execution_evidence=evidence,
        model_evidence=_model(),
        artifact_evidence=_artifacts(),
        comparison_evidence=_comparison(),
    )


def test_build_and_store_validation_packet_persists_terminal_complete_observation(
    tmp_path: Path,
) -> None:
    store = ValidationPacketStore(tmp_path)

    packet = _observe(store)

    assert packet.status == "complete"
    assert packet.terminal is True
    assert store.get_terminal_packet(packet.logical_key) == packet


def test_build_and_store_validation_packet_keeps_projection_pending_without_terminal(
    tmp_path: Path,
) -> None:
    store = ValidationPacketStore(tmp_path)

    packet = _observe(
        store,
        execution={"projection_status": "pending", "child_terminal": False},
    )

    assert packet.status == "pending"
    assert packet.terminal is False
    assert store.get_terminal_packet(packet.logical_key) is None
    assert store.list_build_attempts(logical_key=packet.logical_key)[0]["status"] == "pending"


def test_validation_rechecks_approval_before_reuse(tmp_path):
    import pytest
    from workbench.analysis_loop.storage import TerminalPacketConflictError

    store = ValidationPacketStore(tmp_path)
    approved = _observe(store)
    with pytest.raises(TerminalPacketConflictError):
        _observe(store, execution={"confirmed_payload_hash": "different"})
    assert store.get_terminal_packet(approved.logical_key) == approved
    assert store.list_build_attempts()[-1]["status"] == "failed"


def test_build_and_store_validation_packet_reuses_same_terminal_packet_on_retry(
    tmp_path: Path,
) -> None:
    store = ValidationPacketStore(tmp_path)

    first = _observe(store)
    second = _observe(store)

    assert second == first
    assert store.get_terminal_packet(first.logical_key) == first
    assert len(store.list_terminal_packets()) == 1
    assert [
        attempt["status"] for attempt in store.list_build_attempts(logical_key=first.logical_key)
    ] == ["completed", "reused"]

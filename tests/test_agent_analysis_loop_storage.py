from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from workbench.analysis_loop.storage import (
    ComparePacketStore,
    PlanDiffStore,
    TerminalPacketConflictError,
    ValidationPacketStore,
)
from workbench.analysis_loop.compare import ComparePacket
from workbench.analysis_loop.validation import ValidationCheck, ValidationPacket


def _packet(*, status: str = "complete", logical_key: str = "validation:one") -> ValidationPacket:
    return ValidationPacket(
        status=status,
        overall_status="passed" if status == "complete" else "unknown",
        terminal=status != "pending",
        checks=(
            ValidationCheck(
                check_id="execution.integrity",
                status="pass",
                severity="info",
                expected=True,
                observed=True,
            ),
        ),
        logical_key=logical_key,
        child_run_id="run-child",
        source_run_id="run-source",
        plan_hash="plan-hash",
        executed_payload_hash="payload-hash",
        artifact_manifest_hash="artifact-hash",
        validation_policy_version="validation_policy_v1",
        schema_version="validation_packet_v1",
    )


def test_validation_store_reuses_terminal_and_rejects_overwrite(tmp_path: Path) -> None:
    store = ValidationPacketStore(tmp_path)
    first = store.persist_terminal_packet(_packet())

    assert store.persist_terminal_packet(_packet()) == first
    assert store.get_terminal_packet(first.logical_key) == first
    assert len(store.list_terminal_packets()) == 1

    with pytest.raises(TerminalPacketConflictError):
        store.persist_terminal_packet(replace(_packet(), plan_hash="other-plan-hash"))


def test_packet_reuse_retains_json_types_and_terminal_priority(tmp_path):
    store = ValidationPacketStore(tmp_path)
    first = store.persist_terminal_packet(_packet())
    with pytest.raises(TerminalPacketConflictError):
        store.persist_terminal_packet(replace(first, checks=(replace(first.checks[0], observed=1),)))
    key = "pending"
    published = _packet(logical_key=key)

    def delayed():
        ValidationPacketStore(tmp_path).persist_terminal_packet(published)
        return _packet(status="pending", logical_key=key)

    assert store.build_packet(logical_key=key, builder=delayed) == published
    assert [item["status"] for item in store.list_build_attempts(logical_key=key)] == ["completed", "reused"]


def test_validation_store_does_not_terminalize_pending_packets(tmp_path: Path) -> None:
    store = ValidationPacketStore(tmp_path)
    pending = store.build_packet(
        logical_key="validation:pending",
        builder=lambda: _packet(status="pending", logical_key="validation:pending"),
    )

    assert pending.status == "pending"
    assert store.get_terminal_packet("validation:pending") is None
    assert store.list_build_attempts(logical_key="validation:pending")[0]["status"] == "pending"


def test_validation_store_records_transient_build_failures_without_terminal(tmp_path: Path) -> None:
    store = ValidationPacketStore(tmp_path)

    def fail() -> ValidationPacket:
        raise ValueError("artifact not ready")

    with pytest.raises(ValueError):
        store.build_packet(logical_key="validation:failed", builder=fail)

    assert store.get_terminal_packet("validation:failed") is None
    attempts = store.list_build_attempts(logical_key="validation:failed")
    assert attempts[0]["status"] == "failed"
    assert attempts[0]["error"]["message"] == "artifact not ready"


def _compare_packet(*, logical_key: str = "compare:one") -> ComparePacket:
    return ComparePacket(
        compare_status="complete",
        source_run_id="run-source",
        child_run_id="run-child",
        target={"result_id": "coef:treatment", "role": "primary"},
        data_diff={"changed": False},
        parameter_diff={"changed": True},
        result_diff={"coef:treatment": {"status": "complete"}},
        conclusion_diff={
            "target_result_id": "coef:treatment",
            "status": "complete",
            "classification": "NO_MATERIAL_CHANGE",
        },
        validation_status="complete",
        integrity_findings=(),
        logical_key=logical_key,
        strategy_version="ols_clustered_v1",
        schema_version="compare_packet_v1",
    )


@pytest.mark.parametrize(("store_type", "field"), [
    (PlanDiffStore, "plan_hash"), (ValidationPacketStore, "packet_status"), (ComparePacketStore, "compare_status"),
])
def test_terminal_publication_is_complete_and_retryable_across_store_instances(tmp_path, monkeypatch, store_type, field):
    import json
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from tests.test_agent_analysis_loop_plan import _build_plan

    store = store_type(tmp_path)
    packet = {PlanDiffStore: _build_plan, ValidationPacketStore: _packet, ComparePacketStore: _compare_packet}[store_type]()
    key = packet.logical_key

    def interrupt(value, stream, **kwargs):
        stream.write("{")
        stream.flush()
        assert store_type(tmp_path).get_terminal_packet(key) is None, "Publish only a complete JSON file"
        raise OSError("interrupted write")

    with monkeypatch.context() as patch:
        patch.setattr(json, "dump", interrupt)
        with pytest.raises(OSError, match="interrupted write"):
            store.build(logical_key=key, builder=lambda: packet)
    assert not list(store.terminals_dir.iterdir())
    gate = Barrier(4, timeout=10)

    def persist(_):
        other = store_type(tmp_path / "workbench", create=False)
        gate.wait()
        return other.persist_terminal_packet(packet)

    with ThreadPoolExecutor(4) as pool:
        attempts = list(pool.map(persist, range(4)))
    first = attempts[0]
    assert attempts == [first] * 4 and store.list_terminal_packets() == [first]
    records = store.list_build_attempts(logical_key=key)
    assert [entry["status"] for entry in records] == ["failed", "completed", "reused", "reused", "reused"]
    assert records[0][field] is None and all(row[field] for row in records[1:])
    path, = store.terminals_dir.iterdir()
    assert path.read_bytes() == (json.dumps(first.to_dict(), ensure_ascii=False, sort_keys=True) + "\n").encode()
    path.rename(path.with_name("other.json"))
    with pytest.raises(ValueError, match="key"):
        store_type(tmp_path).get_terminal_packet("other")


def test_compare_store_reuses_terminal_and_rejects_overwrite(tmp_path: Path) -> None:
    store = ComparePacketStore(tmp_path)
    first = store.persist_terminal_packet(_compare_packet())

    assert store.persist_terminal_packet(_compare_packet()) == first
    assert store.get_terminal_packet(first.logical_key) == first
    assert len(store.list_terminal_packets()) == 1

    with pytest.raises(TerminalPacketConflictError):
        store.persist_terminal_packet(
            _compare_packet(logical_key=first.logical_key)
            .__class__(
                **{
                    **_compare_packet(logical_key=first.logical_key).to_dict(),
                    "validation_status": "blocked",
                }
            )
        )


def test_compare_store_records_transient_build_failures_without_terminal(tmp_path: Path) -> None:
    store = ComparePacketStore(tmp_path)

    def fail() -> ComparePacket:
        raise ValueError("child artifact not ready")

    with pytest.raises(ValueError):
        store.build_packet(logical_key="compare:failed", builder=fail)

    assert store.get_terminal_packet("compare:failed") is None
    attempts = store.list_build_attempts(logical_key="compare:failed")
    assert attempts[0]["status"] == "failed"
    assert attempts[0]["error"]["message"] == "child artifact not ready"

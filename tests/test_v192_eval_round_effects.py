import pytest

from agent_eval.replay_round import compare
from test_v192_eval_round_comparison import write_record


def report_row(tmp_path, recorded, replayed):
    for side, outputs in (("recorded", recorded), ("replayed", replayed)):
        write_record(tmp_path / side, [{"tool": "export_script", "ok": True, "output": o} for o in outputs])
    row, = compare(tmp_path / "recorded", tmp_path / "replayed")["tasks"]
    return row


@pytest.mark.parametrize("reverse", [False, True])
def test_report_distinguishes_export_and_confirmation_in_both_directions(tmp_path, reverse):
    done = {"artifact_id": "file-A", "run_id": "old-run"}
    pending = {"requires_confirmation": True, "proposal": {"id": "proposal-1"}}
    old, new = (pending, done) if reverse else (done, pending)
    row = report_row(tmp_path, [{"run_id": "old"}, old], [{"run_id": "new"}, new])
    assert row["aligned_results"] == 1
    change = row["first_change"]
    assert change["index"] == 1 and change["reason"] == "tool_effect_changed"
    assert change["recorded_effect"] != change["replayed_effect"]
    assert row["recorded_refusals"] == row["replayed_refusals"] == 0


def test_report_ignores_ephemeral_ids_and_read_only_summary_changes(tmp_path):
    row = report_row(tmp_path, [
        {"artifact_id": "file-A", "run_id": "alpha"},
        {"requires_confirmation": True, "proposal": {"id": "p1"}},
        {"result_summary": {"run_id": "alpha", "artifact_id": "a1"}},
    ], [
        {"artifact_id": "file-B", "run_id": "beta"},
        {"requires_confirmation": True, "proposal": {"id": "p2"}},
        {"result_summary": {"run_id": "beta", "artifact_id": "a2"}},
    ])
    assert row["aligned_results"] == 3 and row["first_change"] is None


def test_executed_receipts_compare_operation_status_without_record_id(tmp_path):
    old = {"executed": True, "operation": {"record_id": "old", "status": "completed"}}
    same = {"executed": True, "operation": {"record_id": "new", "status": "completed"}}
    failed = {"executed": True, "operation": {"record_id": "newer", "status": "failed"}}
    row = report_row(tmp_path, [old, old], [same, failed])
    assert row["aligned_results"] == 1
    change = row["first_change"]
    assert change["recorded_effect"]["operation_status"] == "completed"
    assert change["replayed_effect"]["operation_status"] == "failed"

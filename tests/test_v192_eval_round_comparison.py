import json

import pytest

from agent_eval.replay_round import compare


def write_record(root, results):
    path = root / "qrdata40/ask/qr1/tasks/qr1/record.json"
    path.parent.mkdir(parents=True)
    entries = [
        {"entry_type": "message", "payload": {"role": "tool", "content": json.dumps(result)}}
        for result in results
    ]
    path.write_text(json.dumps({"conversation": {"entries": entries}}))


@pytest.mark.parametrize("extra_side", ["recorded", "replayed"])
def test_replay_report_detects_unpaired_trailing_result(tmp_path, extra_side):
    for side in ("recorded", "replayed"):
        results = [{"ok": True}]
        if side == extra_side:
            results.append({"ok": False, "error": "rejected"})
        write_record(tmp_path / side, results)

    report = compare(tmp_path / "recorded", tmp_path / "replayed")
    assert report["tasks_diverged"] == 1
    row, = report["tasks"]
    assert row["aligned_results"] == 1
    change = row["first_change"]
    assert change[extra_side] == (False, "rejected")
    missing_side = "recorded" if extra_side == "replayed" else "replayed"
    assert change[missing_side] is None

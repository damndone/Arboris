import json

import pytest

from inference_sim import runner


def test_receipt_keeps_unicode_separators_in_record(tmp_path):
    raw = tmp_path / "block"
    raw.write_bytes(b"sample")
    entry = {"block": 0, "file": raw.name, "sha256": runner.digest(raw),
             "bytes": 6, "note": "design\u2028group\u2029sample\u0085end"}
    (tmp_path / "blocks.jsonl").write_text(json.dumps(entry, ensure_ascii=False))
    assert runner.get_receipts(tmp_path) == {0: entry}


def test_historical_producer_is_accepted_only_for_verification(tmp_path):
    runner.initialize(tmp_path, "pilot")
    marker = tmp_path / "registration.json"
    registration = json.loads(marker.read_text())
    registration["sources"]["scripts/inference_sim/runner.py"] = (
        "6a16795edabdf178c86fc56dc0e39c11fb8657abfec9a5aec77be93e1c87fa51"
    )
    marker.write_text(json.dumps(registration))
    runner.initialize(tmp_path, "pilot", verifying=True)
    with pytest.raises(RuntimeError, match="different code"):
        runner.initialize(tmp_path, "pilot")
    registration["sources"]["scripts/inference_sim/study.py"] = "other-producer"
    marker.write_text(json.dumps(registration))
    with pytest.raises(RuntimeError, match="different code"):
        runner.initialize(tmp_path, "pilot", verifying=True)

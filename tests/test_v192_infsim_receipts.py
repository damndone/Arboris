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


def test_historical_producer_is_accepted_only_for_verification(tmp_path, monkeypatch):
    runner.initialize(tmp_path, "pilot")
    marker = tmp_path / "registration.json"
    registration = json.loads(marker.read_text())
    current = registration["sources"]
    registration["sources"] = {
        "scripts/inference_sim/common.py": "5f603a541a53b57e724fd2deb43f0b9f625b6c4327472555f114f838193f8c05",
        "scripts/inference_sim/designs.py": "9bfb6927db033f00f20ac39a005ef0ab07e2b99235f80fe0108b4c96a680eb61",
        "scripts/inference_sim/likelihood.py": "acc7640db62981f0e1b11b2660ebd07a7bd4f5c11c0e5cb43b72f5cb064f4ffa",
        "scripts/inference_sim/linear.py": "55665137e1660f24e959f2a84d0154e6d25e014552a298befdad62d38e0c55cc",
        "scripts/inference_sim/runner.py": "6a16795edabdf178c86fc56dc0e39c11fb8657abfec9a5aec77be93e1c87fa51",
        "scripts/inference_sim/study.py": "264c6fbbfd2e4c13ecfe4754daf22f10cc0260c3417ff9af3167059baa02ecf0",
        "scripts/inference_sim/design.json": "169017874d9d40c6b9c64c76c15069a5dc7a4bb17d6f339f656537edcb695b3b",
    }
    marker.write_text(json.dumps(registration))
    with pytest.raises(RuntimeError, match="different code"):
        runner.initialize(tmp_path, "pilot", verifying=True)
    historical = {**registration["sources"], "scripts/inference_sim/runner.py": current["scripts/inference_sim/runner.py"]}
    monkeypatch.setattr(runner, "source_identity", lambda: historical)
    runner.initialize(tmp_path, "pilot", verifying=True)
    with pytest.raises(RuntimeError, match="different code"):
        runner.initialize(tmp_path, "pilot")
    archived = registration["sources"]
    sampler = "scripts/inference_sim/linear.py"
    assert not runner.historical_verifier_matches({**archived, sampler: current[sampler]}, current), (
        "Require the complete archived producer manifest, never a hybrid of sampler revisions"
    )
    assert not runner.historical_verifier_matches(archived, {**current, sampler: archived[sampler]}), (
        "Pin the complete verifier sampler even when only comments changed"
    )
    registration["sources"]["scripts/inference_sim/study.py"] = "other-producer"
    marker.write_text(json.dumps(registration))
    with pytest.raises(RuntimeError, match="different code"):
        runner.initialize(tmp_path, "pilot", verifying=True)

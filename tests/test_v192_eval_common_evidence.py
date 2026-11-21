import pytest
from agent_eval.common_evidence import assess_claim


def test_absent_and_ambiguous_sources_cannot_ground_a_claim():
    claim = {"task": "sample", "arm": "python", "term": "x", "estimate": 1.0}
    assert assess_claim(claim, []) == "missing_evidence"
    assert assess_claim("The answer is 1", []) == "text_only"


def test_wrong_source_task_missing_fields_wrong_values_and_ambiguity():
    row = dict(task="sample", arm="arboris", term="x", family="ols", outcome="y", predictors=["x"], nobs=50,
               prompt_sha256="a"*64, csv_sha256="b"*64, receipt_sha256="c"*64, estimate=1.0)
    assert assess_claim(row, [row]) == "supported"
    assert assess_claim(row, [row, row]) == "ambiguous"
    assert assess_claim({**row, "task":"other"}, [row]) == "binding_mismatch"
    assert assess_claim({**row, "arm":"python"}, [row]) == "binding_mismatch"
    assert assess_claim({**row, "estimate":0}, [row]) == "wrong_value"
    assert assess_claim({k:v for k,v in row.items() if k != "nobs"}, [row]) == "missing_field"


def test_changed_witness_or_raw_source_fails_independent_pin(tmp_path):
    import json
    from agent_eval.common_evidence import file_digest, read_witness

    source = tmp_path / "source.json"
    source.write_text("{}")
    position = {"csv_sha256":"a"*64, "prompt_sha256":"b"*64}
    inventory = {"sample": position}
    witness = tmp_path / "witness.json"
    witness.write_text(json.dumps([{"task":"sample", **position, "files":{"result":["source.json",file_digest(source)]}}]))
    pin = file_digest(witness)
    with pytest.raises(ValueError, match="unexpected question"):
        read_witness(tmp_path, pin, {"sample":{**position, "prompt_sha256":"c"*64}})
    source.write_text('{"changed": true}')
    with pytest.raises(ValueError, match="source bytes"):
        read_witness(tmp_path, pin, inventory)
    witness.write_text("[]")
    with pytest.raises(ValueError, match="pinned digest"):
        read_witness(tmp_path, pin, inventory)


def test_all_frozen_development_positions_have_one_documented_denominator():
    from pathlib import Path
    from agent_eval_v192_generic import PROPOSED_DEV

    path = Path(__file__).resolve().parents[1] / "docs/superpowers/evaluations/2026-11-21-v1.9.2-a0-common-evidence.md"
    column = [line.split("|")[1].strip() for line in path.read_text().splitlines() if line.startswith("|")]
    assert tuple(value for value in column if value in PROPOSED_DEV) == PROPOSED_DEV

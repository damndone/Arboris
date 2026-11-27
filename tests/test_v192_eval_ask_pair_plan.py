import gzip
import hashlib
import json

import pytest

import agent_eval_v192_ask_pair_plan as planner


def digest(data):
    return hashlib.sha256(data).hexdigest()


def position(tmp_path):
    name = "binary_logit.open.r2"
    slot = {"name": name, "task_id": "binary_logit.open", "repeat": 2, "mode": "ask",
            "seed": 1000, "prompt_sha256": digest(b"question"), "data_sha256": digest(b"dataset")}
    folder = tmp_path / planner.DEV / name
    (folder / "project/workbench").mkdir(parents=True)
    permissions = folder / "project/workbench/agent-permissions.json"
    permissions.write_text(json.dumps(planner.DENY))
    record = {**slot, "prompt": "question", "suite": "dev", "transport": "headless"}
    (folder / "record.json").write_text(json.dumps(record))
    raw = b'{"status":200,"usage":{"prompt_tokens":20,"completion_tokens":3}}\n'
    (folder / "provider_tape.jsonl.gz").write_bytes(gzip.compress(raw))
    csv = tmp_path / "m5-v191-9301f4ef-dev/ask-r3/tasks" / name / "binary_logit.csv"
    csv.parent.mkdir(parents=True)
    csv.write_bytes(b"dataset")
    pin = {"id": name, "directory": planner.DEV + "/" + name, "requests": 1,
           "record_sha256": digest((folder / "record.json").read_bytes()), "tape_sha256": digest(raw)}
    return slot, pin, permissions, csv


def test_offline_plan_verifies_compressed_tape_and_repeat(tmp_path):
    slot, pin, _, _ = position(tmp_path)
    row = planner.check_position(tmp_path, slot, pin)
    assert (row["task_id"], row["repeat"], row["historical_requests"]) == ("binary_logit.open", 2, 1)
    assert row["csv_sha256"] == slot["data_sha256"]
    assert row["proposed_request_cap"] == 32


@pytest.mark.parametrize("changed", ["repeat", "permissions", "csv", "tape", "record"])
def test_plan_refuses_mismatched_evidence(tmp_path, changed):
    slot, pin, permissions, csv = position(tmp_path)
    if changed == "repeat":
        slot["repeat"] = 3
    elif changed == "permissions":
        permissions.write_text("{}")
    elif changed == "csv":
        csv.write_bytes(b"different")
    else:
        pin[changed + "_sha256"] = "0" * 64
    with pytest.raises(ValueError):
        planner.check_position(tmp_path, slot, pin)

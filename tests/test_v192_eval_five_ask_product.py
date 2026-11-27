from collections import Counter

import pytest


def test_receiver_and_checkpoint_require_exactly_one_delivery_per_position_and_digest():
    from agent_eval_v192_five_ask_product import check_deliveries
    state = {"positions": {"first": {"attempts": [{"sent_at": 1, "body_sha256": "a"}]},
                           "second": {"attempts": [{"phase": "proved_unsent"}]}}}
    row = {"position": "first", "sha256": "a"}
    assert check_deliveries(state, [row]) == Counter({("first", "a"): 1})
    for rows in ([], [row, row], [{**row, "position": "second"}]):
        with pytest.raises(ValueError, match="delivery"):
            check_deliveries(state, rows)


@pytest.mark.parametrize("status,grader,scored", [("ran", "v2", True), ("harness_error", None, False)])
def test_product_terminal_uses_record_and_frozen_score(status, grader, scored):
    from agent_eval_v192_five_ask_product import classify_terminal
    name = "binary_logit.open.r2"
    record = {"name": name, "status": status}
    score = {"task": name, "status": status, "grader": grader}
    assert classify_terminal(name, record, score) == (status, scored)
    for bad in ({**score, "task": "binary_logit.open.r3"}, {**score, "status": "other"}):
        with pytest.raises(ValueError):
            classify_terminal(name, record, bad)
    if status == "ran":
        with pytest.raises(ValueError):
            classify_terminal(name, record, {**score, "grader": None})


def test_receiver_jsonl_preserves_unicode_separators_inside_a_record():
    import json
    from agent_eval_v192_five_ask_product import parse_deliveries

    rows = [{"position": "first\u2028second\u2029third\u0085fourth"}, {"position": "next"}]
    raw = "\n".join(json.dumps(row, ensure_ascii=False) for row in rows).encode()
    assert parse_deliveries(raw) == rows
    assert parse_deliveries(raw + b"\n") == rows

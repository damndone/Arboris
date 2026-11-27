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

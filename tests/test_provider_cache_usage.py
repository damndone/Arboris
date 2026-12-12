import gzip
import json

import pytest

from agent_eval import prefix_stability


@pytest.mark.parametrize("compressed", [False, True])
def test_replay_reads_one_reply_at_a_time_and_counts_unused_successes(tmp_path, compressed):
    from agent_eval.recorder import provider_tape

    path = tmp_path / "provider_tape.jsonl"
    rows = [{"status": status, "request_sha256": str(i), "response_raw": "a\u2028b"}
            for i, status in enumerate([429, 200, 0, 200, 200])]
    raw = "\n\n".join(json.dumps(row, ensure_ascii=False) for row in rows).encode()
    if compressed:
        path.with_name(path.name + ".gz").write_bytes(gzip.compress(raw))
    else:
        path.write_bytes(raw)
    with provider_tape(path, mode="replay", answered_only=True) as tape:
        assert tape.take("1") == rows[1]
        assert tape.take("changed") == rows[3] and tape.mismatches == 1
        assert tape.finish_replay() == 1
        with pytest.raises(RuntimeError, match="no recorded response"):
            tape.take("late")
    assert tape.finish_replay() == 1
    with provider_tape(path, mode="replay") as tape:
        assert tape.take("0") == rows[0]
    assert tape.finish_replay() == 4


def test_replay_reports_an_unread_malformed_tail_without_loading_it_up_front(tmp_path):
    from agent_eval.recorder import provider_tape

    path = tmp_path / "provider_tape.jsonl"
    path.write_bytes(b'{"request_sha256":"head"}\n{"incomplete"')
    delivered = []
    with pytest.raises(json.JSONDecodeError):
        with provider_tape(path, mode="replay") as tape:
            delivered.append(tape.take("head"))
            assert not tape.mismatches
    assert delivered == [{"request_sha256": "head"}], "Read each reply on demand and validate the unused tail on exit"


def test_provider_cache_uses_one_counter_per_success_and_keeps_unknowns(tmp_path):
    folder = tmp_path / "suite/ask/run/tasks/a"
    folder.mkdir(parents=True)
    rows = [{"status": 429}, {"status": 200, "usage": {
        "prompt_tokens": 10, "prompt_tokens_details": {"cached_tokens": 7}}},
        {"status": 200, "usage": {"prompt_tokens": 8, "prompt_cache_hit_tokens": 0}},
        {"status": 200, "usage": {"prompt_tokens": 11}},
        {"status": 200, "usage": {"prompt_tokens": 6, "prompt_cache_hit_tokens": 3,
                                  "prompt_tokens_details": {"cached_tokens": 5}}}]
    with gzip.open(folder / "provider_tape.jsonl.gz", "wt") as out:
        for row in rows:
            print(json.dumps(row), file=out)
    other = tmp_path / "attempt0/tasks/a"
    other.mkdir(parents=True)
    (other / "provider_tape.jsonl").write_text(json.dumps(rows[1]) + '\n{"status":0}\n')
    report = prefix_stability.provider_usage(tmp_path)
    assert report["all"]["attempts"] == 7 and report["all"]["successes"] == 5
    assert report["all"]["throttled"] == 1 and report["all"]["failed"] == 1
    assert report["first"]["cached"] == 7 and report["first"]["uncached"] == 3
    assert report["final"]["input"] == 35 and report["final"]["unknown_cache"] == 2
    assert report["final"]["cached"] == 7 and report["final"]["uncached"] == 11
    assert report["all"]["uncached"] == 14

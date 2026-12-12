import gzip
import json

from agent_eval import prefix_stability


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

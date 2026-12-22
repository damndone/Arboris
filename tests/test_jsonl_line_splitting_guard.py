"""JSON Lines must be split at newlines, never with ``str.splitlines()``.

``json.dumps(..., ensure_ascii=False)`` leaves U+2028, U+2029 and U+0085 raw
inside strings, and ``str.splitlines()`` splits there, so one such character in
a message made a whole session log unreadable (found 2026-11-03). The 21
backend readers the guard first listed now use ``jsonl_lines``; the lint rule
``jsonl-split-at-newline`` (scripts/lint_rules.py) keeps new ones out of
``backend/`` and ``scripts/``.
"""
from __future__ import annotations

import ast
import json
import sys

import pytest
from pathlib import Path

from workbench import analysis_ledger
from workbench.jsonl_store import append_jsonl_atomic, jsonl_lines, read_jsonl

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import lint_rules  # noqa: E402

SEPARATORS = "\u2028\u2029\u0085"


def _offences(source: str) -> int:
    return len(list(lint_rules.splitlines_jsonl_readers(ast.parse(source))))


def test_no_jsonl_reader_splits_at_unicode_line_separators():
    found = [str(violation) for violation in lint_rules.jsonl_is_split_at_newlines_only(ROOT)]
    assert not found, "\n".join(found)


def test_the_rule_sees_the_session_log_pattern():
    assert _offences("for line in data.decode('utf-8').splitlines():\n    index(json.loads(line))\n") == 1
    assert _offences("rows = [json.loads(x) for x in raw.splitlines() if x]\n") == 1
    assert _offences("lines = raw.splitlines()\nfor i, line in enumerate(lines):\n    json.loads(line)\n") == 1
    assert _offences("for line in data.split(b'\\n'):\n    json.loads(line)\n") == 0
    assert _offences("for line in jsonl_lines(data):\n    json.loads(line)\n") == 0


def test_jsonl_lines_keeps_a_record_with_unicode_separators_whole():
    record = {"content": f"first{SEPARATORS}second"}
    text = json.dumps(record, ensure_ascii=False) + "\n" + json.dumps({"n": 2}) + "\n"
    assert len(text.splitlines()) == 5
    assert [json.loads(line) for line in jsonl_lines(text)] == [record, {"n": 2}]
    assert [json.loads(line) for line in jsonl_lines(text.encode("utf-8"))] == [record, {"n": 2}]


def test_jsonl_lines_matches_splitlines_on_plain_newline_text():
    for text in ("", "\n", "a", "a\n", "a\nb", "a\nb\n", "a\n\nb\n"):
        assert jsonl_lines(text) == text.splitlines()
        assert jsonl_lines(text, keepends=True) == text.splitlines(keepends=True)


def test_stores_read_back_records_with_unicode_separators(tmp_path):
    record = {"event_id": "e1", "content": f"a{SEPARATORS}b"}
    line = json.dumps(record, ensure_ascii=False) + "\n"
    store = tmp_path / "store.jsonl"
    store.write_text(line, encoding="utf-8")
    assert read_jsonl(store) == [record]
    ledger = analysis_ledger.ledger_path(tmp_path)
    ledger.parent.mkdir(parents=True)
    ledger.write_text(line, encoding="utf-8")
    assert analysis_ledger.read(tmp_path) == [record]


@pytest.mark.parametrize("tail", [b'{"x":\n', b'[]\r\n \n', b'{"x":1,"x":2}\r', b'{} {}\n', b'{"x":NaN}\n'])
def test_invalid_final_object_never_becomes_committed_history(tmp_path, tail):
    path = tmp_path / "store"
    path.write_bytes(b'{}\n' + tail)
    with pytest.raises(ValueError):
        append_jsonl_atomic(path, {"more": 1})
    assert path.read_bytes() == b'{}\n' + tail


@pytest.mark.parametrize("link", ["symlink_to", "hardlink_to"])
@pytest.mark.parametrize("name", ["store", ".store.lock"])
def test_journal_refuses_shared_history_and_lock(tmp_path, name, link):
    source = tmp_path / "other"
    source.write_bytes(b"{}\n")
    getattr(tmp_path / name, link)(source)
    with pytest.raises(OSError):
        append_jsonl_atomic(tmp_path / "store", {"secret": 1})
    assert source.read_bytes() == b"{}\n"


def test_journal_preserves_unterminated_legacy_row_and_refuses_nonfinite_updates(tmp_path):
    path = tmp_path / "store"
    first = {"text": SEPARATORS * 1500, "n": 2**70}
    data = json.dumps(first, ensure_ascii=False).encode()
    path.write_bytes(data)
    for _ in range(2):
        append_jsonl_atomic(path, {})
    with pytest.raises(ValueError):
        append_jsonl_atomic(path, {"value": float("nan")})
    assert path.read_bytes() == data + b"\n{}\n{}\n"
    assert read_jsonl(path) == [first, {}, {}]


def test_readers_see_complete_old_or_new_rows_during_publication(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from workbench.native_research_runtime import latest

    path = tmp_path / "store"
    sync = Barrier(2, timeout=5)
    def put(n):
        append_jsonl_atomic(path, {"record_type": "state", "i": n, "items": [n] * 100})

    def advance():
        for i in range(1, 17):
            sync.wait()
            put(i)

    put(0)
    with ThreadPoolExecutor(1) as pool:
        work = pool.submit(advance)
        for i in range(1, 17):
            sync.wait()
            row, _ = latest(path, "state")
            assert row["i"] in (i - 1, i) and row["items"] == [row["i"]] * 100
        work.result()
    assert [r["i"] for r in read_jsonl(path)] == list(range(17))

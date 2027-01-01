"""Preserve earlier observations and verify a complete review of any supported line."""
from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path
import re
from types import SimpleNamespace

import pytest

from agent_eval import replay_retention
from evidence_retention import EvidenceStore
from test_devline_control_cli import _run
from test_devline_control_retrospective import _event
from test_replay_retention import _panel
from workbench.development_control import retrospective
from workbench.development_control.events import append_event

ROOT = Path(__file__).parents[1]
PROTECT = "WORKBENCH_PRESERVE_EVIDENCE_ROOT"
MAX_FILE = 512 * 1024


def snapshot(root):
    return {p.relative_to(root): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in root.rglob("*") if p.is_file()}


@pytest.fixture
def main_line(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("local_verification", ROOT / "evaluations/v1.9.2/main-line/main_line.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "ROOT", tmp_path)
    return module


def test_only_the_requested_evidence_store_preserves_earlier_successes(tmp_path, monkeypatch):
    local = tmp_path / "protected"
    monkeypatch.setenv(PROTECT, str(local))
    monkeypatch.delenv("WORKBENCH_KEEP_EVIDENCE", raising=False)
    monkeypatch.setattr("evidence_retention._process_alive", lambda pid: False)
    for base in (local, tmp_path / "ordinary"):
        files = []
        for i in range(6):
            store = EvidenceStore(base / "test-evidence", stamp=f"20261201T01100{i}-1", batch="trial")
            path = store.run_dir("oracle")
            files.append(path / "seen")
            files[-1].write_text(str(i))
            if i == 0:
                store.mark_failed("oracle", "a failure")
            store.prune()
        if base == local:
            assert [p.is_file() for p in files] == [True] * 6
            assert all((p.parent / ".keep").is_file() for p in files)
        else:
            assert [p.is_file() for p in files] == [True, False, False, True, True, True]


def test_protection_covers_unmarked_older_runs_and_survives_the_next_session(tmp_path, monkeypatch):
    monkeypatch.delenv("WORKBENCH_KEEP_EVIDENCE", raising=False)
    monkeypatch.setattr("evidence_retention._process_alive", lambda pid: False)
    local = tmp_path / "local"
    evidence = local / "test-evidence"
    old = EvidenceStore(evidence, stamp="20261201T011000-1").run_dir("history")
    (old / "result").write_text("seen")
    before = snapshot(evidence)
    monkeypatch.setenv(PROTECT, str(local))
    protected = EvidenceStore(evidence, stamp="20261201T011001-2")
    kept = protected.run_dir("history")
    assert protected.prune(keep=0) == []
    assert all(snapshot(evidence).get(key) == value for key, value in before.items())
    monkeypatch.delenv(PROTECT)
    future = EvidenceStore(evidence, stamp="20261201T011002-3")
    future.run_dir("history")
    future.prune(keep=0)
    assert kept.exists()


def test_rotating_an_expanded_replay_in_preservation_mode_is_a_read_only_plan(tmp_path, monkeypatch, capsys):
    local = tmp_path / "local"
    reports = [_panel(local / "agent-eval" / str(i), i) for i in range(4)]
    monkeypatch.setenv(PROTECT, str(local.resolve()))
    before = snapshot(local / "agent-eval")
    assert replay_retention.rotate(local) == {"candidates": 1}
    capsys.readouterr()
    result = replay_retention.rotate(local, apply=True)
    assert result == {"candidates": 1, "preserved": 1}
    assert "preserve" in capsys.readouterr().out
    assert snapshot(local / "agent-eval") == before
    assert not (reports[1].parent / "replay-archive.json").exists()
    assert all((r.parent / "qrdata40").is_dir() for r in reports)


def test_shared_verification_narrows_retention_without_changing_any_check(main_line, monkeypatch, tmp_path, capsys):
    local = tmp_path / "local"
    prior = local / "test-evidence" / "oracle.earlier"
    prior.mkdir(parents=True)
    ledger = tmp_path / "active-tasks.json"
    ledger.write_text(json.dumps({"handoff_id": "active", "tasks": [{"id": "A"}, {"id": "B"}]}))
    tasks = ["A", "B"]
    calls = []

    def command(argv, **options):
        if argv[0] == "git":
            return SimpleNamespace(stdout="")
        calls.append((argv, options["env"]))
        log = local / "handoff" / "active" / argv[4] / f"{argv[5]}.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text(f"attempt-{len(calls)}\nexit={len(calls) == 1}\n")
        return SimpleNamespace(returncode=int(len(calls) == 1))

    monkeypatch.setattr(main_line.subprocess, "run", command)
    monkeypatch.setattr(main_line, "totals", lambda: 0)
    monkeypatch.setenv("WORKBENCH_TEST_EVIDENCE_BATCH", "earlier")
    assert main_line.full(str(ledger), tasks, 5, 3) == 1
    assert main_line.full(str(ledger), tasks, 5, 3) == 0
    assert len(calls) == 4
    batches = []
    for i, (argv, env) in enumerate(calls):
        assert env.get(PROTECT) == str(local.resolve())
        assert env["LANG"] == env["LC_ALL"] == "en_US.UTF-8"
        assert "PYTHONPATH" not in env
        batches.append(env["WORKBENCH_TEST_EVIDENCE_BATCH"])
        if i % 2:
            assert argv[-3:] == ["sh", "-c", main_line.FRONTEND]
        else:
            assert argv[-5:] == ["scripts/verify_batch.py", "--shards", "5", "--replay-workers", "3"]
    assert all(b != "earlier" and re.fullmatch("[a-z0-9-]{1,64}", b) for b in batches)
    assert batches[0] == batches[1] and batches[2] == batches[3] and batches[0] != batches[2]
    assert "preserve" in capsys.readouterr().out.lower()
    saved = list((local / "handoff" / "active").rglob("batch.log"))
    assert any("attempt-1" in path.read_text() for path in saved)
    assert all("attempt-3" in (local / "handoff" / "active" / t / "batch.log").read_text() for t in tasks)


def test_preservation_refuses_a_redirected_active_log_before_calling_any_check(main_line, tmp_path, monkeypatch):
    ledger = tmp_path / "active-tasks.json"
    ledger.write_text(json.dumps({"handoff_id": "active", "tasks": [{"id": "A"}]}))
    folder = tmp_path / "local/handoff/active/A"
    folder.mkdir(parents=True)
    target = tmp_path / "keep.log"
    target.write_text("keep")
    (folder / "batch.log").symlink_to(target)

    def command(argv, **options):
        assert argv[0] == "git"
        return SimpleNamespace(stdout="")

    monkeypatch.setattr(main_line.subprocess, "run", command)
    with pytest.raises(ValueError, match="evidence"):
        main_line.full(str(ledger), ["A"], 5, 3)
    assert target.read_text() == "keep"


def start_line(tmp_path):
    line = "analysis-audit"
    (tmp_path / "target.md").write_text("Verify the entire history.\n")
    result = _run(tmp_path, "start", "--line", line, "--objective", "target.md",
                  "--baseline-sha", "a" * 40, "--tag", "quality", "--affected-path", "backend/workbench")
    assert result.returncode == 0, result.stderr
    return tmp_path / ".agent" / "devlines", line


def large_line(tmp_path, *, close=True):
    root, line = start_line(tmp_path)
    for n in range(25):
        event = _event(timestamp=f"2026-12-30T02:00:{n:02d}.000Z", resolution="resolved")
        event["lesson"] = f"{n} " + "Δpayload " * 1280
        append_event(root, line, event)
    if close:
        append_event(root, line, _event(timestamp="2026-12-30T02:01:00.000Z", event_type="STATE_CHANGE",
                                        subtype="finish", resolution="accepted", state_from="OPEN", state_to="CLOSED"))
    return root, line


def chunks(path):
    index = path.read_text()
    names = re.findall(r"\]\((RETROSPECTIVE\.[a-zA-Z0-9.-]+\.md)\)", index)
    assert len(names) >= 2 and len(set(names)) == len(names)
    return [path.parent / name for name in names]


def assert_reconstructed(index, full):
    listing = index.read_text()
    assert index.stat().st_size <= MAX_FILE and str(len(full)) in listing
    assert hashlib.sha256(full).hexdigest() in listing
    all_parts = chunks(index)
    for part in all_parts:
        value = part.read_bytes()
        assert len(value) <= MAX_FILE and value.decode().endswith("\n")
        assert hashlib.sha256(value).hexdigest() in listing
    assert b"".join(part.read_bytes() for part in all_parts) == full


def test_completed_review_is_complete_verifiable_and_recoverable(tmp_path):
    root, line = large_line(tmp_path)
    folder = root / line
    event_files = [folder / name for name in ("events.jsonl", "events.jsonl.anchor", "context-pack.manifest.json")]
    originals = [path.read_bytes() for path in event_files]
    full = retrospective.render_retrospective(root, line).encode()
    assert len(full) > MAX_FILE
    index = retrospective.generate_retrospective(root, line)
    assert_reconstructed(index, full)
    first = snapshot(folder)
    assert retrospective.generate_retrospective(root, line) == index
    assert snapshot(folder) == first
    assert _run(tmp_path, "verify", "--line", line).returncode == 0
    assert _run(tmp_path, "verify", "--all").returncode == 0
    assert _run(tmp_path, "index", "--all").returncode == 0
    read = _run(tmp_path, "read-retrospective", "--line", line)
    assert read.returncode == 0 and read.stdout.encode() == full
    part = chunks(index)[-1]
    part.write_bytes(part.read_bytes()[:-1])
    assert _run(tmp_path, "verify", "--line", line).returncode == 2
    assert _run(tmp_path, "read-retrospective", "--line", line).returncode == 2
    assert _run(tmp_path, "retrospective", "--line", line).returncode == 0
    assert snapshot(folder) == first
    index.write_text(index.read_text().replace(part.name, "../redirect.md"))
    assert _run(tmp_path, "verify", "--all").returncode == 2
    retrospective.generate_retrospective(root, line)
    assert snapshot(folder) == first
    assert originals == [path.read_bytes() for path in event_files]


def test_ongoing_line_keeps_earlier_chunks_and_rejects_extra_or_missing_files(tmp_path):
    root, line = large_line(tmp_path, close=False)
    index = retrospective.generate_retrospective(root, line)
    earlier = {p: p.read_bytes() for p in chunks(index)}
    append_event(root, line, _event(timestamp="2026-12-30T02:02:01.000Z", resolution="resolved"))
    assert _run(tmp_path, "verify", "--line", line).returncode == 0
    index = retrospective.generate_retrospective(root, line)
    assert all(p.read_bytes() == old for p, old in earlier.items())
    assert_reconstructed(index, retrospective.render_retrospective(root, line).encode())
    assert _run(tmp_path, "verify", "--all").returncode == 0
    victim = chunks(index)[0]
    copied = tmp_path / "outside.md"
    victim.rename(copied)
    assert _run(tmp_path, "verify", "--all").returncode == 2
    victim.symlink_to(copied)
    assert _run(tmp_path, "verify", "--all").returncode == 2
    assert _run(tmp_path, "retrospective", "--line", line).returncode == 2
    assert victim.is_symlink() and copied.read_bytes() == victim.read_bytes()


def test_an_unreferenced_part_cannot_bypass_the_formal_layout(tmp_path):
    root, line = start_line(tmp_path)
    (root / line / "RETROSPECTIVE.1.1.md").write_text("invalid")
    assert _run(tmp_path, "verify", "--all").returncode == 2


def test_reading_a_short_review_preserves_its_existing_format(tmp_path):
    root, line = start_line(tmp_path)
    expected = retrospective.render_retrospective(root, line).encode()
    assert retrospective.generate_retrospective(root, line).read_bytes() == expected
    read = _run(tmp_path, "read-retrospective", "--line", line)
    assert read.returncode == 0 and read.stdout.encode() == expected


def test_interrupted_generation_keeps_previous_index_and_retries_from_events(tmp_path, monkeypatch):
    root, line = large_line(tmp_path, close=False)
    index = retrospective.generate_retrospective(root, line)
    old = {p: p.read_bytes() for p in [index, *chunks(index)]}
    append_event(root, line, _event(timestamp="2026-12-30T02:03:01.000Z", event_type="STATE_CHANGE",
                                    subtype="close", state_from="OPEN", state_to="COMPLETED", resolution="accepted"))
    original = retrospective._atomic_write

    def stop_before_publish(fd, name, data):
        if name == "RETROSPECTIVE.md":
            raise OSError("interrupted")
        original(fd, name, data)

    with monkeypatch.context() as patch:
        patch.setattr(retrospective, "_atomic_write", stop_before_publish)
        with pytest.raises(OSError, match="interrupted"):
            retrospective.generate_retrospective(root, line)
    assert all(p.read_bytes() == value for p, value in old.items())
    assert _run(tmp_path, "verify", "--all").returncode == 2
    assert _run(tmp_path, "retrospective", "--line", line).returncode == 0
    assert _run(tmp_path, "verify", "--all").returncode == 0
    assert_reconstructed(index, retrospective.render_retrospective(root, line).encode())
    first = next(path for path in old if path != index)
    first.write_text("changed previous generation")
    assert _run(tmp_path, "verify", "--all").returncode == 2


@pytest.mark.parametrize("text", ["a" * MAX_FILE, "a" * (MAX_FILE - 1) + "ΔΔ", "Δ" * (MAX_FILE + 1)])
def test_report_split_never_cuts_a_codepoint_or_drops_a_byte(text):
    pieces = list(retrospective._split(text.encode()))
    assert all(0 < len(block) <= MAX_FILE for block in pieces)
    assert "".join(part.decode() for part in pieces) == text

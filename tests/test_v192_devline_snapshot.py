"""Retain the precise report that was saved, even after the next event."""
import hashlib

import pytest

from test_devline_control_cli import _run
from test_devline_control_retrospective import _event
from test_v192_results_evidence import start_line
from workbench.development_control.events import append_event
from workbench.development_control.retrospective import generate_retrospective, render_retrospective


def test_rebuild_the_exact_archived_report_without_confusing_it_with_the_current_line(tmp_path):
    root, line = start_line(tmp_path)
    path = root / line / "RETROSPECTIVE.md"
    original = path.read_bytes()
    append_event(root, line, _event(timestamp="2030-01-01T02:01:00.000Z"))
    archive = ("archive-retrospective", "--line", line, "--events")
    read = ("read-retrospective", "--line", line)
    for n in ("0", "2", "3"):
        assert _run(tmp_path, *archive, n).returncode == 2
        assert path.read_bytes() == original
    files = {p: p.read_bytes() for p in path.parent.iterdir() if p != path}
    result = _run(tmp_path, *archive, "1")
    assert result.returncode == 0, result.stderr
    saved = path.read_bytes()
    assert len(saved) < len(original)
    assert hashlib.sha256(original).hexdigest().encode() in saved
    assert _run(tmp_path, "verify", "--line", line).returncode == 0
    assert _run(tmp_path, *read).returncode == 2
    assert _run(tmp_path, *read, "--snapshot").stdout.encode() == original
    assert _run(tmp_path, *archive, "1").returncode == 0
    assert path.read_bytes() == saved
    assert files == {p: p.read_bytes() for p in path.parent.iterdir() if p != path}
    expected = render_retrospective(root, line).encode()
    generate_retrospective(root, line)
    assert _run(tmp_path, *read).stdout.encode() == expected
    assert len(path.read_bytes()) < len(expected)


@pytest.mark.parametrize("corruption", ["truncated", "edited", "symlink"])
def test_do_not_replace_a_damaged_report_or_accept_a_forged_snapshot(tmp_path, corruption):
    root, line = start_line(tmp_path)
    path = root / line / "RETROSPECTIVE.md"
    original = path.read_bytes()
    target = tmp_path / "saved.md"
    path.rename(target)
    args = ("archive-retrospective", "--line", line, "--events", "1")
    if corruption == "symlink":
        path.symlink_to(target)
    else:
        path.write_bytes(original[:-1] if corruption == "truncated" else original + b"x")
    before = path.read_bytes()
    assert _run(tmp_path, *args).returncode == 2
    assert path.read_bytes() == before and target.read_bytes() == original
    if corruption == "symlink":
        assert path.is_symlink()
        return
    path.write_bytes(original)
    assert _run(tmp_path, *args).returncode == 0
    path.write_bytes(path.read_bytes()[:-2])
    assert _run(tmp_path, "verify", "--line", line).returncode == 2
    assert _run(tmp_path, "read-retrospective", "--line", line, "--snapshot").returncode == 2


def test_a_snapshot_does_not_certify_a_later_completion(tmp_path):
    root, line = start_line(tmp_path)
    path = root / line / "RETROSPECTIVE.md"
    assert _run(tmp_path, "archive-retrospective", "--line", line, "--events", "1").returncode == 0
    snapshot = path.read_bytes()
    append_event(root, line, _event(timestamp="2030-01-01T02:01:00.000Z", event_type="STATE_CHANGE",
                                    subtype="finish", state_from="OPEN", state_to="COMPLETED",
                                    resolution="accepted"))
    assert _run(tmp_path, "verify", "--line", line).returncode == 2
    assert path.read_bytes() == snapshot
    assert _run(tmp_path, "retrospective", "--line", line).returncode == 0
    assert _run(tmp_path, "verify", "--line", line).returncode == 0
    assert _run(tmp_path, "read-retrospective", "--line", line).stdout == render_retrospective(root, line)

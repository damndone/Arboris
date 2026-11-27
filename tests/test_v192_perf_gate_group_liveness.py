"""An inconclusive group probe must keep the real gate lock until ESRCH."""
import errno
import os
from pathlib import Path
import signal
import subprocess
import sys

import pytest

import gate_lock


@pytest.mark.parametrize("denials", [1, 3])
def test_group_probe_permission_denied_keeps_lock_until_group_disappears(tmp_path, monkeypatch, denials):
    lock = tmp_path / "lock"
    contender = [
        sys.executable, "-c",
        "import runpy, sys; run_locked = runpy.run_path(sys.argv[1])['run_locked']; "
        "sys.exit(run_locked([sys.executable, '-c', 'print(42)'], lock_path=sys.argv[2]))",
        str(Path(gate_lock.__file__).resolve()), str(lock),
    ]
    probes = []
    real_killpg = os.killpg

    def probe(group, signum):
        if signum != 0:
            return real_killpg(group, signum)
        probes.append(group)
        assert len(probes) <= denials + 1
        attempt = subprocess.run(contender, capture_output=True, text=True, timeout=5)
        assert attempt.returncode == 3 and not attempt.stdout
        assert "REFUSING" in attempt.stderr
        if len(probes) <= denials:
            raise PermissionError(errno.EPERM, "group state unavailable")
        raise ProcessLookupError(errno.ESRCH, "group no longer exists")

    monkeypatch.setattr(os, "killpg", probe)
    # The real supervisor handles TERM, forwards it, and reaps its direct child.
    body = "import os, signal, time; os.kill(os.getppid(), signal.SIGTERM); time.sleep(5)"
    assert gate_lock.run_locked([sys.executable, "-c", body], lock_path=lock) == 128 + signal.SIGTERM
    assert len(probes) == denials + 1 and len(set(probes)) == 1
    next_run = subprocess.run(contender, capture_output=True, text=True, timeout=5)
    assert next_run.returncode == 0 and next_run.stdout.strip() == "42"

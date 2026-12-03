"""scripts/perf_host.py: a measurement starts only when the host's memory is quiet."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import perf_host  # noqa: E402

GIB = perf_host.GIB
QUIET = {"available": 8 * GIB, "compressor": 0, "swap": 0}


def test_a_quiet_memory_system_passes():
    assert perf_host.memory_busy(QUIET) == []


@pytest.mark.parametrize("change, reason", [
    ({"available": 3 * GIB}, "available"),
    ({"compressor": 5 * GIB}, "compressor"),
    ({"swap": 9 * GIB}, "swap"),
])
def test_each_busy_memory_measure_is_named(change, reason):
    assert [found for found in perf_host.memory_busy({**QUIET, **change}) if found.startswith(reason)]


def test_a_busy_memory_system_stops_the_measurement_with_the_fix(monkeypatch):
    monkeypatch.setattr(perf_host, "other_heavy_runs", lambda: [])
    monkeypatch.setattr(perf_host, "memory_state", lambda: {**QUIET, "compressor": 5 * GIB})
    with pytest.raises(RuntimeError, match="host_memory_busy: compressor .* restart the machine"):
        perf_host.require_idle()


def test_memory_state_reads_this_host():
    state = perf_host.memory_state()
    assert state == {} or set(state) == {"available", "compressor", "swap"}

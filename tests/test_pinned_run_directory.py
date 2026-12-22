from __future__ import annotations

import json
import os
import inspect
from pathlib import Path

import pytest


def _representation() -> dict[str, object]:
    return {
        "schema_version": 1,
        "model_type": "linear_mixed_effects",
        "model_options": {
            "subject_id": "subject",
            "time": "week",
            "group": "arm",
            "fit_method": "reml",
            "random_slope": True,
        },
        "model_options_binding": {
            "owner_model_type": "linear_mixed_effects",
            "owner_model_id": "linear_mixed_effects_1",
            "producer_version": "linear_mixed_effects@1.0",
            "input_contract_version": "1.0",
            "normalized_options_hash": "a" * 64,
        },
    }


def _run(tmp_path: Path, run_id: str = "run-1") -> Path:
    run_root = tmp_path / run_id
    run_root.mkdir()
    (run_root / "run_inputs.json").write_text(json.dumps({"executed_payload": _representation()}))
    return run_root


@pytest.mark.parametrize("write", ["publish", "twice", "in_place", "link", "hardlink", "corrupt"])
@pytest.mark.parametrize("name", ["artifacts_index.json", "run_manifest.json"])
def test_concurrent_metadata_publication_never_mixes_generations(tmp_path, monkeypatch, write, name):
    from workbench.services import pinned_run_directory as storage, server_run_artifacts as registry

    from workbench.api_errors import WorkbenchAPIError
    from workbench.services.run_lifecycle import read_run_manifest

    directory = _run(tmp_path)
    index = directory / name
    if name == "artifacts_index.json":
        fetch, error = registry.read_workflow_index, storage.PinnedRunError
        first, final = {"artifacts": [{"label": "a"}]}, {"artifacts": [{"label": "b"}]}
    else:
        fetch, error = read_run_manifest, WorkbenchAPIError
        first, final = {"status": "running"}, {"status": "completed"}
    index.write_text(json.dumps(first))
    replacement = json.dumps(final)
    original = storage.PinnedRunDirectory._read_open_snapshot
    reads = []

    def read(fd, size, limit):
        raw = original(fd, size, limit)
        reads.append(raw)
        if len(reads) == 1 or write == "twice":
            temp = index.with_suffix(".next")
            if write == "in_place":
                index.write_text(replacement)
            else:
                temp.write_text("{" if write == "corrupt" else replacement)
                if write == "link":
                    alias = index.with_suffix(".alias")
                    alias.symlink_to(temp)
                    temp = alias
                if write == "hardlink":
                    index.with_suffix(".other").hardlink_to(temp)
                temp.replace(index)
        return raw

    monkeypatch.setattr(storage.PinnedRunDirectory, "_read_open_snapshot", staticmethod(read))
    if write == "publish":
        assert fetch(directory) == final
        assert len(reads) == 2, "After atomic replacement, validate the new owner metadata exactly once"
    else:
        with pytest.raises(error):
            fetch(directory)
        assert len(reads) <= 2


def test_workflow_caches_only_unchanged_detached_metadata(tmp_path, monkeypatch):
    from workbench.research_contracts import workflow_compilation
    from workbench.services import pinned_run_directory as storage, server_run_artifacts as registry

    directory = _run(tmp_path)
    index = directory / "artifacts_index.json"
    index.write_text('{"artifacts":[{"label":"a","inputs":["source"]}]}')
    parsed = []
    decode = storage._parse_json_object

    def observe(raw):
        parsed.append(raw)
        return decode(raw)

    monkeypatch.setattr(storage, "_parse_json_object", observe)
    with workflow_compilation():
        registry.registered_records(directory)[0]["inputs"].clear()
        registry.read_workflow_index(directory)["artifacts"].clear()
        assert registry.registered_records(directory) == [{"label": "a", "inputs": ["source"]}]
        assert len(parsed) == 1, "Decode one owner index per unchanged generation and keep returned fields detached"
        before = index.stat()
        index.write_text(index.read_text().replace('"a"', '"b"'))
        os.utime(index, ns=(before.st_atime_ns, before.st_mtime_ns))
        assert registry.registered_records(directory)[0]["label"] == "b"
        saved = index.rename(index.with_suffix(".old"))
        index.symlink_to(saved)
        assert registry.registered_records(directory) == [], "Never return an approved snapshot through an alias"
        index.unlink()
        saved.rename(index)
        assert registry.registered_records(directory)[0]["label"] == "b"
    count = len(parsed)
    with workflow_compilation():
        assert registry.registered_records(directory)[0]["label"] == "b"
    assert len(parsed) == count + 1, "Do not share metadata across requests"


def test_pinned_directory_rejects_unsafe_ids_before_filesystem_access(tmp_path: Path) -> None:
    from workbench.services.pinned_run_directory import PinnedRunError, open_pinned_run_directory

    for run_id in ("", ".", "..", "a/b", "a\\b", " a", "é", "a\x00b"):
        with pytest.raises(PinnedRunError, match="RUN_ID_INVALID"):
            open_pinned_run_directory(tmp_path, run_id)


def test_pinned_snapshot_and_closed_capability(tmp_path: Path) -> None:
    from workbench.services.pinned_run_directory import PinnedRunError, open_pinned_run_directory

    _run(tmp_path)
    pinned = open_pinned_run_directory(tmp_path, "run-1")
    with pinned:
        assert pinned.read_run_inputs_snapshot().value == {
            "executed_payload": _representation()
        }
    with pytest.raises(PinnedRunError, match="PINNED_RUN_CLOSED"):
        pinned.read_run_inputs_snapshot()


def test_pinned_capability_exposes_only_fixed_read_operations(tmp_path: Path) -> None:
    from workbench.services.pinned_run_directory import PinnedRunDirectory, open_pinned_run_directory

    _run(tmp_path)
    with open_pinned_run_directory(tmp_path, "run-1") as pinned:
        assert pinned.read_run_inputs_snapshot().value["executed_payload"] == _representation()
        for forbidden in ("logical_path", "run_root", "read_regular_snapshot", "read_json_snapshot"):
            assert not hasattr(pinned, forbidden)
    public_methods = {name for name, value in inspect.getmembers(PinnedRunDirectory, inspect.isfunction) if not name.startswith("_")}
    assert public_methods == {
        "close",
        "read_execution_seal",
        "read_lmm_index",
        "lmm_source_record",
        "read_lmm_terminal_packet",
        "read_lmm_analysis_source",
        "read_lmm_analysis_evidence",
        "read_run_inputs_snapshot",
        "verify_sealed_execution_input",
    }


def test_pinned_reader_does_not_follow_a_child_symlink(tmp_path: Path) -> None:
    from workbench.services.pinned_run_directory import PinnedRunError, open_pinned_run_directory

    root = _run(tmp_path)
    outside = tmp_path / "outside.json"
    outside.write_text("{}")
    (root / "run_inputs.json").unlink()
    (root / "run_inputs.json").symlink_to(outside)
    with open_pinned_run_directory(tmp_path, "run-1") as pinned:
        with pytest.raises(PinnedRunError, match="PINNED_RUN_SNAPSHOT_INVALID"):
            pinned.read_run_inputs_snapshot()


def test_fixed_snapshot_reads_exact_pre_fstat_size_once_and_rejects_short_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import workbench.services.pinned_run_directory as module
    from workbench.services.pinned_run_directory import PinnedRunError, open_pinned_run_directory

    _run(tmp_path)
    calls: list[int] = []
    original_read = module.os.read

    def short_read(fd: int, size: int) -> bytes:
        calls.append(size)
        return original_read(fd, max(0, size - 2))

    expected_size = (tmp_path / "run-1" / "run_inputs.json").stat().st_size
    monkeypatch.setattr(module.os, "read", short_read)
    with open_pinned_run_directory(tmp_path, "run-1") as pinned:
        with pytest.raises(PinnedRunError, match="PINNED_SNAPSHOT_SHORT_READ"):
            pinned.read_run_inputs_snapshot()
    assert calls == [expected_size + 1]


def test_fixed_snapshot_rejects_tail_added_after_pre_fstat(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import workbench.services.pinned_run_directory as module
    from workbench.services.pinned_run_directory import PinnedRunError, open_pinned_run_directory

    _run(tmp_path)
    original_read = module.os.read

    def appended_tail(fd: int, size: int) -> bytes:
        return original_read(fd, size) + b" "

    monkeypatch.setattr(module.os, "read", appended_tail)
    with open_pinned_run_directory(tmp_path, "run-1") as pinned:
        with pytest.raises(PinnedRunError, match="PINNED_SNAPSHOT_SIZE_CHANGED"):
            pinned.read_run_inputs_snapshot()


def test_executed_input_seal_is_atomic_idempotent_and_divergence_closed(tmp_path: Path) -> None:
    from workbench.services.pinned_run_directory import (
        PinnedRunError,
        open_pinned_run_directory,
        seal_executed_input_v1,
    )

    _run(tmp_path)
    with open_pinned_run_directory(tmp_path, "run-1") as pinned:
        first = seal_executed_input_v1(pinned, _representation())
        seal_path = tmp_path / "run-1" / "artifacts" / "execution" / "executed_input_v1.json"
        before = seal_path.stat().st_ino
        assert seal_executed_input_v1(pinned, _representation()) == first
        assert seal_path.stat().st_ino == before
        changed = _representation()
        changed["model_options"] = {**changed["model_options"], "random_slope": False}
        with pytest.raises(PinnedRunError, match="EXECUTED_INPUT_SEAL_DIVERGENCE"):
            seal_executed_input_v1(pinned, changed)
        seal_path.write_bytes(b"{}")
        with pytest.raises(PinnedRunError, match="LMM_EXECUTION_BINDING_INVALID"):
            pinned.verify_sealed_execution_input(first)


def test_pinned_root_survives_path_replacement(tmp_path: Path) -> None:
    from workbench.services.pinned_run_directory import open_pinned_run_directory

    root = _run(tmp_path)
    replacement = tmp_path / "replacement"
    replacement.mkdir()
    (replacement / "run_inputs.json").write_text('{"from":"replacement"}')
    with open_pinned_run_directory(tmp_path, "run-1") as pinned:
        moved = tmp_path / "original"
        root.rename(moved)
        (tmp_path / "run-1").symlink_to(replacement, target_is_directory=True)
        assert pinned.read_run_inputs_snapshot().value["executed_payload"] == _representation()


def test_pinned_directory_fails_closed_without_required_os_primitives(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import workbench.services.pinned_run_directory as module
    from workbench.services.pinned_run_directory import PinnedRunError, open_pinned_run_directory

    monkeypatch.setattr(module, "_O_NOFOLLOW", 0)
    with pytest.raises(PinnedRunError, match="PINNED_RUN_UNSUPPORTED"):
        open_pinned_run_directory(tmp_path, "run-1")

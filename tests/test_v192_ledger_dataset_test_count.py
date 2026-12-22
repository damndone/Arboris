from types import SimpleNamespace

from workbench import analysis_ledger as ledger
from workbench.agent.orchestration_permissions import _dataset_disclosure


def test_same_upload_across_sessions_and_manual_fits_without_changing_permission_budget(tmp_path):
    digest = "a" * 64
    for run, source, status in (("r1", digest, "completed"), ("r2", digest, "completed"),
                                ("r3", "b" * 64, "completed"), ("r4", digest, "failed")):
        ledger.record(tmp_path, ledger.LedgerEntry(
            "agent", "user", "operation.multi_step", status, (ledger.LedgerStep.of("model.genesis"),),
            run_id=run, session_id=run, record_id=run, source_upload_sha256=source))
    entries = ledger.read(tmp_path)
    record = SimpleNamespace(record_id="r2", target={"run_id": "r2"})
    result = _dataset_disclosure(entries, tmp_path, record)
    assert result["inferential_tests_run_on_this_dataset"] == 2
    assert "Holm" in result["dataset_guidance"] and "BH" in result["dataset_guidance"]
    ledger.record_ui_action(tmp_path, source="UI", source_upload_sha256=digest,
                            steps=["run.submit", "prediction.predict", ledger.LedgerStep.of("test.mean", tests=3)])
    ledger.record(tmp_path, ledger.LedgerEntry(
        "agent", "user", "test.mean", "completed", (ledger.LedgerStep.of("test.mean"),),
        session_id="r1", source_upload_sha256=digest))
    entries = ledger.read(tmp_path)
    assert ledger.inferential_count(entries, source_upload_sha256=digest) == 7
    assert ledger.inferential_count(entries, session_id="r1") == 1
    assert ledger.inferential_count(entries) == 4
    assert _dataset_disclosure(entries, tmp_path, SimpleNamespace(record_id="missing", target={})) == {}

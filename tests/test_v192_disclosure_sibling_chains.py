import json

from workbench import analysis_disclosure as reports, analysis_ledger as ledger


def test_discloses_only_other_completed_runs_with_same_outcome_and_upload(tmp_path):
    def run(name, outcome="wage", digest="a", status="completed"):
        folder = tmp_path / "runs" / name
        folder.mkdir(parents=True)
        (folder / "run_inputs.json").write_text(json.dumps(
            {"form": {"y": outcome, "x": [name]}, "upload": {"sha256": digest * 64}}))
        ledger.record(tmp_path, ledger.LedgerEntry(
            "user", "user", "UI", status, (ledger.LedgerStep.of("run.submit"),
                                          ledger.LedgerStep.of("test.anova", tests=2)), produced_run_id=name))

    run("first")
    solo = reports.disclosure(tmp_path, "first")
    assert reports.markdown(solo, detail="summary") == reports.markdown(dict(solo), detail="summary")
    run("second")
    run("different", outcome="income")
    run("unrelated", digest="b")
    run("failed", status="failed")
    for current, sibling in (("first", "second"), ("second", "first")):
        value = reports.disclosure(tmp_path, current)
        assert value.sibling_tests == {sibling: {"run.submit": 1, "test.anova": 2}}
        for detail in ("summary", "full"):
            assert f"- {sibling} — run.submit × 1, test.anova × 2" in reports.markdown(value, detail=detail)

"""The certified panel is exactly the QR55 tasks the committed certification passed (user decision 2026-12-17)."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CERTIFICATION = ROOT / "evaluations" / "v1.9.2" / "qr55-certification"
sys.path.insert(0, str(CERTIFICATION))
sys.path.insert(0, str(ROOT / "scripts"))

from agent_eval import retest_panels  # noqa: E402
from judge import grader_accepts, same  # noqa: E402


def _verdicts():
    return json.loads((CERTIFICATION / "verdicts.json").read_text())


def test_the_panel_holds_exactly_the_certified_tasks_in_panel_order():
    verdicts = _verdicts()
    assert set(verdicts) == set(retest_panels.QR55)
    assert retest_panels.QR_CERTIFIED == tuple(t for t in retest_panels.QR55 if verdicts[t]["certified"])
    panel = retest_panels.PANELS["qr-certified-ask"]
    assert (panel.suite, panel.mode, panel.tasks) == ("external", "ask", retest_panels.QR_CERTIFIED)
    assert "qr55-ask" in retest_panels.PANELS


def test_every_certified_reading_was_computed_in_both_languages_and_passes_the_grader():
    for task, row in _verdicts().items():
        if not row["certified"]:
            assert row["failed"] and row["why"]
            continue
        causal = all(k.removesuffix("_path") in {"direct_lingam", "pcalg_gauss", "pcalg_g2", "bnlearn_pc_stable"}
                     for k in row["readings"])
        if causal:
            assert {k.endswith("_path") for k in row["readings"]} == {True, False}, task
        values = [v for by in row["readings"].values() for v in by.values()]
        assert len(values) >= 2
        assert all(grader_accepts(row["reference"], v, row["type"]) for v in values), task
        if not causal:
            assert all(len(by) == 2 and same(by["python"], by["r"]) for by in row["readings"].values()), task


def test_the_grader_rule_is_qrdata_s_own():
    assert grader_accepts("4.00", "3.89", "numerical") and not grader_accepts("4.00", "3.88", "numerical")
    assert grader_accepts("4.11%", "4.20%", "numerical") and not grader_accepts("0.006", "0.0056", "numerical")
    assert grader_accepts("Type 1 Error", "type 1 error.", "multiple_choice") and not grader_accepts("B", "A", "multiple_choice")


def test_a_causal_task_needs_the_reference_under_both_the_edge_and_the_path_reading():
    verdicts = _verdicts()
    for task in ("qrdata.222", "qrdata.239", "qrdata.275"):
        row = verdicts[task]
        assert not row["certified"] and row["failed"] == "1 determinate", task
        edge = [v for k, by in row["readings"].items() if not k.endswith("_path") for v in by.values()]
        path = [v for k, by in row["readings"].items() if k.endswith("_path") for v in by.values()]
        assert all(grader_accepts(row["reference"], v, row["type"]) for v in edge), task
        assert not all(grader_accepts(row["reference"], v, row["type"]) for v in path), task
    assert "qrdata.070" not in retest_panels.QR_CERTIFIED


def test_an_effect_on_a_binary_outcome_needs_the_reference_on_every_standard_scale():
    row = _verdicts()["qrdata.070"]
    assert not row["certified"] and row["failed"] == "1 determinate"
    scales = {"wald_difference_length", "risk_ratio_log_wald_length", "odds_ratio_log_wald_length"}
    assert scales <= set(row["readings"])
    assert all(len(row["readings"][k]) == 2 and same(row["readings"][k]["python"], row["readings"][k]["r"]) for k in scales)
    assert grader_accepts(row["reference"], row["readings"]["wald_difference_length"]["python"], row["type"])
    assert not grader_accepts(row["reference"], row["readings"]["risk_ratio_log_wald_length"]["python"], row["type"])
    assert len(retest_panels.QR_CERTIFIED) == 29

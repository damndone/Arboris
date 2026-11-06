"""OLS results store the analysis rows once; results saved before v1.9.1 keep both lists."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys

import numpy as np
import pandas as pd

from workbench.analysis_loop.fingerprints import analysis_sample_fingerprint
from workbench.analysis_loop.canonical import sha256_canonical
from workbench.econometrics.ols_contract import analysis_sample_row_set
from workbench.econometrics.runner import run_ols

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "pack_ols_result.py"


def _fit(frame: pd.DataFrame) -> dict:
    result, _ = run_ols(frame, "y", ["x"], True, "ols_1", dataset_snapshot={"fixture": "single-list"})
    return result


def _frame(index=None) -> pd.DataFrame:
    rng = np.random.default_rng(11)
    frame = pd.DataFrame({"x": rng.normal(size=40), "y": rng.normal(size=40)}, index=index)
    frame.iloc[[3, 17], 1] = np.nan
    return frame


def test_a_new_result_stores_the_row_order_only_with_the_fingerprint_of_both_lists():
    for frame in (_frame(), _frame(index=[f"r{index:03d}" for index in range(40)][::-1])):
        sample = _fit(frame)["analysis_sample"]
        assert "row_set" not in sample and len(sample["row_order"]) == 38
        order = sample["row_order"]
        reference = sha256_canonical({"fingerprint_type": "analysis_sample_v1",
                                      "value": {"row_set": sorted(order), "row_order": order}})
        assert sample["fingerprint"] == analysis_sample_fingerprint(sorted(order), order) == reference


def test_the_row_set_reads_the_same_from_old_and_new_results():
    order = ["10", "2", "10", "0"]
    assert analysis_sample_row_set({"row_order": order}) == ["0", "10", "10", "2"]
    assert analysis_sample_row_set({"row_order": order, "row_set": sorted(order)}) == sorted(order)


def test_the_archive_tool_says_a_new_result_has_nothing_to_archive(tmp_path):
    result = _fit(_frame())
    source = tmp_path / "ols_1.json"
    source.write_text(json.dumps(result, indent=2, ensure_ascii=False), encoding="utf-8")
    done = subprocess.run([sys.executable, str(SCRIPT), "pack", str(source), str(tmp_path / "out.json")],
                          capture_output=True, text=True)
    assert done.returncode != 0 and "nothing to archive" in done.stderr
    assert not (tmp_path / "out.json").exists()

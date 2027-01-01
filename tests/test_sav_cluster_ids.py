"""Whole-number ids from an SPSS file name clusters as they do in the same Stata file."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from workbench.column_types import CURRENT, LOSSY, applying
from workbench.econometrics.runner import run_ols
from workbench.ingestion import read_frame_bounded
from workbench.orchestrator import run_workflow
from workbench.tabular_io import read_upload, write_statistical


def _panel() -> pd.DataFrame:
    rng = np.random.default_rng(11)
    firm = np.repeat(np.arange(101, 141), 6)
    x = rng.normal(size=firm.size)
    return pd.DataFrame({"y": 1 + 0.5 * x + rng.normal(size=40)[firm - 101] + rng.normal(size=firm.size),
                         "x": x, "firm_id": firm})


def _saved(tmp_path: Path, name: str, frame: pd.DataFrame) -> Path:
    path = tmp_path / name
    write_statistical(frame, {}, path, path.suffix[1:])
    return path


def _clustered(project: Path, source: Path) -> dict:
    result = run_workflow(project, [source], mode="auto", model_type="ols", y="y", x=["x"],
                          entity_col="firm_id", covariance="clustered")
    run_root = project / "runs" / result["run_id"]
    return json.loads((run_root / "model_results" / "ols_1.json").read_text())


def test_an_spss_run_clusters_on_whole_number_ids_exactly_as_the_stata_file(tmp_path: Path) -> None:
    frame = _panel()
    spss = _clustered(tmp_path / "spss", _saved(tmp_path, "panel.sav", frame))
    stata = _clustered(tmp_path / "stata", _saved(tmp_path, "panel.dta", frame))
    assert spss["coefficients"] == stata["coefficients"]
    assert spss["nobs"] == stata["nobs"] == len(frame)


def test_a_saved_analysis_keeps_reading_the_column_as_it_did(tmp_path: Path) -> None:
    path = _saved(tmp_path, "panel.sav", _panel())
    with applying(LOSSY):
        assert read_frame_bounded(path, max_rows=1000)[0]["firm_id"].dtype == "float64"
    with applying(CURRENT):
        assert read_frame_bounded(path, max_rows=1000)[0]["firm_id"].dtype == "int64"


@pytest.mark.parametrize("ids", [[1.5, 2.0], [np.nan, 2.0], [2.0**54, 2.0]])
def test_only_a_complete_column_of_exact_whole_numbers_becomes_integers(tmp_path: Path, ids: list[float]) -> None:
    path = _saved(tmp_path, "ids.sav", pd.DataFrame({"firm_id": ids}))
    assert read_upload(path)["firm_id"].dtype == "float64"


def test_a_fractional_id_is_refused_by_name() -> None:
    frame = _panel().assign(firm_id=lambda data: data["firm_id"] + 0.5)
    with pytest.raises(ValueError, match="OLS_CLUSTER_TYPE_UNSUPPORTED.*'firm_id'"):
        run_ols(frame, y="y", x=["x"], robust=False, covariance="clustered", covariance_explicit=True, cluster_col="firm_id", model_id="ols_1")

"""The bundled VIX series has blank rows: the refusal counts them, and dropping them is a recorded choice."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from workbench.api import app
from workbench.cli_commands import submit_run
from workbench.projects import create_project

client = TestClient(app)
VIX = Path(__file__).resolve().parents[1] / "examples" / "datasets" / "VIXCLS.csv"
ROWS, BLANK = 2610, 68
OPTIONS = {
    "dataset_ref": "dataset:vix:1", "time_column": "observation_date", "value_column": "VIXCLS",
    "time_index_semantics": "business_or_trading_observations", "transform": "log_return_pct", "transform_confirmed": True,
    "selection_mode": "manual", "arma": {"p": 1, "q": 0, "constant_mode": "include"},
    "variance": {"model": "garch", "garch_p": 1, "garch_q": 1}, "estimation_strategy": "joint",
    "innovation_distribution": "normal", "validation": {"validation_n": 10, "refit_every": 10}, "random_seed": 20261226,
}


@pytest.fixture
def project(tmp_path: Path) -> Path:
    return Path(create_project(tmp_path, "vix").root)


def _preflight(project: Path, policy: str):
    return client.post("/runs/arma-garch/transform-preflight", data={
        "project_root": str(project), "time_column": "observation_date", "value_column": "VIXCLS",
        "missing_value_policy": policy}, files={"file": (VIX.name, VIX.read_bytes(), "text/csv")})


def test_the_refusal_counts_the_blank_rows_and_offers_to_exclude_them(project: Path) -> None:
    refused = _preflight(project, "block")
    assert refused.status_code == 422
    detail = refused.json()["detail"]
    assert detail["code"] == "VALUE_PARSE_FAILED"
    assert detail["evidence"]["missing_value_count"] == BLANK
    (action,) = detail["recommended_actions"]
    assert action["patch"] == {"missing_value_policy": "drop_missing_confirmed"}
    assert f"{BLANK} blank rows of {ROWS}" in action["reason"]


def test_the_choice_to_exclude_them_is_reported_with_its_count(project: Path) -> None:
    profiled = _preflight(project, "drop_missing_confirmed").json()
    assert (profiled["source_row_count"], profiled["analysis_row_count"]) == (ROWS, ROWS - BLANK)
    (note,) = [item for item in profiled["diagnostics"] if item["code"] == "MISSING_OBSERVATIONS_EXCLUDED"]
    assert note["evidence"]["excluded_missing_count"] == BLANK
    assert profiled["recommendation"]["transform_id"] == OPTIONS["transform"]


@pytest.mark.parametrize(("policy", "status"), [("block", "failed"), ("drop_missing_confirmed", "completed")])
def test_the_bundled_series_runs_only_with_that_choice(project: Path, policy: str, status: str) -> None:
    run_id, reached = submit_run(project, VIX, {
        "model_type": "time_series.arma_garch", "y": "VIXCLS", "time_col": "observation_date",
        "model_options": json.dumps(OPTIONS | {"missing_value_policy": policy})})
    root = project / "runs" / run_id
    assert reached == status, (root / "errors.json").read_text()
    if status == "failed":
        assert f"{BLANK} blank rows of {ROWS}" in (root / "errors.json").read_text()
        return
    audit = next(root.rglob("ts.data_audit.json")).read_text()
    assert "MISSING_OBSERVATIONS_EXCLUDED" in audit and "drop_missing_confirmed" in next(
        root.rglob("ts.analysis_contract.json")).read_text()

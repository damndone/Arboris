"""Column types from file to fit: no value is lost, and a saved run keeps the rule it was made under.

The defects were measured on ca04735f0 (docs/superpowers/specs/2026-12-25-v192-column-types-design.md):
a date predictor became nanoseconds and zeroed the other coefficients, E11 became missing among numeric
codes, candidate was parsed as a date because of its name, 00501 became 501, a column the user had cast to
text was turned back into numbers, and rows whose outcome read <1 were dropped.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
import sqlite3

import numpy as np
import pandas as pd
import pytest

from workbench.cleaning import MISSING_MARKERS, as_outcome, as_predictor, as_time, clean_frame, read_column
from workbench.column_types import CURRENT, LOSSY, RECORD_KEY, applying
from workbench.orchestrator import run_workflow
from workbench.projects import create_project

FORMATS = ("csv", "xlsx", "parquet", "sqlite", "dta", "sav")
ROWS = 240


def _frame() -> pd.DataFrame:
    rng = np.random.default_rng(20261226)
    size = rng.normal(size=ROWS)
    code = np.array(["250", "401", "E11"])[np.arange(ROWS) % 3]
    zip_code = np.array(["00501", "10001", "94110"])[np.arange(ROWS) // 3 % 3]
    day = pd.Timestamp("2020-01-01") + pd.to_timedelta(rng.integers(0, 900, ROWS), unit="D")
    days = (day - pd.Timestamp("1970-01-01")).days.to_numpy()
    outcome = 1 + size + 2 * (code == "E11") + 0.01 * (days - days.mean()) + rng.normal(scale=.3, size=ROWS)
    return pd.DataFrame({
        "outcome": outcome, "size": size, "code": code, "zip": zip_code, "visit_date": day,
        "candidate": np.array(["Lee", "Park", "Diaz"])[rng.integers(0, 3, ROWS)],
        "month_text": np.array(["2018-19", "2019-20"])[rng.integers(0, 2, ROWS)],
    })


def _write(frame: pd.DataFrame, path: Path) -> Path:
    kind = path.suffix[1:]
    if kind == "csv":
        frame.to_csv(path, index=False)
    elif kind == "xlsx":
        frame.to_excel(path, index=False)
    elif kind == "parquet":
        frame.to_parquet(path, index=False)
    elif kind == "sqlite":
        with sqlite3.connect(path) as connection:
            frame.assign(visit_date=frame["visit_date"].dt.strftime("%Y-%m-%d")).to_sql("panel", connection, index=False)
    elif kind == "dta":
        frame.to_stata(path, write_index=False, convert_dates={"visit_date": "td"})
    else:
        import pyreadstat

        pyreadstat.write_sav(frame.assign(visit_date=frame["visit_date"].dt.date), str(path))
    return path


def _run(tmp_path: Path, frame: pd.DataFrame, kind: str, **options) -> tuple[dict, Path]:
    project = create_project(tmp_path, "columns")
    result = run_workflow(project.root, [_write(frame, tmp_path / f"panel.{kind}")], mode="auto", **options)
    return result, project.root / "runs" / result["run_id"]


def _issues(run: Path) -> list[dict]:
    path = run / "errors.json"
    return json.loads(path.read_text())["issues"] if path.exists() else []


def _model(run: Path, name: str = "ols_1") -> dict:
    return json.loads((run / "model_results" / f"{name}.json").read_text())


@pytest.mark.parametrize("kind", FORMATS)
def test_every_format_keeps_codes_dates_and_rows(tmp_path, kind):
    frame = _frame()
    result, run = _run(tmp_path, frame, kind, model_type="ols", y="outcome", covariance="robust",
                       x=["size", "code", "zip", "visit_date", "candidate", "month_text"])
    assert result["status"] == "completed", _issues(run)
    cleaned = pd.read_parquet(run / "processed/cleaned_dataset.parquet")
    for column in ("code", "zip", "candidate", "month_text"):
        assert cleaned[column].astype(str).tolist() == frame[column].tolist()
    assert pd.api.types.is_datetime64_any_dtype(cleaned["visit_date"])
    model = _model(run)
    assert model["nobs"] == ROWS
    terms = model["coefficients"]
    assert terms["visit_date"]["estimate"] == pytest.approx(0.01, abs=5e-4)
    assert terms["size"]["estimate"] == pytest.approx(1, abs=.1)
    assert next(row["estimate"] for name, row in terms.items() if "E11" in name) == pytest.approx(2, abs=.2)
    assert any("10001" in name for name in terms)
    assert [issue["evidence"] for issue in _issues(run) if issue["code"] == "DATE_PREDICTOR_IN_DAYS"] == [
        {"column": "visit_date", "unit": "day"}]


def test_a_date_predictor_equals_the_same_fit_on_days(tmp_path):
    frame = _frame()
    days = frame.assign(visit_date=(frame["visit_date"] - pd.Timestamp("1970-01-01")).dt.days.astype(float))
    fits = []
    for name, data in (("dates", frame), ("days", days)):
        (tmp_path / name).mkdir()
        _, run = _run(tmp_path / name, data, "parquet", model_type="ols", y="outcome", x=["size", "visit_date"])
        fits.append(_model(run)["coefficients"])
    assert fits[0] == fits[1]


def test_the_unit_of_a_date_reaches_the_result_the_report_and_the_agent(tmp_path):
    from workbench.agent.context_tools import _bounded_result_summary
    from workbench.contracts.model.result_versions import method_facts

    _, run = _run(tmp_path, _frame(), "csv", model_type="ols", y="outcome", x=["size", "visit_date"])
    said = "Dates are counted in days, so an effect of visit_date is per day."
    assert _model(run)["method_notice"] == said
    nodes = json.loads((run / "graph.json").read_text())["nodes"]
    assert nodes["var:visit_date:cleaned"]["summary"] == "Date, counted in days"
    assert method_facts(_model(run)) == {"method_notice": said}
    assert said in json.dumps(_bounded_result_summary(
        None, summary_status="unavailable", preview={}, model_results=[_model(run)], run_root=run))


@pytest.mark.parametrize("kind", FORMATS)
def test_the_upload_preview_states_the_type_the_analysis_uses(tmp_path, kind):
    from fastapi.testclient import TestClient

    from workbench.api import app

    project = create_project(tmp_path, "preview")
    path = _write(_frame(), tmp_path / f"panel.{kind}")
    response = TestClient(app).post("/uploads/preview", data={"project_root": str(project.root)},
                                    files={"file": (path.name, path.read_bytes(), "application/octet-stream")})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["column_types"] == {"outcome": "number", "size": "number", "code": "text", "zip": "text",
                                    "visit_date": "date", "candidate": "text", "month_text": "text"}
    assert body["rows"][0]["zip"] == "00501"


@pytest.mark.parametrize("kind", ("csv", "xlsx"))
def test_padded_codes_survive_every_reader(tmp_path, kind):
    from workbench.tabular_io import read_upload

    path = _write(pd.DataFrame({"zip": ["00501", "10001"], "n": [1, 2], "share": ["0.5", "0.25"]}), tmp_path / f"a.{kind}")
    frame = read_upload(path)
    assert frame["zip"].tolist() == ["00501", "10001"]
    assert pd.api.types.is_integer_dtype(frame["n"])
    with applying(LOSSY):
        assert read_upload(path)["zip"].astype(str).tolist() == ["501", "10001"]


def test_a_column_cast_to_text_stays_text():
    chosen = pd.Series(["1", "2", "3"], dtype="string", name="grade")
    cleaned, _ = clean_frame(pd.DataFrame({"grade": chosen}), [])
    assert cleaned["grade"].tolist() == ["1", "2", "3"]
    assert as_predictor(cleaned["grade"]).tolist() == ["1", "2", "3"]
    with applying(LOSSY):
        cleaned, _ = clean_frame(pd.DataFrame({"grade": chosen}), [])
    assert pd.api.types.is_numeric_dtype(cleaned["grade"])


def test_missing_markers_are_the_ones_reading_a_csv_uses():
    from pandas._libs.parsers import STR_NA_VALUES

    assert MISSING_MARKERS == STR_NA_VALUES
    reading = read_column(pd.Series(["1", " NA ", "n/a", "3"], name="score"))
    assert reading.kind == "number" and reading.values.isna().tolist() == [False, True, True, False]


def test_text_that_is_kept_names_the_values_that_kept_it():
    _, actions = clean_frame(pd.DataFrame({"dose": ["1", "2", "<5", "<5"], "id": ["007", "8", "9", "10"]}), [])
    kept = {action["column"]: action for action in actions if action["action"] == "keep_text"}
    assert (kept["dose"]["values"], kept["dose"]["rows"]) == (["<5"], 2)
    assert (kept["id"]["reason"], kept["id"]["values"]) == ("codes", ["007"])


def test_a_date_named_column_is_a_date_only_when_every_value_is():
    names = ["update_flag", "visit_date", "school_year"]
    frame = pd.DataFrame({"update_flag": ["yes", "no"], "visit_date": ["2020-01-02", "2020-02-03"],
                          "school_year": ["2019-20", "2020-21"]})
    cleaned, _ = clean_frame(frame, names)
    assert cleaned["update_flag"].tolist() == ["yes", "no"]
    assert pd.api.types.is_datetime64_any_dtype(cleaned["visit_date"])
    assert cleaned["school_year"].tolist() == ["2019-20", "2020-21"]


@pytest.mark.parametrize(("column", "code"), [
    (pd.Series(pd.date_range("2024-01-01 08:30", periods=60, freq="7h")), "PREDICTOR_HAS_TIME_OF_DAY"),
    (pd.Series([f"plot {index}" for index in range(60)]), "PREDICTOR_TYPE_UNDECIDED"),
])
def test_a_predictor_without_one_reading_is_refused_before_the_fit(tmp_path, column, code):
    frame = pd.DataFrame({"outcome": np.arange(60) * 1.5 % 7, "size": np.arange(60.) % 11, "stamp": column})
    result, run = _run(tmp_path, frame, "parquet", model_type="ols", y="outcome", x=["size", "stamp"])
    assert result["status"] == "blocked"
    assert code in [issue["code"] for issue in _issues(run)]
    assert not (run / "model_results").exists() or not list((run / "model_results").glob("ols*"))


def test_a_declared_category_or_a_text_choice_settles_a_long_text_predictor():
    column = pd.Series([f"plot {index}" for index in range(60)], name="plot")
    assert as_predictor(column, categorical=True).nunique() == 60
    assert as_predictor(column.astype("string")).nunique() == 60


def test_an_outcome_holding_text_is_refused_with_its_values(tmp_path):
    frame = _frame().assign(outcome=lambda data: data["outcome"].round(3).astype(str).where(data.index % 20 > 0, "<1"))
    result, run = _run(tmp_path, frame, "csv", model_type="ols", y="outcome", x=["size"])
    assert result["status"] != "completed"
    assert "12 row(s)" in json.dumps(_issues(run))
    assert as_outcome(pd.Series(["$1,200", "$900"], name="price")).tolist() == [1200, 900]


def test_padded_periods_still_order_a_panel():
    assert as_time(pd.Series(["01", "02", "12"], name="month")).tolist() == [1, 2, 12]


def _rerun(project_root: Path, run_id: str, overrides: dict) -> tuple[Path, dict]:
    from fastapi.testclient import TestClient

    from tests.operation_request_fixtures import RunRequests, project_request
    from workbench.api import app

    client = TestClient(app)
    runs = RunRequests(client)
    response = project_request(client.post, f"/runs/{run_id}/rerun", project_root, {
        "from_node": runs.model_node(project_root, run_id), "op_overrides": overrides})
    assert response.status_code in (200, 202), response.text
    child = response.json()["run_id"]
    runs.wait(project_root, child)
    root = project_root / "runs" / child
    return root, json.loads((root / "run_inputs.json").read_text())["form"]


def test_a_saved_run_keeps_the_rule_it_was_made_under_until_it_is_upgraded(tmp_path, monkeypatch):
    options = {"model_type": "ols", "y": "outcome", "x": ["size", "code"], "covariance": "robust"}
    with monkeypatch.context() as patched:
        patched.setattr("workbench.column_types.record_version", lambda form, *, new_analysis: None)
        _, saved = _run(tmp_path, _frame(), "csv", **options)
    assert RECORD_KEY not in json.loads((saved / "run_inputs.json").read_text())["form"]
    assert _model(saved)["nobs"] == ROWS * 2 // 3
    project_root = saved.parent.parent

    again, form = _rerun(project_root, saved.name, {"covariance": "robust"})
    assert RECORD_KEY not in form
    assert (_model(again)["coefficients"], _model(again)["nobs"]) == (_model(saved)["coefficients"], _model(saved)["nobs"])

    upgraded, form = _rerun(project_root, saved.name, {RECORD_KEY: "2"})
    assert form[RECORD_KEY] == 2
    assert _model(upgraded)["nobs"] == ROWS

    latest, form = _rerun(project_root, upgraded.name, {RECORD_KEY: "3"})
    assert form[RECORD_KEY] == 3
    assert _model(latest)["nobs"] == ROWS
    assert _model(latest)["coefficients"] == _model(upgraded)["coefficients"]

    current, form = _rerun(project_root, latest.name, {RECORD_KEY: "4"})
    assert form[RECORD_KEY] == CURRENT == 4
    assert _model(current)["nobs"] == ROWS
    assert _model(current)["coefficients"] == _model(latest)["coefficients"]
    returned, form = _rerun(project_root, upgraded.name, {RECORD_KEY: "1"})
    assert form[RECORD_KEY] == LOSSY
    assert (_model(returned)["coefficients"], _model(returned)["nobs"]) == (_model(saved)["coefficients"], _model(saved)["nobs"])
    for root, stated in ((saved, None), (upgraded, "2"), (latest, "3"), (current, "4"), (returned, "1")):
        report = (root / "reports" / "report.html").read_text(encoding="utf-8")
        assert re.findall(r"Column type rule: version (\d)", report)[:1] == ([stated] if stated else [])


def test_the_first_rule_is_unchanged():
    frame = pd.DataFrame({"code": ["250"] * 19 + ["E11"], "policy_years": pd.date_range("1900-01-01", periods=20)})
    with applying(LOSSY):
        cleaned, actions = clean_frame(frame, [])
    assert cleaned["code"].isna().sum() == 1 and pd.api.types.is_numeric_dtype(cleaned["policy_years"])
    assert [action["action"] for action in actions if "column" in action] == ["coerce_to_numeric"] * 2
